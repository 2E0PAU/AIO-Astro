"""Optical trains: telescope, focal modifier and sensor geometry for framing and planning.

Lengths are millimetres, pixel pitch micrometres, angles degrees (or arcseconds where
named). Field of view is the exact angle subtended by the unbinned physical sensor,
``2·atan(size / 2f)``; pixel scale uses the small-angle form and includes binning.
"""

from dataclasses import dataclass
from enum import StrEnum
from math import atan, degrees, hypot, isfinite

ARCSEC_PER_RADIAN = 206264.806
MAX_NAME_LENGTH = 120
MAX_NOTES_LENGTH = 2000
MIN_FACTOR = 0.1  # exclusive
MAX_FACTOR = 10.0  # inclusive
MAX_BINNING = 8


class TrainPurpose(StrEnum):
    DEEP_SKY = "deep-sky"
    PLANETARY = "planetary"
    GENERAL = "general"


class Mounting(StrEnum):
    """How the sensor is held relative to the sky, which defines the frame angle.

    EQUATORIAL: the frame angle is a fixed sky position angle, east of north.
    ALT_AZ: the sensor stays fixed relative to the horizon, so the frame's sky position
    angle follows the parallactic angle; the frame angle is measured from "up" (towards
    the zenith).
    """

    EQUATORIAL = "equatorial"
    ALT_AZ = "alt-az"


