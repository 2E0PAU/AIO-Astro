"""Exposure ladder: one test frame per step, measured to find the longest usable sub.

The ladder never changes camera or accessory settings: every frame uses the gain and
filter that are applied when it starts (a change during the ladder stops it). Frames are
ordinary atomic FITS captures labelled ``OBSPURP = EXPOSURE_TEST`` under
``<output>/exposure-test/<UTC timestamp>-<id>/``, so they never enter the science live stack.

Each frame is measured on linear data with ``services.star_quality`` (stars, HFR,
eccentricity) plus the raw background median and the fraction of saturated 16-bit
samples. The first step is the reference. A step passes when, compared with it:

* eccentricity ≤ reference + 0.10 (trailing or field rotation elongates stars),
* HFR ≤ 1.2 × reference (blur from tracking error or wind),
* star count ≥ 0.8 × reference (cloud, dew or lost tracking; every detected star is
  counted, without the cap used for autofocus and stacking),
* saturated fraction ≤ 0.001.

The recommendation is the longest passing step, as measured on this night, target and
altitude — not a guarantee. The ladder stops after two consecutive failing steps.
"""

import asyncio
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np

from aio_astro import __version__
from aio_astro.domain.errors import DeviceError
from aio_astro.domain.imaging import ExposureLimits
from aio_astro.domain.models import Exposure, FrameType, ImageFrame, Target
from aio_astro.services.json_store import atomic_write_json
from aio_astro.services.preparation_capture import capture_saved
from aio_astro.services.star_quality import analyse_stars

PURPOSE = "EXPOSURE_TEST"
DEFAULT_STEPS_S = (30.0, 60.0, 90.0, 120.0, 180.0, 240.0, 300.0)
MAX_STEPS = 20
REPORT_NAME = "exposure-ladder.json"
REPORT_VERSION = 1
SATURATION_FRACTION_OF_FULL_SCALE = 0.99
"""A 16-bit sample at or above 99 % of 65535 counts as saturated."""
STATEMENT = (
    "Measured on this night, target and altitude with the applied gain and filter; "
    "not a guarantee for other conditions."
)


@dataclass(frozen=True, slots=True)
class LadderCriteria:
    max_eccentricity_increase: float = 0.10
    max_hfr_ratio: float = 1.2
    min_star_ratio: float = 0.8
    max_saturated_fraction: float = 0.001
    min_reference_stars: int = 5


DEFAULT_CRITERIA = LadderCriteria()


@dataclass(frozen=True, slots=True)
class StepMeasurement:
    exposure_s: float
    stars: int
    hfr_px: float | None
    eccentricity: float | None
    background_adu: float
    saturated_fraction: float | None  # None: not measurable (not 16-bit integer data)
    path: Path | None = None
    gain: int | None = None
    filter_name: str | None = None
    reported_exposure_s: float | None = None  # duration the frame records, if different


@dataclass(frozen=True, slots=True)
class StepVerdict:
    passed: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LadderEvaluation:
    verdicts: tuple[StepVerdict, ...]
    recommended: int | None  # index into the measurements
    reference_problem: str | None = None

    @property
    def stop_early(self) -> bool:
        """Stop when the reference is unusable or the last two steps both failed."""
        if self.reference_problem:
            return True
        return len(self.verdicts) >= 2 and not any(v.passed for v in self.verdicts[-2:])


@dataclass(slots=True)
class LadderReport:
    directory: Path
    requested_steps: tuple[float, ...]
    measurements: list[StepMeasurement] = field(default_factory=list)
    evaluation: LadderEvaluation = LadderEvaluation((), None)
    status: str = "running"
    instrument: str | None = None
    simulated: bool = False
    target: str | None = None
    notes: tuple[str, ...] = ()

    @property
    def recommended_exposure_s(self) -> float | None:
        index = self.evaluation.recommended
        return None if index is None else self.measurements[index].exposure_s

    @property
    def path(self) -> Path:
        return self.directory / REPORT_NAME


