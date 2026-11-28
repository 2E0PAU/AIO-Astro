"""Suggested exposure/gain starting points for cameras with documented evidence.

A preset only proposes values: the user still presses Apply (camera gain) and Select
filter (filter wheel), and each preset is checked against the capabilities the connected
driver reports before it can be chosen. Nothing here talks to hardware.

Evidence (see docs/SEESTAR.md): the Seestar S30 Pro telephoto camera reported gain
0..600 and exposure 30 µs..2,000 s over Alpaca; every one of 599 Seestar-app subs that
were inspected is 60 s at gain 200 with the LP filter; AIO Astro captures at 2 s, gain
200 with LP solved 3/3 in ASTAP once the image height was ≈3.9°.
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite

from aio_astro.domain.imaging import CameraControls


class PresetPurpose(StrEnum):
    SCIENCE = "science"
    PLATE_SOLVE = "plate-solve"
    AUTOFOCUS = "autofocus"


@dataclass(frozen=True, slots=True)
class ExposurePreset:
    name: str
    purpose: PresetPurpose
    exposure_s: float
    gain: int
    filter_name: str | None
    mounting_note: str
    evidence: str
    experimental: bool = False

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("A preset needs a name")
        object.__setattr__(self, "purpose", PresetPurpose(self.purpose))
        if (
            isinstance(self.exposure_s, bool)
            or not isinstance(self.exposure_s, int | float)
            or not isfinite(self.exposure_s)
            or self.exposure_s <= 0
        ):
            raise ValueError("Preset exposure must be positive and finite seconds")
        if type(self.gain) is not int or self.gain < 0:
            raise ValueError("Preset gain must be a nonnegative whole number")
        if self.filter_name is not None and not self.filter_name.strip():
            raise ValueError("Preset filter must be a name or None")
        if type(self.experimental) is not bool:
            raise ValueError("Preset 'experimental' must be true or false")

    @property
    def label(self) -> str:
        """Combo text: name, then the values it proposes."""
        parts = [f"{self.exposure_s:g} s", f"gain {self.gain}"]
        parts.append(self.filter_name or "filter unchanged")
        suffix = " · experimental" if self.experimental else ""
        return f"{self.name} — {' · '.join(parts)}{suffix}"


def problem(preset: ExposurePreset, controls: CameraControls) -> str | None:
    """Why the connected camera cannot use ``preset`` (``None`` when it can).

    Driver-reported limits are never exceeded: an exposure or gain outside them, a
    camera without a numeric gain control, or one without reported exposure limits
    makes the preset unavailable.
    """
    limits = controls.exposure
    if limits is None:
        return "camera reports no exposure limits"
    if not limits.minimum <= preset.exposure_s <= limits.maximum:
        return (
            f"{preset.exposure_s:g} s is outside the driver's {limits.minimum:g}–"
            f"{limits.maximum:g} s exposure range"
        )
    gain = controls.gain
    if gain is None:
        return "camera reports no gain control"
    if gain.choices:
        return "camera reports named gain modes, not numeric gain"
    if gain.minimum == gain.maximum:
        return "gain is fixed by the driver"
    if not gain.minimum <= preset.gain <= gain.maximum:
        return f"gain {preset.gain} is outside the driver's {gain.minimum}–{gain.maximum} range"
    return None


_APP_SUBS = "Matches every one of 599 Seestar-app subs inspected (C27, IC1805, IC1848, M31)"
_LONGER = (
    "Experimental: run the exposure ladder first. Seestar-app 60 s subs used only ~200–400 "
    "ADU of sky above bias, so dynamic range allows longer subs; tracking or field rotation "
    "is the real limit."
)
_ALT_AZ = "alt-az; check the field-rotation limit shown in Capture"
_EQ = "EQ wedge only (alt-az field rotation trails corner stars at this length)"
_ANY = "alt-az or EQ wedge"

SEESTAR_S30_PRO_TELEPHOTO_PRESETS = (
    ExposurePreset(
        "Plate solve / centring",
        PresetPurpose.PLATE_SOLVE,
        2,
        200,
        "LP",
        _ANY,
        "Peter's 27 Oct 2 s, gain 200, LP centring frames solved 3/3 (3.68″/px) once the "
        "image height was ≈3.9°; 0.08 s frames had 0–2 stars and never solved.",
    ),
    ExposurePreset(
        "Plate solve, hazy sky or IR filter",
        PresetPurpose.PLATE_SOLVE,
        5,
        200,
        None,
        _ANY,
        "Longer pointing frame for thin cloud, bright Moon or the IR filter; keeps the "
        "currently selected filter.",
    ),
    ExposurePreset(
        "Autofocus",
        PresetPurpose.AUTOFOCUS,
        2,
        200,
        "LP",
        _ANY,
        "2 s at gain 0 was marginal for star detection; gain 200 gives more measurable stars.",
    ),
    ExposurePreset(
        "Seestar app equivalent — alt-az",
        PresetPurpose.SCIENCE,
        10,
        200,
        "LP",
        _ALT_AZ,
        "The Seestar app's default sub length in alt-az mode, at its gain and filter.",
    ),
    ExposurePreset(
        "Alt-az, longer",
        PresetPurpose.SCIENCE,
        20,
        200,
        "LP",
        _ALT_AZ,
        "Usable away from the zenith when the Capture field-rotation limit allows 20 s.",
    ),
    ExposurePreset(
        "Alt-az, longest",
        PresetPurpose.SCIENCE,
        30,
        200,
        "LP",
        _ALT_AZ,
        "Peter's 27 Oct 30 s subs (gain 100/10) solved; check the field-rotation limit first.",
    ),
    ExposurePreset(
        "Seestar app equivalent — EQ wedge",
        PresetPurpose.SCIENCE,
        60,
        200,
        "LP",
        _EQ,
        _APP_SUBS + " — the Seestar app's 1-minute maximum.",
    ),
    *(
        ExposurePreset(
            "EQ wedge, longer",
            PresetPurpose.SCIENCE,
            seconds,
            200,
            "LP",
            _EQ,
            _LONGER,
            experimental=True,
        )
        for seconds in (90, 120, 180, 240, 300)
    ),
    ExposurePreset(
        "EQ wedge, more dynamic range",
        PresetPurpose.SCIENCE,
        300,
        100,
        "LP",
        _EQ,
        "Experimental: lower gain keeps bright star cores below saturation in long subs; "
        "untested on your Seestar — run the exposure ladder at gain 100 first.",
        experimental=True,
    ),
)


_S30_PRO = re.compile(r"s30[\s_-]*p(?:ro)?(?![a-z])")


def is_seestar_s30_pro_telephoto(camera_name: str | None) -> bool:
    """True for names such as "Seestar S30P-PCD Telephoto Camera" (case-insensitive).

    A Pro marker ("S30P" or "S30 Pro") is required: the non-Pro S30 telephoto has a
    different sensor and field, so the S30 Pro evidence does not apply to it.
    """
    name = (camera_name or "").lower()
    return "seestar" in name and "tele" in name and _S30_PRO.search(name) is not None


def presets_for_camera(camera_name: str | None) -> tuple[ExposurePreset, ...]:
    """Presets with evidence for this camera; ``()`` for any other camera.

    Only the Seestar S30 Pro telephoto camera has presets. Its wide-angle camera, and
    every other camera, has none.
    """
    if is_seestar_s30_pro_telephoto(camera_name):
        return SEESTAR_S30_PRO_TELEPHOTO_PRESETS
    return ()
