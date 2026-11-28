import asyncio
import json
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from aio_astro.adapters.simulator import SimulatedCamera
from aio_astro.domain.accessories import FilterState
from aio_astro.domain.errors import DeviceError
from aio_astro.domain.imaging import ExposureLimits
from aio_astro.domain.models import Exposure, ImageFrame, Target
from aio_astro.domain.stacking import RejectionRules
from aio_astro.services.exposure_ladder import (
    DEFAULT_STEPS_S,
    PURPOSE,
    REPORT_NAME,
    ExposureLadder,
    LadderCriteria,
    StepMeasurement,
    evaluate,
    measure_frame,
    parse_steps,
    pedestal_adu,
    saturated_fraction,
)
from aio_astro.services.live_stack import LiveStack

SEESTAR_LIMITS = ExposureLimits(0.00003, 2000, 0.000001)


def step(seconds, stars=100, hfr=2.0, ecc=0.30, background=1200.0, saturated=0.0):
    return StepMeasurement(seconds, stars, hfr, ecc, background, saturated)


# --- Steps -------------------------------------------------------------------------------


def test_default_steps_parse_unchanged():
    text = ", ".join(f"{s:g}" for s in DEFAULT_STEPS_S)
    assert parse_steps(text, SEESTAR_LIMITS) == (DEFAULT_STEPS_S, ())


def test_steps_are_clamped_to_driver_limits_sorted_and_deduplicated():
    limits = ExposureLimits(0.001, 200, 0.001)
    steps, notes = parse_steps("300 60; 30s,  240 60", limits)
    assert steps == (30, 60, 200)
    assert any("clamped to the driver's 0.001–200 s" in note for note in notes)
    assert any("sorted" in note for note in notes)
    assert parse_steps("0.00001", limits)[0] == (0.001,)
    assert parse_steps("5 10", None) == ((5, 10), ())


@pytest.mark.parametrize("text", ["", "  ", "thirty", "-5", "0", "nan", "inf"])
def test_invalid_steps_are_rejected(text):
    with pytest.raises(ValueError):
        parse_steps(text, SEESTAR_LIMITS)


def test_too_many_steps_are_rejected():
    with pytest.raises(ValueError, match="at most 20"):
        parse_steps(" ".join(str(i) for i in range(1, 22)), SEESTAR_LIMITS)


# --- Recommendation ----------------------------------------------------------------------


def test_recommends_the_longest_step_that_passes_every_criterion():
    result = evaluate(
        [
            step(30),
            step(60, stars=90, hfr=2.3, ecc=0.38),  # within every margin
            step(90, ecc=0.41),  # eccentricity 0.30 + 0.10 exceeded
            step(120, hfr=2.5),  # HFR > 1.2 × 2.0
            step(180, stars=79),  # stars < 0.8 × 100
            step(240, saturated=0.0011),  # saturated > 0.001
        ]
    )
    assert [v.passed for v in result.verdicts] == [True, True, False, False, False, False]
    assert result.recommended == 1
    assert "eccentricity 0.41 > 0.30 + 0.1" in result.verdicts[2].reasons
    assert any("HFR 2.50" in r for r in result.verdicts[3].reasons)
    assert any("stars 79" in r for r in result.verdicts[4].reasons)
    assert any("saturated" in r for r in result.verdicts[5].reasons)


def test_a_later_passing_step_after_one_failure_is_still_recommended():
    result = evaluate([step(30), step(60, ecc=0.5), step(90)])
    assert result.recommended == 2
    assert not result.stop_early


def test_two_consecutive_failures_stop_the_ladder():
    assert not evaluate([step(30), step(60, ecc=0.5)]).stop_early
    result = evaluate([step(30), step(60, ecc=0.5), step(90, hfr=3)])
    assert result.stop_early and result.recommended == 0


def test_unusable_reference_stops_without_a_recommendation():
    result = evaluate([step(30, stars=4), step(60)])
    assert result.recommended is None and result.stop_early
    assert "measured 4 stars" in result.reference_problem
    assert not any(v.passed for v in result.verdicts)
    assert evaluate([step(30, hfr=None)]).reference_problem


def test_unmeasurable_saturation_is_not_failed_or_invented():
    result = evaluate([step(30, saturated=None), step(60, saturated=None)])
    assert result.recommended == 1


def test_reference_step_can_itself_fail_saturation():
    result = evaluate([step(30, saturated=0.01), step(60, saturated=0.02)])
    assert result.recommended is None and result.stop_early


