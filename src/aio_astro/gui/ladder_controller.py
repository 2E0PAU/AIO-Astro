"""Run the exposure ladder through the same capture reservation, preflight and cancel.

The ladder uses the gain and filter that are applied when it starts; it refuses to start
with unapplied edits and never writes a setting. "Use recommended exposure" fills only
the Capture exposure.
"""

import asyncio
from pathlib import Path

from aio_astro.domain.errors import DeviceError
from aio_astro.domain.optics import Mounting
from aio_astro.gui.rotation_advisory import selected_train
from aio_astro.services.exposure_ladder import ExposureLadder, LadderReport, parse_steps

ALT_AZ_WARNING = (
    "The selected optical train is alt-az: field rotation adds to any tracking error, so "
    "this ladder measures both together at the target's current altitude. Longer subs "
    "than the Capture field-rotation limit need EQ mode on a wedge."
)
TRACKING_OFF = (
    "The connected mount reports tracking off. Start tracking before the exposure ladder; "
    "it measures star trailing."
)


class LadderController:
    def __init__(self, owner) -> None:
        self.owner = owner
        self.panel = owner.window.imaging.ladder
        self.active = False
        self._ran = False  # once a ladder has run, its own status text stays visible
        self.report: LadderReport | None = None
        self.panel.start.clicked.connect(self.start)
        self.panel.cancel.clicked.connect(self.cancel)
        self.panel.use.clicked.connect(self.use_recommended)
        self.panel.steps.textChanged.connect(self.update_total)
        self.update_total()

    def _limits(self):
        controls = self.owner.imaging.controls
        return controls.exposure if controls else None

    def update_total(self) -> None:
        try:
            steps, _notes = parse_steps(self.panel.steps.text(), self._limits())
        except ValueError as exc:
            self.panel.total.setText(str(exc))
            return
        total = sum(steps)
        self.panel.total.setText(
            f"{len(steps)} frames · ≈ {total / 60:.1f} min of exposure"
            if total >= 60
            else f"{len(steps)} frames · {total:g} s of exposure"
        )

    def start(self) -> None:
        owner = self.owner
        if owner._sequence and not owner._sequence.done():
            return
        if (
            owner.mount.busy
            or owner.focus.busy
            or not owner.imaging.capture_ready
            or not owner.focus.capture_ready
        ):
            owner.show_error(
                "Apply or Refresh camera, filter and focus changes first: the ladder uses the "
                "applied settings and never changes them"
            )
            return
        if owner.equipment.camera is None:
            owner.show_error("Connect an imaging camera first")
            return
        capture = owner.window.capture
        try:
            steps, notes = parse_steps(self.panel.steps.text(), self._limits())
            if not capture.output.text().strip():
                raise ValueError("Choose a FITS output directory in Capture first")
        except ValueError as exc:
            owner.show_error(str(exc))
            return
        train = selected_train(owner.window.sky.fov_panel)
        warning = ALT_AZ_WARNING if train and train.mounting == Mounting.ALT_AZ else None
        self.panel.set_warning(warning)
        self.panel.clear_results()
        owner.window.error.hide()
        self.active = self._ran = True
        owner._reserve_capture()
        owner._sequence = owner.launch(
            self._run(
                steps,
                (*notes, *((warning,) if warning else ())),
                Path(capture.output.text()).expanduser(),
                capture.target,
                capture.debayer.isChecked(),
            )
        )
        self.update_actions()

    def cancel(self) -> None:
        if self.active:
            self.owner.cancel_capture()

    async def _run(self, steps, notes, output, target, debayer) -> None:
        owner, panel = self.owner, self.panel
        try:
            await owner._capture_preflight()
            if owner.equipment.mount is not None and (
                owner.mount.state is None or not owner.mount.state.tracking
            ):
                raise DeviceError(TRACKING_OFF)
            panel.status.setText(
                f"Exposure ladder running: {len(steps)} steps, one frame each, applied gain and "
                "filter · Cancel keeps every saved frame"
            )
            owner.log(f"Exposure ladder started: {', '.join(f'{s:g} s' for s in steps)}")
            report = await ExposureLadder(
                owner.equipment.camera,
                filter_wheel=owner.equipment.accessories.filter_wheel,
                on_capture=owner._sequence_event,
                on_step=self.show_step,
            ).run(steps, output, target=target, debayer=debayer, notes=notes)
            recommended = report.recommended_exposure_s
            panel.status.setText(
                f"Exposure ladder {report.status} · {len(report.measurements)} frames measured"
            )
            owner.log(
                f"Exposure ladder {report.status}: "
                + (
                    f"recommended {recommended:g} s (measured tonight, not a guarantee)"
                    if recommended is not None
                    else "no step passed"
                )
                + f"; report {report.path}"
            )
        except asyncio.CancelledError:
            panel.status.setText("Exposure ladder cancelled · saved frames and report kept")
            raise
        except Exception as exc:
            panel.status.setText(f"Exposure ladder stopped: {exc}")
            raise
        finally:
            self.active = False
            self.update_actions()

    def show_step(self, report: LadderReport) -> None:
        self.report = report
        self.panel.show_report(report)
        if report.measurements:
            step = report.measurements[-1]
            self.owner.log(
                f"Exposure ladder {step.exposure_s:g} s: {step.stars} stars, HFR "
                + ("—" if step.hfr_px is None else f"{step.hfr_px:.2f} px")
            )
        self.update_actions()

    def _capturing(self) -> bool:
        sequence = self.owner._sequence
        return (
            self.active
            or self.owner.imaging.capture_active
            or (sequence is not None and not sequence.done())
        )

    def use_recommended(self) -> None:
        value = self.panel.recommended_s
        if value is None or self._capturing():
            return  # never change the Capture exposure while any capture runs
        seconds = self.owner.window.capture.seconds
        seconds.setValue(value)
        self.panel.status.setText(
            f"Capture exposure set to {seconds.value():g} s; gain and filter unchanged"
        )
        self.owner.log(f"Capture exposure set to the ladder's recommended {seconds.value():g} s")

    def update_actions(self) -> None:
        panel, capture = self.panel, self.owner.window.capture
        panel.start.setEnabled(not self.active and capture.start.isEnabled())
        panel.cancel.setEnabled(self.active)
        panel.steps.setEnabled(not self.active)
        panel.use.setEnabled(not self._capturing() and panel.recommended_s is not None)
        if not self._ran:
            panel.status.setText(
                "Ready · uses the applied gain and filter"
                if capture.start.isEnabled()
                else "Connect a camera and Apply its settings first"
                if self.owner.equipment.camera is None
                else "Apply or Refresh pending camera, filter and focus changes to run"
            )
