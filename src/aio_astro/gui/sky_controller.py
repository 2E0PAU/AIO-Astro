"""Sky loading, planning and saved-library work, run independently from equipment workflows.

Every file and astronomy operation runs in a worker thread. Results are applied only when
they are still the newest request of their kind (a generation guard), so a superseded
plan, curve or scene never replaces a newer one. A worker thread cannot be interrupted
mid-calculation: a superseded plan's task is cancelled (its thread finishes unobserved) and
superseded curves and scenes complete and are discarded.
"""

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
from numpy.typing import NDArray
from PySide6.QtCore import QTimer

from aio_astro.domain.models import Observatory
from aio_astro.domain.optics import DEFAULT_TRAINS, OpticalTrain
from aio_astro.domain.sites import ObservingSite
from aio_astro.gui.atlas_symbols import BODY_PREFIX, is_body
from aio_astro.gui.sky import SkyPanel
from aio_astro.services.frame_state import FrameState, FrameStateStore, first_run_state
from aio_astro.services.grs_store import GrsStore
from aio_astro.services.optics import OpticsStore
from aio_astro.services.sites import SiteBook, SiteStore
from aio_astro.services.solar_safety import current_sun
from aio_astro.sky.catalog import CatalogObject, load_catalog
from aio_astro.sky.ephemeris import (
    Night,
    body_target,
    night_for,
    satellite_altitudes,
    spacecraft_altitudes,
    tonight,
)
from aio_astro.sky.planner import altitude_curve, plan_night
from aio_astro.sky.projection import radec_vectors
from aio_astro.sky.satellites import KIND as SATELLITE_KIND
from aio_astro.sky.scene import build_scene, icrs_to_horizon, target_at
from aio_astro.sky.search import CatalogIndex
from aio_astro.sky.spacecraft import KIND as SPACECRAFT_KIND

logger = logging.getLogger(__name__)

CURVE_DEBOUNCE_MS = 250
FRAMES_SAVE_DEBOUNCE_MS = 500
NIGHT_CACHE_SIZE = 8
CURVE_MARGIN = timedelta(hours=1)
"""The details-card plot spans sunset − 1 h to sunrise + 1 h when both exist."""


# --- Pure calculations (no Qt) ---------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class ObjectNight:
    """One object's geometric altitude through a night (planning accuracy).

    ``times`` and the altitude arrays cover the plotted span; rise/set/highest come from the
    whole solar-noon-to-noon span of ``night``. Times are aware UTC.
    """

    night: Night
    times: tuple[datetime, ...]
    altitude_deg: NDArray[np.float64]
    sun_altitude_deg: NDArray[np.float64]
    moon_altitude_deg: NDArray[np.float64]
    rise: datetime | None
    setting: datetime | None
    highest: datetime
    highest_altitude_deg: float
    culminates: bool  # highest point lies inside the span (not at an edge)
    always_up: bool
    never_up: bool


def _crossing(times: tuple[datetime, ...], altitude: NDArray, rising: bool) -> datetime | None:
    """First crossing of 0° in the given direction, linearly interpolated."""
    above = altitude >= 0.0
    steps = np.flatnonzero(above[1:] & ~above[:-1] if rising else ~above[1:] & above[:-1])
    if not len(steps):
        return None
    i = int(steps[0])
    a, b = float(altitude[i]), float(altitude[i + 1])
    fraction = 0.0 if a == b else -a / (b - a)
    return times[i] + (times[i + 1] - times[i]) * fraction