def test_criteria_are_configurable():
    loose = LadderCriteria(max_eccentricity_increase=0.3)
    assert evaluate([step(30), step(60, ecc=0.5)], loose).recommended == 1


def test_pedestal_is_the_background_intercept():
    measurements = [step(s, background=1109 + 4.5 * s) for s in (30, 60, 120)]
    assert pedestal_adu(measurements) == pytest.approx(1109)
    assert pedestal_adu(measurements[:1]) is None
    assert pedestal_adu([step(30), step(30)]) is None


def test_saturation_is_measured_only_for_16_bit_samples():
    data = np.zeros((10, 10), dtype=np.uint16)
    data[0, :3] = 65535
    data[1, 0] = 64900  # ≥ 99 % of full scale
    data[1, 1] = 64000
    assert saturated_fraction(data) == pytest.approx(0.04)
    assert saturated_fraction(data.astype(np.float32)) is None
    assert saturated_fraction(data.astype(np.uint32)) is None


# --- Runner ------------------------------------------------------------------------------


async def connected_camera(**kwargs):
    camera = SimulatedCamera(time_scale=0, **kwargs)
    await camera.connect()
    return camera


async def test_simulator_ladder_saves_labelled_frames_and_writes_a_report(tmp_path):
    camera = await connected_camera()
    reports = []
    captured = []
    target = Target("M31", 0.7123, 41.2692)
    report = await ExposureLadder(camera, on_step=reports.append, on_capture=captured.append).run(
        (1, 2, 4), tmp_path, target=target, notes=("test note",)
    )
    assert report.status == "complete"
    assert report.directory.parent == tmp_path / "exposure-test"
    assert [m.exposure_s for m in report.measurements] == [1, 2, 4]
    assert len(reports) == 3 and reports[-1] is report
    assert sum(event.state == "saved" for event in captured) == 3
    paths = sorted(report.directory.glob("*.fits"))
    assert len(paths) == 3
    for path in paths:
        with fits.open(path, checksum=True) as hdus:
            assert hdus[0].header["OBSPURP"] == PURPOSE
            assert hdus[0].header["SIMULATE"]
            assert hdus[0].header["OBJECT"] == "M31"
            assert hdus[0].verify_checksum() == 1
    data = json.loads((report.directory / REPORT_NAME).read_text())
    assert data["status"] == "complete" and data["simulated"] is True
    assert data["purpose"] == "EXPOSURE_TEST" and data["target"] == "M31"
    assert data["recommended_exposure_s"] == report.recommended_exposure_s
    assert data["requested_steps_s"] == [1, 2, 4]
    assert [s["exposure_s"] for s in data["steps"]] == [1, 2, 4]
    assert {s["file"] for s in data["steps"]} == {p.name for p in paths}
    assert all(s["gain"] == 100 for s in data["steps"])  # applied gain, not changed
    assert data["pedestal_adu"] is not None
    assert data["steps"][0]["background_above_pedestal_adu"] is not None
    assert "not a guarantee" in data["statement"] and data["notes"] == ["test note"]
    assert data["criteria"]["max_hfr_ratio"] == 1.2


async def test_ladder_never_changes_camera_settings(tmp_path):
    camera = await connected_camera()
    before = await camera.controls()

    async def refuse(changes):
        raise AssertionError("The ladder must not configure the camera")

    camera.configure = refuse
    await ExposureLadder(camera).run((1, 2), tmp_path)
    assert await camera.controls() == before


class ScriptedCamera:
    """Simulator frames, optionally replaced by a blank sky for chosen steps."""

    def __init__(self, camera, blank_from=None):
        self.camera, self.blank_from = camera, blank_from
        self.exposures = []

    async def capture(self, exposure):
        self.exposures.append(exposure.seconds)
        frame = await self.camera.capture(exposure)
        if self.blank_from is not None and exposure.seconds >= self.blank_from:
            noise = np.random.default_rng(1).normal(700, 5, frame.data.shape)
            frame = replace(frame, data=noise.astype(np.uint16))
        return frame


async def test_two_consecutive_failing_steps_stop_early_and_keep_files(tmp_path):
    camera = ScriptedCamera(await connected_camera(), blank_from=2)
    report = await ExposureLadder(camera).run((1, 2, 3, 4, 5), tmp_path)
    assert camera.exposures == [1, 2, 3]
    assert report.status == "stopped early"
    assert report.recommended_exposure_s == 1
    assert len(list(report.directory.glob("*.fits"))) == 3
    assert json.loads(report.path.read_text())["status"] == "stopped early"