def parse_steps(
    text: str, limits: ExposureLimits | None
) -> tuple[tuple[float, ...], tuple[str, ...]]:
    """Seconds from comma/space separated ``text``, sorted, clamped to driver limits.

    Returns the steps and notes describing any clamping, removal or reordering.
    """
    tokens = [token for token in re.split(r"[,\s;]+", text.strip()) if token]
    if not tokens:
        raise ValueError("Enter at least one exposure step in seconds, e.g. 30, 60, 90")
    values = []
    for token in tokens:
        try:
            value = float(token.removesuffix("s"))
        except ValueError:
            raise ValueError(f"Exposure step {token!r} is not a number of seconds") from None
        if not isfinite(value) or value <= 0:
            raise ValueError("Exposure steps must be positive, finite seconds")
        values.append(value)
    notes = []
    if limits is not None:
        clamped = [min(max(value, limits.minimum), limits.maximum) for value in values]
        if any(a != b for a, b in zip(values, clamped, strict=True)):
            notes.append(
                f"Steps clamped to the driver's {limits.minimum:g}–{limits.maximum:g} s range"
            )
        values = clamped
    steps = tuple(sorted(set(values)))
    if list(steps) != values:
        notes.append("Steps sorted shortest first; duplicates removed")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"Use at most {MAX_STEPS} exposure steps")
    return steps, tuple(notes)


def saturated_fraction(data: np.ndarray) -> float | None:
    """Fraction of 16-bit samples at ≥ 99 % of full scale; ``None`` for other data."""
    if data.dtype != np.uint16:
        return None
    level = SATURATION_FRACTION_OF_FULL_SCALE * np.iinfo(np.uint16).max
    return float(np.count_nonzero(data >= level) / data.size)


def measure_frame(
    frame: ImageFrame, path: Path | None = None, requested_s: float | None = None
) -> StepMeasurement:
    """Star quality on the linear display data; background and saturation on raw samples.

    The step is identified by ``requested_s`` when given; the frame's own (driver-reported
    or requested) duration is kept as ``reported_exposure_s`` when it differs.
    """
    # Uncapped: a capped count would hide lost stars in dense fields.
    quality, _stars = analyse_stars(frame.display_data, limit=None)
    raw = frame.data
    step = max(1, int(np.ceil(max(raw.shape[:2]) / 1800)))
    settings = frame.camera_settings
    recorded = frame.exposure.seconds
    return StepMeasurement(
        recorded if requested_s is None else requested_s,
        quality.stars,
        quality.hfr,
        quality.eccentricity,
        float(np.median(raw[::step, ::step])),
        saturated_fraction(raw),
        path,
        settings.gain if settings else None,
        frame.filter_name,
        None if requested_s is None or recorded == requested_s else recorded,
    )


def pedestal_adu(measurements: Sequence[StepMeasurement]) -> float | None:
    """Intercept of background against exposure (least squares), or ``None``.

    Sky background grows linearly with exposure, so the intercept at 0 s estimates the
    bias pedestal. It needs at least two distinct exposure lengths.
    """
    if len({m.exposure_s for m in measurements}) < 2:
        return None
    seconds = np.array([m.exposure_s for m in measurements], dtype=float)
    background = np.array([m.background_adu for m in measurements], dtype=float)
    _slope, intercept = np.polyfit(seconds, background, 1)
    return float(intercept)


