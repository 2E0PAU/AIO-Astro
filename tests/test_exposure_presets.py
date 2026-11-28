from dataclasses import replace

import pytest

from aio_astro.domain.exposure_presets import (
    SEESTAR_S30_PRO_TELEPHOTO_PRESETS,
    ExposurePreset,
    PresetPurpose,
    is_seestar_s30_pro_telephoto,
    presets_for_camera,
    problem,
)
from aio_astro.domain.imaging import CameraControls, ExposureLimits, IntegerControl

# Capabilities reported live by the Seestar S30 Pro telephoto camera (work log 2026-10-18).
SEESTAR = CameraControls(
    ExposureLimits(0.00003, 2000, 0.000001),
    IntegerControl(80, 0, 600),
    IntegerControl(0, 0, 0),
)


@pytest.mark.parametrize(
    "name",
    [
        "Seestar S30P-PCD Telephoto Camera",
        "SEESTAR S30P-PCD TELEPHOTO CAMERA",
        "ZWO Seestar S30 Pro telephoto",
    ],
)
def test_seestar_s30_pro_telephoto_names_have_presets(name):
    assert is_seestar_s30_pro_telephoto(name)
    assert presets_for_camera(name) == SEESTAR_S30_PRO_TELEPHOTO_PRESETS


@pytest.mark.parametrize(
    "name",
    [
        "Seestar S30P-PCD Wide Angle Camera",
        "Seestar S50 Telephoto Camera",
        "Seestar S30 Telephoto Camera",  # non-Pro S30: different sensor and field
        "ZWO ASI2600MC Pro",
        "AIO simulated camera",
        "",
        None,
    ],
)
def test_other_cameras_including_the_wide_camera_have_no_presets(name):
    assert presets_for_camera(name) == ()


def by_seconds(purpose, gain=200):
    return {
        p.exposure_s: p
        for p in SEESTAR_S30_PRO_TELEPHOTO_PRESETS
        if p.purpose == purpose and p.gain == gain
    }


def test_seestar_presets_follow_the_recorded_evidence():
    presets = SEESTAR_S30_PRO_TELEPHOTO_PRESETS
    solve = by_seconds(PresetPurpose.PLATE_SOLVE)
    assert (solve[2].filter_name, solve[5].filter_name) == ("LP", None)
    assert "3/3" in solve[2].evidence
    focus = by_seconds(PresetPurpose.AUTOFOCUS)
    assert set(focus) == {2} and focus[2].filter_name == "LP"
    science = by_seconds(PresetPurpose.SCIENCE)
    assert sorted(science) == [10, 20, 30, 60, 90, 120, 180, 240, 300]
    assert "599" in science[60].evidence  # every Seestar-app sub: 60 s, gain 200, LP
    assert all(p.filter_name == "LP" for p in science.values())
    # Only steps beyond the Seestar app's 1-minute limit are experimental.
    assert {s for s, p in science.items() if p.experimental} == {90, 120, 180, 240, 300}
    low_gain = by_seconds(PresetPurpose.SCIENCE, gain=100)
    assert set(low_gain) == {300} and low_gain[300].experimental
    assert "untested" in low_gain[300].evidence
    assert all(p.gain in (100, 200) for p in presets)
    assert len({p.label for p in presets}) == len(presets)
    assert "experimental" in science[300].label and "experimental" not in science[60].label


def test_every_seestar_preset_fits_the_reported_seestar_capabilities():
    assert all(problem(p, SEESTAR) is None for p in SEESTAR_S30_PRO_TELEPHOTO_PRESETS)


def test_presets_never_exceed_driver_reported_limits():
    shorter = replace(SEESTAR, exposure=ExposureLimits(0.001, 200, 0.001))
    reasons = {p.exposure_s: problem(p, shorter) for p in SEESTAR_S30_PRO_TELEPHOTO_PRESETS}
    assert reasons[240] and "outside the driver's 0.001–200 s" in reasons[240]
    assert reasons[300] and reasons[180] is None
    low_gain = replace(SEESTAR, gain=IntegerControl(50, 0, 150))
    assert all(
        problem(p, low_gain) == "gain 200 is outside the driver's 0–150 range"
        for p in SEESTAR_S30_PRO_TELEPHOTO_PRESETS
        if p.gain == 200
    )


@pytest.mark.parametrize(
    "controls,reason",
    [
        (CameraControls(gain=IntegerControl(80, 0, 600)), "no exposure limits"),
        (CameraControls(ExposureLimits(0.001, 2000, 0.001)), "no gain control"),
        (
            CameraControls(
                ExposureLimits(0.001, 2000, 0.001), IntegerControl(0, 0, 1, ("Low", "High"))
            ),
            "named gain modes",
        ),
        (
            CameraControls(ExposureLimits(0.001, 2000, 0.001), IntegerControl(200, 200, 200)),
            "fixed by the driver",
        ),
    ],
)
def test_presets_need_reported_exposure_limits_and_numeric_gain(controls, reason):
    assert reason in problem(SEESTAR_S30_PRO_TELEPHOTO_PRESETS[0], controls)


@pytest.mark.parametrize(
    "fields",
    [
        {"name": " "},
        {"exposure_s": 0},
        {"exposure_s": float("nan")},
        {"exposure_s": True},
        {"gain": -1},
        {"gain": 2.5},
        {"filter_name": ""},
        {"purpose": "imaging"},
    ],
)
def test_invalid_presets_are_rejected(fields):
    values = {
        "name": "Test",
        "purpose": PresetPurpose.SCIENCE,
        "exposure_s": 10,
        "gain": 200,
        "filter_name": "LP",
        "mounting_note": "",
        "evidence": "",
        **fields,
    }
    with pytest.raises(ValueError):
        ExposurePreset(**values)