async def test_unusable_first_step_stops_after_one_frame(tmp_path):
    camera = ScriptedCamera(await connected_camera(), blank_from=0)
    report = await ExposureLadder(camera).run((1, 2), tmp_path)
    assert camera.exposures == [1]
    assert report.evaluation.reference_problem
    assert json.loads(report.path.read_text())["reference_problem"]


async def test_cancellation_keeps_saved_frames_and_records_the_report(tmp_path):
    camera = await connected_camera()
    camera._time_scale = 1  # 1 s simulated exposure: cancel while the second exposes
    reports = []
    measured = asyncio.Event()

    def on_step(report):
        reports.append(report)
        measured.set()

    ladder = ExposureLadder(camera, on_step=on_step)
    task = asyncio.create_task(ladder.run((0.01, 30), tmp_path))
    await asyncio.wait_for(measured.wait(), 10)
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    report = reports[-1]
    assert report.status == "cancelled"
    assert len(list(report.directory.glob("*.fits"))) == 1
    data = json.loads(report.path.read_text())
    assert data["status"] == "cancelled" and len(data["steps"]) == 1


async def test_a_gain_change_during_the_ladder_stops_it(tmp_path):
    camera = await connected_camera()
    original = camera.capture

    async def capture(exposure):
        frame = await original(exposure)
        if exposure.seconds > 1:
            frame = replace(frame, camera_settings=replace(frame.camera_settings, gain=300))
        return frame

    camera.capture = capture
    reports = []
    with pytest.raises(DeviceError, match="not comparable"):
        await ExposureLadder(camera, on_step=reports.append).run((1, 2, 3), tmp_path)
    assert reports[-1].status == "stopped: gain or filter changed"
    assert len(list(reports[-1].directory.glob("*.fits"))) == 2


async def test_filter_is_recorded_from_the_wheel_and_never_selected(tmp_path):
    class Wheel:
        selections = 0

        async def status(self):
            return FilterState(("Dark", "IR", "LP"), 2)

        async def select(self, position):
            Wheel.selections += 1

    camera = await connected_camera()
    report = await ExposureLadder(camera, filter_wheel=Wheel()).run((1,), tmp_path)
    assert report.measurements[0].filter_name == "LP"
    assert Wheel.selections == 0
    with fits.open(report.measurements[0].path) as hdus:
        assert hdus[0].header["FILTER"] == "LP"


async def test_exposure_test_frames_never_enter_the_live_stack(tmp_path):
    camera = await connected_camera()
    frame = replace(await camera.capture(Exposure(2)), purpose=PURPOSE)
    stack = LiveStack()
    result = stack.add(frame, tmp_path / "x.fits", RejectionRules())
    assert not result["decision"].accepted
    assert "Preparation exposures" in result["decision"].reason
    assert stack.accepted == 0


def test_capture_purposes_are_validated():
    data = np.zeros((20, 20), dtype=np.uint16)
    when = datetime.now(UTC)
    assert ImageFrame(data, when, Exposure(1), "x", purpose=PURPOSE).purpose == PURPOSE
    with pytest.raises(ValueError, match="Unknown capture purpose"):
        ImageFrame(data, when, Exposure(1), "x", purpose="TEST")


async def test_measurement_uses_raw_background_and_linear_stars(tmp_path):
    camera = await connected_camera()
    frame = await camera.capture(Exposure(2))
    measured = measure_frame(frame, Path("frame.fits"))
    assert measured.stars > 10 and measured.hfr_px > 0
    assert measured.background_adu == pytest.approx(np.median(frame.data), abs=2)
    assert measured.saturated_fraction == pytest.approx(saturated_fraction(frame.data))
    assert measured.gain == 100 and measured.path == Path("frame.fits")
    assert measured.exposure_s == 2 and measured.reported_exposure_s is None
    # The step is the requested length; a different recorded duration is kept beside it.
    labelled = measure_frame(frame, requested_s=3)
    assert (labelled.exposure_s, labelled.reported_exposure_s) == (3, 2)


# --- Review regressions ------------------------------------------------------------------