def evaluate(
    measurements: Sequence[StepMeasurement], criteria: LadderCriteria = DEFAULT_CRITERIA
) -> LadderEvaluation:
    """Pass/fail each step against the first, and pick the longest passing step."""
    if not measurements:
        return LadderEvaluation((), None)
    reference = measurements[0]
    if reference.stars < criteria.min_reference_stars or reference.hfr_px is None:
        problem = (
            f"The first step ({reference.exposure_s:g} s) measured {reference.stars} stars; "
            f"the ladder needs at least {criteria.min_reference_stars} as its reference. "
            "Check focus, filter, cloud and target, or start with a longer step."
        )
        verdicts = tuple(StepVerdict(False, ("no usable reference",)) for _ in measurements)
        return LadderEvaluation(verdicts, None, problem)
    verdicts = []
    for step in measurements:
        reasons = []
        if step.stars < criteria.min_star_ratio * reference.stars:
            reasons.append(f"stars {step.stars} < {criteria.min_star_ratio:g} × {reference.stars}")
        if step.hfr_px is None:
            reasons.append("no measurable HFR")
        elif step.hfr_px > criteria.max_hfr_ratio * reference.hfr_px:
            reasons.append(
                f"HFR {step.hfr_px:.2f} > {criteria.max_hfr_ratio:g} × {reference.hfr_px:.2f} px"
            )
        if step.eccentricity is None or reference.eccentricity is None:
            reasons.append("no measurable eccentricity")
        elif step.eccentricity > reference.eccentricity + criteria.max_eccentricity_increase:
            reasons.append(
                f"eccentricity {step.eccentricity:.2f} > {reference.eccentricity:.2f} + "
                f"{criteria.max_eccentricity_increase:g}"
            )
        if (
            step.saturated_fraction is not None
            and step.saturated_fraction > criteria.max_saturated_fraction
        ):
            reasons.append(
                f"saturated {step.saturated_fraction:.2%} > {criteria.max_saturated_fraction:.1%}"
            )
        verdicts.append(StepVerdict(not reasons, tuple(reasons)))
    passing = [i for i, verdict in enumerate(verdicts) if verdict.passed]
    recommended = max(passing, key=lambda i: measurements[i].exposure_s) if passing else None
    return LadderEvaluation(tuple(verdicts), recommended)


def report_json(report: LadderReport, criteria: LadderCriteria) -> dict[str, Any]:
    pedestal = pedestal_adu(report.measurements)
    steps = []
    for index, step in enumerate(report.measurements):
        verdict = (
            report.evaluation.verdicts[index]
            if index < len(report.evaluation.verdicts)
            else StepVerdict(False, ("not evaluated",))
        )
        steps.append(
            {
                "exposure_s": step.exposure_s,
                "frame_exposure_s": step.reported_exposure_s or step.exposure_s,
                "file": step.path.name if step.path else None,
                "stars": step.stars,
                "hfr_px": step.hfr_px,
                "eccentricity": step.eccentricity,
                "background_adu": step.background_adu,
                "background_above_pedestal_adu": (
                    None if pedestal is None else step.background_adu - pedestal
                ),
                "saturated_fraction": step.saturated_fraction,
                "gain": step.gain,
                "filter": step.filter_name,
                "passed": verdict.passed,
                "reasons": list(verdict.reasons),
            }
        )
    return {
        "version": REPORT_VERSION,
        "kind": "AIO Astro exposure ladder",
        "software": f"AIO-Astro {__version__}",
        "written_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "status": report.status,
        "instrument": report.instrument,
        "simulated": report.simulated,
        "target": report.target,
        "purpose": PURPOSE,
        "requested_steps_s": list(report.requested_steps),
        "criteria": asdict(criteria),
        "pedestal_adu": pedestal,
        "pedestal_method": (
            "Least-squares intercept of raw background median against exposure; "
            "an estimate of bias, not a measured bias frame"
        ),
        "saturation_level": "16-bit samples ≥ 99 % of 65535; null when not 16-bit data",
        "steps": steps,
        "reference_problem": report.evaluation.reference_problem,
        "recommended_exposure_s": report.recommended_exposure_s,
        "statement": STATEMENT,
        "notes": list(report.notes),
    }


async def _complete(work) -> tuple[Any, bool]:
    """Await ``work`` to the end even when stopped; return (result, stop requested).

    Like the sequencer's FITS commit, repeated stop requests wait for the thread to
    finish, so its result is never lost and never lands after a later write.
    """
    task = asyncio.ensure_future(work)
    cancelled = False
    while True:
        try:
            return await asyncio.shield(task), cancelled
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True


