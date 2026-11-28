"""Advisory alt-az field-rotation limit for the Capture plan; it never changes settings.

The limit uses the actual current UTC and the planning site from the Sky atlas, the
planned capture target and the optical train selected in Sky atlas › Frames. It is
refreshed every 30 s and whenever the target, train, site or exposure changes.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from math import floor

from PySide6.QtCore import QTimer

from aio_astro.domain.optics import Mounting, OpticalTrain
from aio_astro.services.plate_solving import in_thread
from aio_astro.sky.ephemeris import body_target, is_body_name
from aio_astro.sky.field_rotation import FieldRotationLimit, field_rotation_limit

logger = logging.getLogger(__name__)

REFRESH_MS = 30_000
SMEAR_PX = 1.0


def selected_train(fov_panel) -> OpticalTrain | None:
    """The train highlighted in Sky atlas › Frames, else the first ticked one."""
    current = fov_panel.current_train()
    if current is not None:
        return current
    frames = fov_panel.frames()
    return frames[0].train if frames else None


def seconds_text(seconds: float) -> str:
    """Rounded down so the stated limit is never exceeded."""
    return f"{floor(seconds * 10) / 10:g} s" if seconds < 10 else f"{floor(seconds):d} s"


def limit_text(name: str, limit: FieldRotationLimit, train: OpticalTrain) -> str:
    where = f"altitude {limit.altitude_deg:.0f}°, azimuth {limit.azimuth_deg:.0f}°"
    if limit.below_horizon:
        return f"{name} is below the horizon at the planning site now ({where})."
    if limit.max_exposure_s is None:
        text = f"Alt-az field rotation at {name} now is negligible ({where})."
    elif limit.max_exposure_s < 0.1:
        text = (
            f"Alt-az field rotation at {name} now is extreme: even 0.1 s smears corner stars "
            f"more than {limit.smear_px:g} px ({where}; {train.name})."
        )
    else:
        text = (
            f"Alt-az field rotation at {name} now: ≤ {seconds_text(limit.max_exposure_s)} "
            f"keeps corner smear ≤ {limit.smear_px:g} px ({where}; {train.name})."
        )
    if limit.near_zenith:
        text += " Above 70° the limit shrinks quickly towards the zenith."
    return text + " Advisory only."


class RotationAdvisory:
    def __init__(
        self,
        window,
        launch,
        *,
        clock: Callable[[], datetime] | None = None,
        interval_ms: int = REFRESH_MS,
    ) -> None:
        self.window, self.launch = window, launch
        self.clock = clock or (lambda: datetime.now(UTC))
        self.limit: FieldRotationLimit | None = None
        self._generation = 0
        self._task: asyncio.Task | None = None
        capture, fov = window.capture, window.sky.fov_panel
        capture.target_changed.connect(lambda _target: self.refresh())
        capture.seconds.valueChanged.connect(lambda _value: self._show_warning())
        fov.frames_changed.connect(self.refresh)
        fov.trains.currentItemChanged.connect(lambda *_: self.refresh())
        window.sky.site_changed.connect(self.refresh)
        self.timer = QTimer(window)
        self.timer.setInterval(interval_ms)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def stop(self) -> None:
        self.timer.stop()

    def refresh(self) -> None:
        capture = self.window.capture
        train = selected_train(self.window.sky.fov_panel)
        self._generation += 1
        self.limit = None
        if train is None:
            capture.train_label.setText(
                "No optical train selected · choose one in Sky atlas › Frames for "
                "field-rotation advice"
            )
        else:
            mounting = (
                "alt-az: field rotates"
                if train.mounting == Mounting.ALT_AZ
                else "equatorial: no field rotation"
            )
            capture.train_label.setText(
                f"Optical train: {train.name} ({mounting}) · selected in Sky atlas › Frames"
            )
        capture.train_label.show()
        target = capture.target
        if train is None or train.mounting != Mounting.ALT_AZ or target is None:
            capture.rotation_label.hide()
            self._show_warning()
            return
        if target.name == "Sun":
            capture.rotation_label.setText("No field-rotation advice for the Sun.")
            capture.rotation_label.show()
            self._show_warning()
            return
        capture.rotation_label.setText(f"Calculating alt-az field rotation at {target.name}…")
        capture.rotation_label.show()
        site = self.window.sky.site_panel.observatory()
        self._task = self.launch(self._compute(self._generation, site, target, train))

    async def _compute(self, generation, site, target, train) -> None:
        now = self.clock()
        try:
            actual = (
                await in_thread(body_target, target.name, site, now)
                if is_body_name(target.name)
                else target
            )
            limit = await in_thread(field_rotation_limit, site, actual, now, train, SMEAR_PX)
        except Exception as exc:
            logger.exception("Field-rotation advice failed")
            if generation == self._generation:
                self.window.capture.rotation_label.setText(
                    f"Field-rotation advice unavailable: {exc}"
                )
            return
        if generation != self._generation:
            return
        self.limit = limit
        self.window.capture.rotation_label.setText(limit_text(target.name, limit, train))
        self._show_warning()

    def _show_warning(self) -> None:
        warning = self.window.capture.rotation_warning
        limit = self.limit
        seconds = self.window.capture.seconds.value()
        if (
            limit is None
            or limit.below_horizon
            or limit.max_exposure_s is None
            or seconds <= limit.max_exposure_s
        ):
            warning.hide()
            return
        warning.setText(
            f"Exposure {seconds:g} s exceeds this limit: corner stars trail ≈ "
            f"{limit.corner_smear_px(seconds):.1f} px. Shorten it, use EQ mode on a wedge, or "
            "accept trailed corners. Nothing has been changed."
        )
        warning.show()