def grid_field(stars, shape=(640, 900), spacing=20, seed=4):
    """``stars`` well separated Gaussian stars on a noisy 16-bit sky."""
    rng = np.random.default_rng(seed)
    image = rng.normal(1300, 8, shape)
    rows, columns = (shape[0] - 20) // spacing, (shape[1] - 20) // spacing
    centres = [(12 + r * spacing, 12 + c * spacing) for r in range(rows) for c in range(columns)]
    assert len(centres) >= stars
    yy, xx = np.mgrid[-5:6, -5:6]
    for y, x in centres[:stars]:
        image[y - 5 : y + 6, x - 5 : x + 6] += rng.uniform(1500, 6000) * np.exp(
            -(yy**2 + xx**2) / 4.0
        )
    return np.clip(image, 0, 65535).astype(np.uint16)


def test_star_count_is_not_capped_so_lost_stars_fail_the_step():
    when = datetime.now(UTC)
    dense = measure_frame(ImageFrame(grid_field(1100), when, Exposure(30), "x"))
    thinned = measure_frame(ImageFrame(grid_field(600), when, Exposure(60), "x"))
    assert dense.stars > 1000  # not stopped at the 500 used for stacking and autofocus
    assert 550 < thinned.stars < 0.8 * dense.stars
    evaluation = evaluate([dense, thinned])
    assert not evaluation.verdicts[1].passed
    assert any(reason.startswith("stars ") for reason in evaluation.verdicts[1].reasons)
    assert evaluation.recommended == 0


async def cancel_when(signal, task):
    await asyncio.wait_for(signal.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def thread_signal():
    loop, event = asyncio.get_running_loop(), asyncio.Event()
    return event, lambda: loop.call_soon_threadsafe(event.set)


async def test_cancel_while_measuring_still_lists_the_saved_frame(tmp_path, monkeypatch):
    from aio_astro.services import exposure_ladder

    event, signal = thread_signal()
    original = exposure_ladder.measure_frame

    def slow(frame, path, seconds):
        if seconds == 2:
            signal()
            time.sleep(0.5)
        return original(frame, path, seconds)

    monkeypatch.setattr(exposure_ladder, "measure_frame", slow)
    reports = []
    task = asyncio.create_task(
        ExposureLadder(await connected_camera(), on_step=reports.append).run((1, 2, 4), tmp_path)
    )
    await cancel_when(event, task)
    report = reports[-1]
    files = sorted(p.name for p in report.directory.glob("*.fits"))
    data = json.loads(report.path.read_text())
    assert data["status"] == "cancelled"
    assert [s["exposure_s"] for s in data["steps"]] == [1, 2]
    assert sorted(s["file"] for s in data["steps"]) == files


async def test_cancel_during_the_fits_commit_still_lists_the_saved_frame(tmp_path, monkeypatch):
    from aio_astro.services.storage import FitsStore

    event, signal = thread_signal()
    original = FitsStore.save

    def slow(self, frame, output, target=None):
        if frame.exposure.seconds == 2:
            signal()
            time.sleep(0.5)
        return original(self, frame, output, target)

    monkeypatch.setattr(FitsStore, "save", slow)
    reports = []
    task = asyncio.create_task(
        ExposureLadder(await connected_camera(), on_step=reports.append).run((1, 2, 4), tmp_path)
    )
    await cancel_when(event, task)
    report = reports[-1]
    files = sorted(p.name for p in report.directory.glob("*.fits"))
    data = json.loads(report.path.read_text())
    assert len(files) == 2 and data["status"] == "cancelled"
    assert sorted(s["file"] for s in data["steps"]) == files


async def test_cancel_during_a_report_write_leaves_the_cancelled_report(tmp_path, monkeypatch):
    from aio_astro.services import exposure_ladder

    event, signal = thread_signal()
    original = exposure_ladder.atomic_write_json

    def slow(path, data):
        if threading.current_thread() is not threading.main_thread():
            signal()
            time.sleep(0.3)  # e.g. fsync on a slow USB disk
        original(path, data)

    monkeypatch.setattr(exposure_ladder, "atomic_write_json", slow)
    task = asyncio.create_task(ExposureLadder(await connected_camera()).run((1, 2), tmp_path))
    await cancel_when(event, task)
    await asyncio.sleep(0.5)  # nothing may land after the final write
    (report,) = (tmp_path / "exposure-test").glob(f"*/{REPORT_NAME}")
    assert json.loads(report.read_text())["status"] == "cancelled"
