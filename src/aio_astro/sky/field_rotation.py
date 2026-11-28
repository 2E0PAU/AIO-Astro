"""Alt-az field rotation and the longest exposure that keeps corner stars sharp.

An alt-az mount keeps the sensor square to the horizon, so the sky turns about the frame
centre during an exposure. With latitude φ, azimuth A (degrees from north through east)
and altitude h, the rotation rate is

    ω_field = ω⊕ · cos φ · cos A / cos h            (radians per SI second)

with ω⊕ = 7.2921159e-5 rad/s, Earth's rotation rate relative to the stars. This equals
−dq/dt, where q is the parallactic angle (the position angle of the zenith, east of
north, positive west of the meridian, as in ``sky.projection.parallactic_angle_deg``).
Only the magnitude matters for trailing; the sign says which way the frame turns.

A star at distance r from the frame centre moves |ω_field|·t·r during an exposure t, so
corner stars (r = half the frame diagonal) smear by at most ``smear_px`` pixels when

    t ≤ smear_px · pixel_scale / (|ω_field| · r_corner).

The rate grows quickly near the zenith (cos h → 0) and is zero due east and west. The
altitude and azimuth are geometric (no refraction), from ``sky.coordinates.horizontal``.
"""

from dataclasses import dataclass
from datetime import datetime
from math import cos, radians

from aio_astro.domain.models import Observatory, Target
from aio_astro.domain.optics import OpticalTrain
from aio_astro.sky.coordinates import horizontal

SIDEREAL_RATE_RAD_PER_S = 7.2921159e-5
NEAR_ZENITH_DEG = 70.0
"""Above this altitude the rotation rate climbs steeply; the limit can change quickly."""
_NEGLIGIBLE_RATE = 1e-12  # rad/s: no meaningful limit (target due east or west)
_MIN_COS_ALTITUDE = 1e-9  # at the zenith itself the rate is unbounded


def field_rotation_rate_rad_per_s(
    latitude_deg: float, azimuth_deg: float, altitude_deg: float
) -> float:
    """ω⊕·cos φ·cos A/cos h in rad/s (= −dq/dt); A from north through east."""
    cos_h = max(cos(radians(altitude_deg)), _MIN_COS_ALTITUDE)
    return SIDEREAL_RATE_RAD_PER_S * cos(radians(latitude_deg)) * cos(radians(azimuth_deg)) / cos_h


def corner_radius_arcsec(train: OpticalTrain) -> float:
    """Half the frame diagonal, in arcseconds."""
    return train.fov_diagonal_deg * 3600.0 / 2.0


@dataclass(frozen=True, slots=True)
class FieldRotationLimit:
    """Field rotation for one target, site and instant through one optical train.

    ``max_exposure_s`` is ``None`` when the rotation rate is negligible (no limit from
    field rotation); ``below_horizon`` and ``near_zenith`` flag where the advice is
    unusable or changing quickly.
    """

    altitude_deg: float
    azimuth_deg: float
    rate_rad_per_s: float
    corner_radius_arcsec: float
    pixel_scale_arcsec: float
    smear_px: float
    max_exposure_s: float | None

    @property
    def below_horizon(self) -> bool:
        return self.altitude_deg < 0.0

    @property
    def near_zenith(self) -> bool:
        return self.altitude_deg > NEAR_ZENITH_DEG

    def corner_smear_px(self, exposure_s: float) -> float:
        """Corner-star trail length in pixels for an exposure of ``exposure_s``."""
        return (
            abs(self.rate_rad_per_s)
            * exposure_s
            * self.corner_radius_arcsec
            / (self.pixel_scale_arcsec)
        )


def limit_from_horizontal(
    latitude_deg: float,
    altitude_deg: float,
    azimuth_deg: float,
    train: OpticalTrain,
    smear_px: float = 1.0,
) -> FieldRotationLimit:
    """The limit for an already known altitude and azimuth (degrees)."""
    if not smear_px > 0:
        raise ValueError("Allowed smear must be a positive number of pixels")
    rate = field_rotation_rate_rad_per_s(latitude_deg, azimuth_deg, altitude_deg)
    radius = corner_radius_arcsec(train)
    scale = train.pixel_scale_arcsec
    maximum = None if abs(rate) < _NEGLIGIBLE_RATE else smear_px * scale / (abs(rate) * radius)
    return FieldRotationLimit(
        altitude_deg, azimuth_deg % 360.0, rate, radius, scale, smear_px, maximum
    )


def field_rotation_limit(
    site: Observatory,
    target: Target,
    when: datetime,
    train: OpticalTrain,
    smear_px: float = 1.0,
) -> FieldRotationLimit:
    """Field rotation of ``target`` (ICRS) seen from ``site`` at aware ``when``."""
    position = horizontal([target], site, when)[0]
    return limit_from_horizontal(
        site.latitude, position.altitude, position.azimuth, train, smear_px
    )


def max_altaz_exposure_s(
    site: Observatory,
    target: Target,
    when: datetime,
    train: OpticalTrain,
    smear_px: float = 1.0,
) -> float | None:
    """Longest alt-az exposure keeping corner smear ≤ ``smear_px``; ``None`` = no limit."""
    return field_rotation_limit(site, target, when, train, smear_px).max_exposure_s