def object_altitudes(obj: CatalogObject, site: Observatory, night: Night) -> NDArray[np.float64]:
    """Geometric altitudes (degrees) of ``obj`` on ``night.samples``.

    Planets use their topocentric direction at the middle of the span (they move well under
    a degree in a night); the Sun and Moon use the night's own per-sample ephemeris, and
    spacecraft and planetary moons a light-time-corrected position at every sample (Earth
    flybys and inner moons move fast).
    """
    samples = night.samples
    middle = samples[len(samples) // 2]
    if is_body(obj):
        name = obj.identifier[len(BODY_PREFIX) :]
        if name == "Sun":
            return np.asarray(night.sun_altitude_deg, dtype=np.float64)
        if name == "Moon":
            return np.asarray(night.moon_altitude_deg, dtype=np.float64)
        if obj.kind == SPACECRAFT_KIND:
            return spacecraft_altitudes(name, site, samples)
        if obj.kind == SATELLITE_KIND:
            return satellite_altitudes(name, site, samples)
        return altitude_curve(body_target(name, site, middle), site, samples)
    target = target_at(obj, middle) if obj.pm_ra or obj.pm_dec else obj.target
    return altitude_curve(target, site, samples)


def object_night(obj: CatalogObject, site: Observatory, night: Night) -> ObjectNight:
    """Rise, set, highest point and the plotted altitude curve of ``obj`` for ``night``."""
    samples = night.samples
    if len(samples) < 2:
        raise ValueError("The night has too few samples to plot")
    altitude = object_altitudes(obj, site, night)
    peak = int(np.argmax(altitude))
    start = (night.sunset or samples[0]) - CURVE_MARGIN
    end = (night.sunrise or samples[-1]) + CURVE_MARGIN
    keep = np.array([start <= when <= end for when in samples])
    if keep.sum() < 2:
        keep[:] = True
    times = tuple(when for when, flag in zip(samples, keep, strict=True) if flag)
    return ObjectNight(
        night=night,
        times=times,
        altitude_deg=altitude[keep],
        sun_altitude_deg=np.asarray(night.sun_altitude_deg)[keep],
        moon_altitude_deg=np.asarray(night.moon_altitude_deg)[keep],
        rise=_crossing(samples, altitude, rising=True),
        setting=_crossing(samples, altitude, rising=False),
        highest=samples[peak],
        highest_altitude_deg=float(altitude[peak]),
        culminates=0 < peak < len(samples) - 1,
        always_up=bool(np.all(altitude >= 0.0)),
        never_up=bool(np.all(altitude < 0.0)),
    )


# --- Controller --------------------------------------------------------------------------------


Launch = Callable[[Coroutine[Any, Any, Any]], asyncio.Task[Any]]


class SkyController:
    """Owns the catalog, saved sites/trains, scene refreshes, planning and object curves.

    ``site_store``, ``optics_store`` and ``frame_store`` may be replaced (e.g. by tests)
    before :meth:`load_library` is awaited.
    """

    def __init__(
        self,
        panel: SkyPanel,
        launch: Launch,
        log: Callable[[str], None],
        show_error: Callable[[str], None],
    ) -> None:
        self.panel = panel
        self.launch, self.log, self.show_error = launch, log, show_error
        self.site_store = SiteStore()
        self.optics_store = OpticsStore()
        self.frame_store = FrameStateStore()
        self.grs_store = GrsStore()
        self._frames_restored = False  # No frame selection is saved before it is restored.
        self._frames_writable = True
        self.index: CatalogIndex | None = None
        self.solution = None
        self._catalog_lock = asyncio.Lock()
        self._store_lock = asyncio.Lock()
        self._scene_generation = 0
        self._refresh_task: asyncio.Task | None = None
        self._refresh_again = False
        self._plan_task: asyncio.Task | None = None
        self._plan_generation = 0
        self._curve_task: asyncio.Task | None = None
        self._curve_generation = 0
        self._curve_shown: tuple | None = None  # (key, ObjectNight, zone, minimum_deg)
        self._curve_object: CatalogObject | None = None
        self._nights: dict[tuple, Night] = {}
        self._curve_timer = QTimer(panel)
        self._curve_timer.setSingleShot(True)
        self._curve_timer.setInterval(CURVE_DEBOUNCE_MS)
        self._curve_timer.timeout.connect(self._start_curve)
        panel.refresh.clicked.connect(self.request_refresh)
        panel.site_changed.connect(self._site_changed)
        panel.time_changed.connect(self._time_changed)
        panel.selection_changed.connect(self._schedule_curve)
        panel.horizon_changed.connect(self._horizon_changed)
        site = panel.site_panel
        site.save_requested.connect(lambda value: self.launch(self.save_site(value)))
        site.delete_requested.connect(lambda name: self.launch(self.delete_site(name)))
        site.default_requested.connect(lambda name: self.launch(self.set_default_site(name)))
        site.from_mount_requested.connect(self._read_from_mount)
        panel.fov_panel.trains_edited.connect(lambda trains: self.launch(self.save_trains(trains)))
        self._frames_timer = QTimer(panel)
        self._frames_timer.setSingleShot(True)
        self._frames_timer.setInterval(FRAMES_SAVE_DEBOUNCE_MS)
        self._frames_timer.timeout.connect(lambda: self.launch(self.save_frames()))
        panel.fov_panel.frames_changed.connect(self._frames_changed)
        panel.tonight.calculate_requested.connect(self.calculate)
        panel.grs_changed.connect(lambda spot: self.launch(self.save_grs(spot)))

    # --- Library ---------------------------------------------------------------------------

    async def load_library(self) -> None:
        """Load saved sites (applying the default) and optical trains."""
        site_panel = self.panel.site_panel
        try:
            book = await asyncio.to_thread(self.site_store.load)
        except (OSError, ValueError) as exc:
            message = f"Saved sites could not be read: {exc}"
            site_panel.show_error(message)
            self.log(message)
        else:
            site_panel.set_book(book)
            if (default := book.default_site) is not None:
                self.panel.apply_site(default)
                self.log(f"Observing site: {default.name} (saved default)")
        try:
            trains = await asyncio.to_thread(self.optics_store.load)
        except (OSError, ValueError) as exc:
            trains = DEFAULT_TRAINS
            self.show_error(
                f"Optical trains could not be read ({exc}); showing the built-in trains. "
                "Edits cannot be saved until the file is repaired or moved aside."
            )
        self.panel.set_trains(tuple(trains))
        await self._restore_frames(tuple(trains))
        try:
            self.panel.set_grs(await asyncio.to_thread(self.grs_store.load))
        except (OSError, ValueError) as exc:
            self.log(f"{exc}; using the built-in Great Red Spot position")

    async def save_grs(self, spot) -> None:
        """Remember and use a Great Red Spot measurement entered by the user."""
        async with self._store_lock:
            try:
                await asyncio.to_thread(self.grs_store.save, spot)
            except (OSError, ValueError) as exc:
                self.show_error(f"The Great Red Spot position could not be saved: {exc}")
                return
        self.panel.set_grs(spot)
        self.log(f"Great Red Spot: {spot.provenance(datetime.now(UTC))}")

    async def _restore_frames(self, trains: tuple[OpticalTrain, ...]) -> None:
        """Re-tick the remembered frames; a first run ticks a default train."""
        try:
            state = await asyncio.to_thread(self.frame_store.load)
        except (OSError, ValueError) as exc:
            self._frames_writable = False
            self.log(f"{exc}; frame ticks will not be remembered until it is repaired")
            state = None
        if state is None:
            state = first_run_state(trains)
        fov = self.panel.fov_panel
        fov.restore(state.ticked, state.angle_deg, state.anchor)
        self._frames_restored = True

    def _frames_changed(self) -> None:
        if self._frames_restored and self._frames_writable:
            self._frames_timer.start()

    async def save_frames(self) -> None:
        """Remember the ticked frames, frame angle and anchor mode for the next session."""
        fov = self.panel.fov_panel
        state = FrameState(fov.ticked_names(), fov.rotation_deg(), fov.anchor_mode())
        async with self._store_lock:
            try:
                await asyncio.to_thread(self.frame_store.save, state)
            except (OSError, ValueError) as exc:
                self._frames_writable = False
                self.log(f"Frame selection not saved: {exc}")

    async def save_site(self, site: ObservingSite) -> None:
        book = await self._site_change(self.site_store.save, site)
        if book is not None:
            self.panel.site_panel.show_site(book.sites[site.name])
            self.log(f"Saved observing site: {site.name}")

    async def delete_site(self, name: str) -> None:
        if await self._site_change(self.site_store.delete, name) is not None:
            self.log(f"Deleted observing site: {name}")

    async def set_default_site(self, name: str) -> None:
        if await self._site_change(self.site_store.set_default, name or None) is not None:
            self.log(
                f"Default observing site: {name}" if name else "Cleared the default observing site"
            )

    async def _site_change(self, operation, *args) -> SiteBook | None:
        """Run one store write in a thread; errors are shown on the site panel."""
        async with self._store_lock:
            try:
                book = await asyncio.to_thread(operation, *args)
            except (OSError, ValueError, KeyError) as exc:
                message = str(exc) if not isinstance(exc, KeyError) else f"Unknown site {exc}"
                self.panel.site_panel.show_error(message)
                self.log(f"Observing site not changed: {message}")
                return None
        self.panel.site_panel.set_book(book)
        return book

    async def save_trains(self, trains: tuple[OpticalTrain, ...]) -> None:
        async with self._store_lock:
            try:
                saved = await asyncio.to_thread(self.optics_store.save_all, trains)
            except (OSError, ValueError) as exc:
                self.show_error(f"Optical trains not saved: {exc}")
                return
        self.panel.tonight.set_trains(saved)
        self.log(f"Saved {len(saved)} optical trains")

    def _read_from_mount(self) -> None:
        self.log("Site fields filled from the mount; press Save site to keep them")

    # --- Scene -----------------------------------------------------------------------------

    async def _ensure_catalog(self) -> CatalogIndex:
        async with self._catalog_lock:
            if self.index is None:
                objects = await asyncio.to_thread(load_catalog)
                self.index = await asyncio.to_thread(CatalogIndex, objects)
        return self.index

    def request_refresh(self) -> None:
        """Refresh the scene soon; requests made during a refresh coalesce into one more."""
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_again = True
            return
        self._refresh_task = self.launch(self._refresh_loop())

    async def _refresh_loop(self) -> None:
        while True:
            self._refresh_again = False
            await self.refresh()
            if not self._refresh_again:
                return

    async def refresh(self) -> None:
        """Build and show the scene for the panel's current site and chart time."""
        index = await self._ensure_catalog()
        self._scene_generation += 1
        generation = self._scene_generation
        site, when = self.panel.inputs()
        scene = await asyncio.to_thread(build_scene, index.objects, site, when)
        if generation != self._scene_generation:
            return  # A newer refresh started meanwhile; it will show its own scene.
        self.panel.show_scene(scene, index)
        self._refresh_solution()
        await self._refresh_current_sun(site)

    async def _refresh_current_sun(self, site: Observatory) -> None:
        """Sun at the actual UTC (not chart time) for the menus' solar-avoidance hint."""
        try:
            sun = await asyncio.to_thread(current_sun, site, datetime.now(UTC))
        except Exception:
            logger.exception("Current Sun position unavailable")
            sun = None
        self.panel.set_current_sun(sun)

    def _site_changed(self) -> None:
        self.request_refresh()

    def _time_changed(self) -> None:
        self.request_refresh()

    # --- Plate-solved field ---------------------------------------------------------------

    async def set_solution(self, result) -> None:
        """Show a measured field outline and centre the chart on it."""
        self.solution = result
        self._refresh_solution()
        points = self.panel.chart.renderer.solved_footprint
        scene = self.panel.chart.scene
        if points is None:
            return
        if scene is not None:
            horizon = icrs_to_horizon(radec_vectors(points[:, 0], points[:, 1]), scene)
            if np.any(horizon[:, 2] < 0):
                self.panel.layer_boxes["show_below"].setChecked(True)
        self.panel.chart.center_on_field(points)

    def _refresh_solution(self) -> None:
        result = self.solution
        if result is None:
            return
        footprint = np.array(result.solution.footprint, dtype=np.float64).reshape(-1, 2)
        self.panel.chart.renderer.solved_footprint = footprint
        self.panel.solved_info.setText(
            f"Orange outline: measured field from {result.source.name} · HDU {result.hdu}. "
            "This is the solved image footprint, not live mount pointing."
        )
        self.panel.solved_info.show()
        self.panel.chart.update()

    # --- Tonight's best targets ------------------------------------------------------------

    def calculate(self) -> None:
        """Plan tonight in a thread, superseding any plan still being calculated."""
        self._plan_generation += 1
        if self._plan_task is not None and not self._plan_task.done():
            self._plan_task.cancel()
        self._plan_task = self.launch(self._plan(self._plan_generation))

    async def _plan(self, generation: int) -> None:
        panel, tonight_panel = self.panel, self.panel.tonight
        site_panel = panel.site_panel
        try:
            request = tonight_panel.request(
                site_panel.observatory(),
                site_panel.timezone_name(),
                panel.fov_panel.optical_trains(),
            )
            horizon = site_panel.horizon.value()
            if horizon > request.minimum_altitude_deg:
                request = replace(request, minimum_altitude_deg=horizon)
        except ValueError as exc:
            tonight_panel.show_error(str(exc))
            return
        tonight_panel.set_busy(True)
        try:
            index = await self._ensure_catalog()
            plan = await asyncio.to_thread(plan_night, request, index.objects)
        except asyncio.CancelledError:
            if generation == self._plan_generation:
                tonight_panel.show_error("Planning cancelled")
            raise
        except Exception as exc:
            logger.exception("Tonight planning failed")
            if generation == self._plan_generation:
                tonight_panel.show_error(f"Planning failed: {exc}")
            return
        if generation != self._plan_generation:
            return
        tonight_panel.show_plan(plan)
        panel.reveal_plan()
        if horizon > tonight_panel.minimum_altitude.value() and not tonight_panel.stale:
            tonight_panel.status.setText(
                tonight_panel.status.text() + f" · site horizon limit {horizon:g}° applied"
            )
        self.log(f"Tonight's plan: {len(plan.targets)} targets for {request.evening_date:%Y-%m-%d}")

    # --- Selected object's night -------------------------------------------------------------

    def _horizon_changed(self) -> None:
        """Redraw the selected object's curve with the new minimum-altitude line."""
        if self.panel.current is not None:
            self._schedule_curve(self.panel.current)

    def _schedule_curve(self, obj: CatalogObject) -> None:
        self._curve_object = obj
        self._curve_timer.start()

    def _curve_inputs(self, obj: CatalogObject) -> tuple[tuple, Observatory, ZoneInfo, Any, float]:
        """Cache key, site, zone, local evening date and plotted minimum altitude (deg)."""
        panel = self.panel
        site = panel.site_panel.observatory()
        zone_name = panel.site_panel.timezone_name()
        zone = ZoneInfo(zone_name)
        evening = tonight(panel.inputs()[1], zone)
        minimum = max(panel.tonight.minimum_altitude.value(), panel.site_panel.horizon.value())
        position = (obj.target.ra_hours, obj.target.dec_degrees) if not is_body(obj) else None
        key = (obj.identifier, position, site, zone_name, evening, minimum)
        return key, site, zone, evening, minimum

    def _start_curve(self) -> None:
        obj = self._curve_object
        if obj is None:
            return
        key = self._curve_inputs(obj)[0]
        # A superseded curve finishes in its thread and is discarded by the generation guard.
        self._curve_generation += 1
        if self._curve_shown is not None and self._curve_shown[0] == key:
            self.panel.show_object_night(obj, *self._curve_shown[1:])
            return  # Same object, site and night: nothing to recalculate.
        self._curve_task = self.launch(self._object_curve(obj, self._curve_generation))

    async def _object_curve(self, obj: CatalogObject, generation: int) -> None:
        key, site, zone, evening, minimum = self._curve_inputs(obj)
        try:
            night = await self._night(site, evening, zone)
            result = await asyncio.to_thread(object_night, obj, site, night)
        except Exception as exc:
            logger.exception("Object altitude curve failed")
            if generation == self._curve_generation:
                self.panel.show_object_night_error(obj, f"Altitude curve unavailable: {exc}")
            return
        if generation != self._curve_generation:
            return
        self._curve_shown = (key, result, zone, minimum)
        self.panel.show_object_night(obj, result, zone, minimum)

    async def _night(self, site: Observatory, evening, zone: ZoneInfo) -> Night:
        key = (site, evening, zone.key)
        night = self._nights.get(key)
        if night is None:
            night = await asyncio.to_thread(night_for, site, evening, zone)
            if len(self._nights) >= NIGHT_CACHE_SIZE:
                self._nights.pop(next(iter(self._nights)))
            self._nights[key] = night
        return night