class ExposureLadder:
    """Capture and measure one frame per step; cancellation keeps every saved FITS."""

    def __init__(
        self,
        camera,
        *,
        filter_wheel=None,
        on_capture=None,
        on_step: Callable[[LadderReport], None] | None = None,
        criteria: LadderCriteria = DEFAULT_CRITERIA,
    ) -> None:
        self.camera, self.filter_wheel = camera, filter_wheel
        self.on_capture, self.on_step = on_capture, on_step
        self.criteria = criteria

    async def run(
        self,
        steps: Sequence[float],
        output: Path,
        *,
        target: Target | None = None,
        debayer: bool = True,
        notes: Sequence[str] = (),
        started: datetime | None = None,
    ) -> LadderReport:
        if not steps:
            raise ValueError("The exposure ladder needs at least one step")
        stamp = (started or datetime.now(UTC)).astimezone(UTC)
        directory = output / "exposure-test" / f"{stamp:%Y%m%dT%H%M%S}-{uuid4().hex[:8]}"
        await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=False)
        report = LadderReport(
            directory,
            tuple(steps),
            target=target.name if target else None,
            notes=tuple(notes),
        )
        saved: list[tuple[float, ImageFrame, Path]] = []  # committed, not yet measured
        current = [steps[0]]

        def receive(event) -> None:
            if event.frame is not None and event.path is not None:
                saved.append((current[0], event.frame, event.path))
            if self.on_capture:
                self.on_capture(event)

        try:
            for seconds in steps:
                current[0] = seconds
                await capture_saved(
                    self.camera,
                    Exposure(seconds, FrameType.LIGHT),
                    directory,
                    target=target,
                    purpose=PURPOSE,
                    filter_wheel=self.filter_wheel,
                    on_event=receive,
                    debayer=debayer,
                )
                first = report.measurements[0] if report.measurements else None
                await self._measure_saved(report, saved)
                measurement = report.measurements[-1]
                if first is not None and (
                    measurement.gain != first.gain or measurement.filter_name != first.filter_name
                ):
                    report.status = "stopped: gain or filter changed"
                    raise DeviceError(
                        "Gain or filter changed during the exposure ladder; its frames are not "
                        "comparable. Refresh camera controls and run it again."
                    )
                stop = report.evaluation.stop_early and seconds != steps[-1]
                report.status = (
                    "stopped early" if stop else "complete" if seconds == steps[-1] else "running"
                )
                data = report_json(report, self.criteria)  # snapshot on the event loop
                _, stopped = await _complete(
                    asyncio.to_thread(atomic_write_json, report.path, data)
                )
                self._notify(report)
                if stopped:
                    raise asyncio.CancelledError  # the cancelled report now follows it
                if stop:
                    break
            return report
        except asyncio.CancelledError:
            # A frame committed before the stop request is measured and listed too.
            try:
                await self._measure_saved(report, saved, reraise=False)
            except Exception as exc:
                report.notes = (
                    *report.notes,
                    f"A frame saved before Cancel was not measured: {exc}",
                )
            report.status = "cancelled"
            self._write(report)  # small JSON; must not be lost to a second cancellation
            self._notify(report)
            raise
        except Exception:
            if report.status in ("running", "complete", "stopped early"):
                report.status = "failed"
            self._write(report)
            self._notify(report)
            raise

    async def _measure_saved(
        self, report: LadderReport, saved: list, *, reraise: bool = True
    ) -> None:
        """Measure and append every committed frame, even across stop requests."""
        cancelled = False
        while saved:
            seconds, frame, path = saved.pop(0)
            report.instrument, report.simulated = frame.instrument, frame.simulated
            measurement, stopped = await _complete(
                asyncio.to_thread(measure_frame, frame, path, seconds)
            )
            cancelled = cancelled or stopped
            report.measurements.append(measurement)
            report.evaluation = evaluate(report.measurements, self.criteria)
        if cancelled and reraise:
            raise asyncio.CancelledError

    def _write(self, report: LadderReport) -> None:
        atomic_write_json(report.path, report_json(report, self.criteria))

    def _notify(self, report: LadderReport) -> None:
        if self.on_step:
            self.on_step(report)