def _name(owner: object, value: object, what: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Give the {what} a name")
    value = value.strip()
    if len(value) > MAX_NAME_LENGTH:
        raise ValueError(f"The {what} name must be at most {MAX_NAME_LENGTH} characters")
    object.__setattr__(owner, "name", value)


def _positive(owner: object, field: str, what: str) -> None:
    value = getattr(owner, field)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{what} must be a number")
    if not isfinite(value) or value <= 0:
        raise ValueError(f"{what} must be positive and finite")
    object.__setattr__(owner, field, float(value))


@dataclass(frozen=True, slots=True)
class TelescopeSpec:
    """Objective with its native (unmodified) focal length."""

    name: str
    aperture_mm: float
    focal_length_mm: float

    def __post_init__(self) -> None:
        _name(self, self.name, "telescope")
        _positive(self, "aperture_mm", "Telescope aperture (mm)")
        _positive(self, "focal_length_mm", "Telescope focal length (mm)")

    @property
    def focal_ratio(self) -> float:
        return self.focal_length_mm / self.aperture_mm


@dataclass(frozen=True, slots=True)
class SensorSpec:
    """Unbinned sensor geometry; ``colour`` marks a one-shot-colour (CFA) sensor."""

    name: str
    width_px: int
    height_px: int
    pixel_um: float
    colour: bool = True

    def __post_init__(self) -> None:
        _name(self, self.name, "sensor")
        for field, what in (("width_px", "Sensor width"), ("height_px", "Sensor height")):
            value = getattr(self, field)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{what} must be a positive whole number of pixels")
        _positive(self, "pixel_um", "Pixel size (µm)")
        if type(self.colour) is not bool:
            raise ValueError("Sensor colour must be true or false")

    @property
    def width_mm(self) -> float:
        return self.width_px * self.pixel_um * 1e-3

    @property
    def height_mm(self) -> float:
        return self.height_px * self.pixel_um * 1e-3


@dataclass(frozen=True, slots=True)
class FocalModifier:
    """Reducer (< 1), Barlow/Powermate (> 1) or none (1.0).

    ``nominal`` marks a factor that depends on spacing and should be confirmed, for
    example with a plate solve, before it is trusted for framing.
    """

    name: str
    factor: float
    nominal: bool = False

    def __post_init__(self) -> None:
        _name(self, self.name, "focal modifier")
        _positive(self, "factor", "Focal modifier factor")
        if not MIN_FACTOR < self.factor <= MAX_FACTOR:
            raise ValueError(
                f"Focal modifier factor must be above {MIN_FACTOR:g} and at most {MAX_FACTOR:g}"
            )
        if type(self.nominal) is not bool:
            raise ValueError("Focal modifier 'nominal' must be true or false")


NO_MODIFIER = FocalModifier("None", 1.0)


@dataclass(frozen=True, slots=True)
class OpticalTrain:
    """A named imaging configuration used for FOV frames and target planning."""

    name: str
    telescope: TelescopeSpec
    sensor: SensorSpec
    modifier: FocalModifier = NO_MODIFIER
    binning: int = 1
    purpose: TrainPurpose = TrainPurpose.GENERAL
    notes: str = ""
    mounting: Mounting = Mounting.EQUATORIAL

    def __post_init__(self) -> None:
        _name(self, self.name, "optical train")
        if not isinstance(self.telescope, TelescopeSpec):
            raise ValueError("An optical train needs a telescope")
        if not isinstance(self.sensor, SensorSpec):
            raise ValueError("An optical train needs a sensor")
        if not isinstance(self.modifier, FocalModifier):
            raise ValueError("An optical train modifier must be a focal modifier")
        if type(self.binning) is not int or not 1 <= self.binning <= MAX_BINNING:
            raise ValueError(f"Binning must be a whole number from 1 to {MAX_BINNING}")
        try:
            object.__setattr__(self, "purpose", TrainPurpose(self.purpose))
            object.__setattr__(self, "mounting", Mounting(self.mounting))
        except ValueError as exc:
            raise ValueError(f"Unsupported optical train setting: {exc}") from exc
        if not isinstance(self.notes, str) or len(self.notes) > MAX_NOTES_LENGTH:
            raise ValueError(f"Notes must be text of at most {MAX_NOTES_LENGTH} characters")

    @property
    def effective_focal_length_mm(self) -> float:
        return self.telescope.focal_length_mm * self.modifier.factor

    @property
    def focal_ratio(self) -> float:
        return self.effective_focal_length_mm / self.telescope.aperture_mm

    @property
    def pixel_scale_arcsec(self) -> float:
        """Binned pixel scale in arcseconds per pixel."""
        pixel_mm = self.sensor.pixel_um * self.binning * 1e-3
        return ARCSEC_PER_RADIAN * pixel_mm / self.effective_focal_length_mm

    @property
    def sensor_width_mm(self) -> float:
        return self.sensor.width_mm

    @property
    def sensor_height_mm(self) -> float:
        return self.sensor.height_mm

    def _angle_deg(self, size_mm: float) -> float:
        return degrees(2 * atan(size_mm / (2 * self.effective_focal_length_mm)))

    @property
    def fov_width_deg(self) -> float:
        return self._angle_deg(self.sensor_width_mm)

    @property
    def fov_height_deg(self) -> float:
        return self._angle_deg(self.sensor_height_mm)

    @property
    def fov_diagonal_deg(self) -> float:
        return self._angle_deg(hypot(self.sensor_width_mm, self.sensor_height_mm))

    @property
    def width_px_binned(self) -> int:
        return self.sensor.width_px // self.binning

    @property
    def height_px_binned(self) -> int:
        return self.sensor.height_px // self.binning

    @property
    def nominal(self) -> bool:
        """True when the focal modifier factor is nominal (spacing dependent)."""
        return self.modifier.nominal


SEESTAR_S30_PRO = TelescopeSpec("ZWO Seestar S30 Pro (integrated optics)", 30, 160)
LX200_10 = TelescopeSpec('Meade LX200 10" f/6.3', 254, 1600)
GT71 = TelescopeSpec("William Optics GT71", 71, 420)
TELESCOPE_PRESETS = (SEESTAR_S30_PRO, LX200_10, GT71)

ASI2600MC_PRO = SensorSpec("ZWO ASI2600MC Pro (IMX571)", 6248, 4176, 3.76)
ASI662MC = SensorSpec("ZWO ASI662MC (IMX662)", 1920, 1080, 2.9)
# The Seestar mounts its IMX585 in portrait: saved frames are NAXIS1=2160 × NAXIS2=3840, so
# frame angle 0 (the +height "up" notch) matches the long side of a real sub.
SEESTAR_IMX585 = SensorSpec("Seestar S30 Pro telephoto (IMX585)", 2160, 3840, 2.9)
SENSOR_PRESETS = (ASI2600MC_PRO, ASI662MC, SEESTAR_IMX585)

WO_FLAT_2A = FocalModifier("William Optics 0.8× flattener/reducer (Flat 2A)", 0.8)
POWERMATE_2_5 = FocalModifier("Tele Vue Powermate 2.5×", 2.5, nominal=True)
MODIFIER_PRESETS = (NO_MODIFIER, WO_FLAT_2A, POWERMATE_2_5)

# The Flat 2A is designed for the GT71; on the SCT (home-made adapter) its factor is nominal.
_REDUCER_ON_SCT = FocalModifier(WO_FLAT_2A.name, WO_FLAT_2A.factor, nominal=True)
_LX200_MOUNT_NOTE = "On the EQ6 Pro (NEQ6 via INDIGO); equatorial, frame angle is a sky PA."
_REDUCER_ON_SCT_NOTE = (
    "Home-made adapter; actual reduction depends on spacing — confirm with a plate solve. "
    + _LX200_MOUNT_NOTE
)

DEFAULT_FRAME_TRAIN = "GT71 + 0.8× reducer + ASI2600MC Pro"
"""Train ticked on a first run so a frame is visible at once."""

DEFAULT_TRAINS = (
    OpticalTrain(
        "Seestar S30 Pro",
        SEESTAR_S30_PRO,
        SEESTAR_IMX585,
        purpose=TrainPurpose.DEEP_SKY,
        notes=(
            "Integrated smart telescope in alt-az mode: the field rotates on the sky — "
            "use EQ mode on a wedge to fix it."
        ),
        mounting=Mounting.ALT_AZ,
    ),
    OpticalTrain(
        "Seestar S30 Pro · EQ mode (wedge)",
        SEESTAR_S30_PRO,
        SEESTAR_IMX585,
        purpose=TrainPurpose.DEEP_SKY,
        notes="Seestar EQ mode on a wedge tripod — field orientation fixed on the sky.",
        mounting=Mounting.EQUATORIAL,
    ),
    OpticalTrain(
        "GT71 + 0.8× reducer + ASI2600MC Pro",
        GT71,
        ASI2600MC_PRO,
        WO_FLAT_2A,
        purpose=TrainPurpose.DEEP_SKY,
        notes="Flat 2A 0.8× flattener/reducer on an equatorial mount.",
    ),
    OpticalTrain(
        'LX200 10" + ASI2600MC Pro',
        LX200_10,
        ASI2600MC_PRO,
        purpose=TrainPurpose.DEEP_SKY,
        notes=_LX200_MOUNT_NOTE,
    ),
    OpticalTrain(
        'LX200 10" + 0.8× reducer + ASI2600MC Pro',
        LX200_10,
        ASI2600MC_PRO,
        _REDUCER_ON_SCT,
        purpose=TrainPurpose.DEEP_SKY,
        notes=_REDUCER_ON_SCT_NOTE,
    ),
    OpticalTrain(
        'LX200 10" + ASI662MC',
        LX200_10,
        ASI662MC,
        purpose=TrainPurpose.PLANETARY,
        notes=_LX200_MOUNT_NOTE,
    ),
    OpticalTrain(
        'LX200 10" + Powermate 2.5× + ASI662MC',
        LX200_10,
        ASI662MC,
        POWERMATE_2_5,
        purpose=TrainPurpose.PLANETARY,
        notes=(
            "Powermate factor is nominal and depends on spacing — confirm with a plate solve. "
            + _LX200_MOUNT_NOTE
        ),
    ),
    OpticalTrain(
        'LX200 10" + 0.8× reducer + ASI662MC',
        LX200_10,
        ASI662MC,
        _REDUCER_ON_SCT,
        purpose=TrainPurpose.GENERAL,
        notes=_REDUCER_ON_SCT_NOTE,
    ),
)
