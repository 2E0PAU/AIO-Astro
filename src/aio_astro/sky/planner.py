"""Rank tonight's best targets for a site, darkness level and (optionally) an optical train.

Planning accuracy
-----------------
Fixed catalog objects are transformed once, with Astropy, to apparent true-equator/
true-equinox coordinates (TETE) at the middle of the dark window. Altitudes at every sample
then follow from spherical trigonometry with Astropy's apparent sidereal time::

    sin(alt) = sin φ sin δ + cos φ cos δ cos H,   H = LAST − α_TETE

Holding the apparent place fixed for one night, and ignoring polar motion and diurnal
aberration, costs well under an arcminute. Altitudes are geometric (no refraction), like the
chart's. Solar-System bodies use the app's own body positions at every sample (bundled JPL
Horizons tables for the Moon and planets, Astropy's offline ``builtin`` ephemeris otherwise;
topocentric, geometric). This is planning accuracy. It is not suitable for pointing, and
hardware commands always recompute positions at the actual current UTC.

Sampling
--------
``NightPlan.times`` are 10-minute samples from 30 minutes before sunset to 30 minutes after
sunrise; target curves (``PlannedTarget.altitude_deg``) use them. Visibility is evaluated
on a separate grid every 5 minutes across the dark window (endpoints included). Time above
the minimum altitude uses linear interpolation inside each step, and ``best_time`` is the
sample of greatest altitude inside the dark window.

Scoring (0–100, deterministic; each component is recorded in ``reasons``)
-------------------------------------------------------------------------
* Visibility 0–35: ``35 · min(1, hours_above_minimum / min(dark_hours, 6))``.
* Altitude 0–20: ``20 · clip((max_alt − min_alt) / (70° − min_alt), 0, 1)``; the 70° top
  rises to ``min_alt + 10°`` when the minimum altitude is above 60°.
* Brightness 0–20: catalog V/B magnitude, 20 at ≤ 4 down linearly to 4 at the magnitude
  limit (and fainter); without a magnitude, surface brightness, 16 at ≤ 20 down to 2 at
  ≥ 24 mag/arcsec²; planets and the Moon 20; otherwise 8 ("magnitude unknown").
* Framing 0–25 with a train: deep-sky fill ``f = major axis / short FOV side`` scores 25 for
  0.3 ≤ f ≤ 0.85, ``25·(f/0.3)^0.6`` below, ``25·(1 − 0.8·(f − 0.85)/0.75)`` up to 1.6, and
  5 above ("needs a mosaic"); unknown size 10. Bodies use the disc diameter in binned
  pixels ``d``: 25 for 120 ≤ d ≤ 700, ``25·(d/120)^0.6`` below, ``25·(700/d)^0.6`` above
  (never more than the deep-sky fill score, so 5 when a mosaic is needed). A deep-sky
  target on a planetary train, or a planet on a deep-sky train, keeps a fifth of its framing
  score (at most 5). Without a train every target gets a neutral 12.5.
* Moon penalty: when the Moon is above the horizon at ``best_time``,
  ``25 · illumination · clip((70° − separation) / 70°, 0, 1)`` for galaxies and every
  nebula category (emission, other, planetary, supernova remnants), 0.4 times that for
  clusters, and none for Solar-System bodies. Illumination is the night's value at the
  middle of the dark window.

Targets never above the minimum altitude in darkness, or above it for less than 0.5 h, are
dropped. ``PlanRequest.limit`` keeps the best few of each category, so every group shows
its own highlights; :meth:`NightPlan.grouped` arranges them for display. Candidates are
deep-sky objects of the requested categories brighter than the magnitude limit, plus every
Messier and Caldwell object of those categories whatever its magnitude, plus Mercury–Neptune
and the Moon when requested. Categories come only from the bundled OpenNGC types. Unknown
magnitudes and sizes stay unknown; nothing is estimated.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from math import isfinite
from zoneinfo import ZoneInfo

import numpy as np
from astropy import units as u
from astropy.coordinates import TETE, EarthLocation, SkyCoord
from astropy.time import Time
from numpy.typing import NDArray

from aio_astro.domain.models import Observatory, Target
from aio_astro.domain.optics import OpticalTrain, TrainPurpose
from aio_astro.domain.sites import is_valid_timezone
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.catalog import CatalogObject
from aio_astro.sky.ephemeris import (
    SUNRISE_ALTITUDE_DEG,
    Darkness,
    Night,
    apparent_track,
    body_position,
    night_for,
    zone_offset_mismatch_hours,
)
from aio_astro.sky.scene import moving_coordinates, target_at

PLAN_STEP = timedelta(minutes=10)
PLAN_MARGIN = timedelta(minutes=30)
EVALUATION_STEP = timedelta(minutes=5)
MINIMUM_HOURS = 0.5
ZONE_MISMATCH_HOURS = 4.0
"""A display zone further than this from the site's solar time gets a planning note."""
MAX_LIMIT = 500
MAX_MINIMUM_ALTITUDE_DEG = 80.0
PLANET_NAMES = ("Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune")

VISIBILITY_POINTS = 35.0
ALTITUDE_POINTS = 20.0
BRIGHTNESS_POINTS = 20.0
FRAMING_POINTS = 25.0
MOON_PENALTY_POINTS = 25.0
NEUTRAL_FRAMING = FRAMING_POINTS / 2
MISMATCH_FRAMING_FACTOR = 0.2
CLUSTER_MOON_FACTOR = 0.4
FULL_VISIBILITY_HOURS = 6.0
ALTITUDE_TOP_DEG = 70.0
MOON_RANGE_DEG = 70.0


class TargetGroup(StrEnum):
    """Top-level result groups; values are display labels in display order."""

    SOLAR_SYSTEM = "Solar system"
    DEEP_SKY = "Deep sky"


class TargetCategory(StrEnum):
    """Planner categories; values are display labels, declaration order is display order.

    Categories come only from the bundled OpenNGC types (see :func:`category`). OpenNGC types
    M8, M16, M17 and M20 only as "Neb", so they are "Nebulae", not "Emission nebulae".
    """

    MOON = "Moon"
    PLANET = "Planets"
    GALAXY = "Galaxies"
    EMISSION_NEBULA = "Emission nebulae"
    NEBULA = "Nebulae"
    PLANETARY_NEBULA = "Planetary nebulae"
    SUPERNOVA_REMNANT = "Supernova remnants"
    OPEN_CLUSTER = "Open clusters"
    GLOBULAR_CLUSTER = "Globular clusters"


ALL_CATEGORIES = frozenset(TargetCategory)
SOLAR_SYSTEM_CATEGORIES = frozenset({TargetCategory.MOON, TargetCategory.PLANET})
DEEP_SKY_CATEGORIES = ALL_CATEGORIES - SOLAR_SYSTEM_CATEGORIES


def group(target_category: TargetCategory) -> TargetGroup:
    """Result group of a category."""
    if TargetCategory(target_category) in SOLAR_SYSTEM_CATEGORIES:
        return TargetGroup.SOLAR_SYSTEM
    return TargetGroup.DEEP_SKY


_MOON_AFFECTED = {
    TargetCategory.GALAXY: 1.0,
    TargetCategory.EMISSION_NEBULA: 1.0,
    TargetCategory.NEBULA: 1.0,
    TargetCategory.PLANETARY_NEBULA: 1.0,
    TargetCategory.SUPERNOVA_REMNANT: 1.0,
    TargetCategory.OPEN_CLUSTER: CLUSTER_MOON_FACTOR,
    TargetCategory.GLOBULAR_CLUSTER: CLUSTER_MOON_FACTOR,
}

_KIND_CATEGORIES = {
    "Galaxy": TargetCategory.GALAXY,
    "Galaxy pair": TargetCategory.GALAXY,
    "Galaxy triplet": TargetCategory.GALAXY,
    "Galaxy group": TargetCategory.GALAXY,
    "HII region": TargetCategory.EMISSION_NEBULA,
    "Emission nebula": TargetCategory.EMISSION_NEBULA,
    "Cluster + nebula": TargetCategory.EMISSION_NEBULA,
    "Nebula": TargetCategory.NEBULA,
    "Reflection nebula": TargetCategory.NEBULA,
    "Dark nebula": TargetCategory.NEBULA,
    "Supernova remnant": TargetCategory.SUPERNOVA_REMNANT,
    "Planetary nebula": TargetCategory.PLANETARY_NEBULA,
    "Open cluster": TargetCategory.OPEN_CLUSTER,
    "Asterism": TargetCategory.OPEN_CLUSTER,
    "Globular cluster": TargetCategory.GLOBULAR_CLUSTER,
    "Planet": TargetCategory.PLANET,
    "Moon": TargetCategory.MOON,
}

_MESSIER = re.compile(r"M ?\d+")
_CALDWELL = re.compile(r"(C|Caldwell) \d+")


def category(obj: CatalogObject) -> TargetCategory | None:
    """Planner category for a catalog kind; stars, doubles, novae and "Other" have none."""
    return _KIND_CATEGORIES.get(obj.kind)


def is_messier_or_caldwell(obj: CatalogObject) -> bool:
    """True when an alias names a Messier ("M31") or Caldwell ("C 14") object."""
    return any(_MESSIER.fullmatch(alias) or _CALDWELL.fullmatch(alias) for alias in obj.aliases)


@dataclass(frozen=True, slots=True)
class PlanRequest:
    """What to plan for: site, local evening date (IANA zone), darkness and filters."""

    site: Observatory
    timezone: str
    evening_date: date
    darkness: Darkness = Darkness.ASTRONOMICAL
    minimum_altitude_deg: float = 25.0
    train: OpticalTrain | None = None
    categories: frozenset[TargetCategory] = ALL_CATEGORIES
    magnitude_limit: float = 11.0
    limit: int = 10  # per category

    def __post_init__(self) -> None:
        if not isinstance(self.site, Observatory):
            raise ValueError("Planning needs an observing site")
        if not is_valid_timezone(self.timezone):
            raise ValueError(f"Choose a valid IANA time zone for planning (got {self.timezone!r})")
        if isinstance(self.evening_date, datetime) or not isinstance(self.evening_date, date):
            raise ValueError("The evening must be a calendar date")
        try:
            object.__setattr__(self, "darkness", Darkness(self.darkness))
            categories = frozenset(TargetCategory(item) for item in self.categories)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Unsupported planning option: {exc}") from exc
        object.__setattr__(self, "categories", categories)
        minimum = self.minimum_altitude_deg
        if not _is_number(minimum) or not 0 <= minimum <= MAX_MINIMUM_ALTITUDE_DEG:
            raise ValueError(
                f"Minimum altitude must be from 0° to {MAX_MINIMUM_ALTITUDE_DEG:g}° (degrees)"
            )
        object.__setattr__(self, "minimum_altitude_deg", float(minimum))
        if not _is_number(self.magnitude_limit) or not -5 <= self.magnitude_limit <= 30:
            raise ValueError("Magnitude limit must be a number from −5 to 30 (mag)")
        object.__setattr__(self, "magnitude_limit", float(self.magnitude_limit))
        if self.train is not None and not isinstance(self.train, OpticalTrain):
            raise ValueError("The planning train must be an optical train or none")
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_LIMIT:
            raise ValueError(f"Targets per category must be a whole number from 1 to {MAX_LIMIT}")

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def _is_number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int | float) and isfinite(value)


@dataclass(frozen=True, slots=True, eq=False)
class PlannedTarget:
    """One ranked target. Times are aware UTC; unknown values are ``None``."""

    name: str
    kind: str
    category: TargetCategory
    obj: CatalogObject | None  # None for Solar-System bodies
    body: str | None  # "Jupiter", "Moon", … for Solar-System targets
    target: Target  # ICRS at best_time (bodies: topocentric direction, planning only)
    magnitude: float | None
    major_arcmin: float | None  # bodies: disc diameter at best_time
    minor_arcmin: float | None
    best_time: datetime
    max_altitude_deg: float  # inside the dark window
    hours_above_minimum: float  # inside the dark window
    window_start: datetime | None  # first/last moment above the minimum in darkness
    window_end: datetime | None
    moon_separation_deg: float | None  # at best_time
    fov_fill: float | None  # major axis / short FOV side
    planet_diameter_px: float | None  # bodies with a train (binned pixels)
    score: float  # 0..100
    reasons: tuple[str, ...]
    altitude_deg: NDArray[np.float64]  # on NightPlan.times


@dataclass(frozen=True, slots=True, eq=False)
class NightPlan:
    request: PlanRequest
    night: Night
    times: tuple[datetime, ...]
    sun_altitude_deg: NDArray[np.float64]
    moon_altitude_deg: NDArray[np.float64]
    targets: tuple[PlannedTarget, ...]  # best first (at most request.limit per category)
    notes: tuple[str, ...]

    def grouped(
        self,
    ) -> tuple[
        tuple[TargetGroup, tuple[tuple[TargetCategory, tuple[PlannedTarget, ...]], ...]], ...
    ]:
        """Targets by group (display order), category (enum order) and score.

        Empty categories, and groups left without any category, are omitted.
        """
        result = []
        for target_group in TargetGroup:
            categories = []
            for target_category in TargetCategory:
                if group(target_category) is not target_group:
                    continue
                members = tuple(item for item in self.targets if item.category is target_category)
                if members:
                    categories.append((target_category, members))
            if categories:
                result.append((target_group, tuple(categories)))
        return tuple(result)


# --- Scoring components: each returns (points, human-readable reason). -----------------------


def visibility_score(
    hours_above: float, dark_hours: float, minimum_deg: float
) -> tuple[float, str]:
    """0–35 for time above the minimum altitude, relative to min(dark hours, 6 h)."""
    reference = min(dark_hours, FULL_VISIBILITY_HOURS)
    points = VISIBILITY_POINTS * min(1.0, hours_above / reference) if reference > 0 else 0.0
    return points, f"Up {hours_above:.1f} h above {minimum_deg:g}° in darkness (+{points:.1f})"


def altitude_score(max_altitude_deg: float, minimum_deg: float) -> tuple[float, str]:
    """0–20 for the peak altitude between the minimum and 70° (or minimum + 10°)."""
    top = max(ALTITUDE_TOP_DEG, minimum_deg + 10.0)
    fraction = float(np.clip((max_altitude_deg - minimum_deg) / (top - minimum_deg), 0.0, 1.0))
    points = ALTITUDE_POINTS * fraction
    return points, f"Peaks at {max_altitude_deg:.0f}° altitude (+{points:.1f})"


def brightness_score(
    magnitude: float | None,
    surface_brightness: float | None,
    magnitude_limit: float,
    *,
    body: bool = False,
) -> tuple[float, str]:
    """0–20 from magnitude, else surface brightness; bodies 20; unknown 8."""
    if body:
        points = BRIGHTNESS_POINTS
        return points, f"Bright Solar-System body (+{points:.1f})"
    if magnitude is not None:
        if magnitude <= 4.0:
            points = BRIGHTNESS_POINTS
        elif magnitude >= magnitude_limit:
            points = 4.0
        else:
            points = BRIGHTNESS_POINTS - 16.0 * (magnitude - 4.0) / (magnitude_limit - 4.0)
        return points, f"Magnitude {magnitude:.1f} (+{points:.1f})"
    if surface_brightness is not None:
        fraction = float(np.clip((surface_brightness - 20.0) / 4.0, 0.0, 1.0))
        points = 16.0 - 14.0 * fraction
        return points, f"Surface brightness {surface_brightness:.1f} mag/arcsec² (+{points:.1f})"
    points = 8.0
    return points, f"Magnitude unknown (+{points:.1f})"


def short_side_arcmin(train: OpticalTrain) -> float:
    return min(train.fov_width_deg, train.fov_height_deg) * 60.0


def _fill_points(fill: float) -> float:
    if fill < 0.3:
        return FRAMING_POINTS * (fill / 0.3) ** 0.6
    if fill <= 0.85:
        return FRAMING_POINTS
    if fill <= 1.6:
        return FRAMING_POINTS * (1.0 - (fill - 0.85) / 0.75 * 0.8)
    return 5.0


def _side(short_arcmin: float) -> str:
    size = f"{short_arcmin / 60:.2f}°" if short_arcmin >= 60 else f"{short_arcmin:.1f}′"
    return f"the {size} short side"


def _fill_reason(fill: float, short_arcmin: float) -> str:
    if fill > 1.6:
        return f"{fill:.1f}× {_side(short_arcmin)}: needs a mosaic"
    return f"Fills {fill:.0%} of {_side(short_arcmin)}"


def _disc_points(diameter_px: float, fill: float) -> float:
    if fill > 1.6:
        return _fill_points(fill)  # needs a mosaic
    if diameter_px < 120.0:
        return FRAMING_POINTS * (diameter_px / 120.0) ** 0.6
    if diameter_px <= 700.0:
        return FRAMING_POINTS
    return min(FRAMING_POINTS * (700.0 / diameter_px) ** 0.6, _fill_points(fill))


def framing_score(
    train: OpticalTrain | None,
    target_category: TargetCategory,
    major_arcmin: float | None,
    *,
    disc_arcsec: float | None = None,
) -> tuple[float, str, float | None, float | None]:
    """0–25 framing points, reason, FOV fill and disc diameter in binned pixels."""
    if train is None:
        return NEUTRAL_FRAMING, f"No equipment selected (+{NEUTRAL_FRAMING:.1f})", None, None
    short = short_side_arcmin(train)
    if disc_arcsec is not None:
        diameter_px = disc_arcsec / train.pixel_scale_arcsec
        fill = disc_arcsec / 60.0 / short
        points = _disc_points(diameter_px, fill)
        reason = f"Disc {diameter_px:.0f} px across"
        if fill > 1.6:
            reason += f", {fill:.1f}× {_side(short)}: needs a mosaic"
        mismatch = (
            target_category is TargetCategory.PLANET and train.purpose is TrainPurpose.DEEP_SKY
        )
        if mismatch:
            points *= MISMATCH_FRAMING_FACTOR
            reason += "; deep-sky train for a planet"
        return points, f"{reason} (+{points:.1f})", fill, diameter_px
    if major_arcmin is None:
        points = 10.0
        reason = "Size unknown"
        fill = None
    else:
        fill = major_arcmin / short
        points = _fill_points(fill)
        reason = _fill_reason(fill, short)
    if train.purpose is TrainPurpose.PLANETARY:
        points *= MISMATCH_FRAMING_FACTOR
        reason += "; planetary train for a deep-sky target"
    return points, f"{reason} (+{points:.1f})", fill, None


def moon_penalty(
    target_category: TargetCategory,
    illumination: float,
    separation_deg: float | None,
    moon_altitude_deg: float,
) -> tuple[float, str | None]:
    """Points to subtract for moonlight at best time, with a reason when it applies."""
    factor = _MOON_AFFECTED.get(target_category, 0.0)
    if factor == 0.0 or separation_deg is None:
        return 0.0, None
    if moon_altitude_deg <= 0.0:
        return 0.0, "Moon below the horizon at best time"
    closeness = float(np.clip((MOON_RANGE_DEG - separation_deg) / MOON_RANGE_DEG, 0.0, 1.0))
    penalty = MOON_PENALTY_POINTS * illumination * closeness * factor
    reason = f"Moon {illumination:.0%} lit, {separation_deg:.0f}° away (−{penalty:.1f})"
    return penalty, reason


# --- Geometry -------------------------------------------------------------------------------


def _location(site: Observatory) -> EarthLocation:
    return EarthLocation.from_geodetic(
        site.longitude * u.deg, site.latitude * u.deg, site.elevation_m * u.m
    )


def _times(seconds: NDArray[np.float64]) -> Time:
    return Time(seconds, format="unix", scale="utc")


def _seconds(times: Iterable[datetime]) -> NDArray[np.float64]:
    values = []
    for when in times:
        if when.tzinfo is None or when.utcoffset() is None:
            raise ValueError("Planning needs timezone-aware datetimes")
        values.append(when.timestamp())
    return np.array(values, dtype=np.float64)


def _sidereal_rad(site: Observatory, seconds: NDArray[np.float64]) -> NDArray[np.float64]:
    """Local apparent sidereal time (radians) at POSIX UTC seconds."""
    lst = _times(seconds).sidereal_time("apparent", longitude=site.longitude * u.deg)
    return np.asarray(lst.rad, dtype=np.float64).reshape(seconds.shape)


def _horizontal(
    ra_rad: NDArray, dec_rad: NDArray, lst_rad: NDArray, latitude_deg: float
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Geometric altitude and azimuth (degrees, N through E), shape (targets, samples)."""
    phi = np.radians(latitude_deg)
    hour_angle = lst_rad[None, :] - ra_rad[:, None]
    dec = dec_rad[:, None]
    sin_alt = np.sin(phi) * np.sin(dec) + np.cos(phi) * np.cos(dec) * np.cos(hour_angle)
    altitude = np.degrees(np.arcsin(np.clip(sin_alt, -1.0, 1.0)))
    azimuth = np.degrees(
        np.arctan2(
            -np.cos(dec) * np.sin(hour_angle),
            np.sin(dec) * np.cos(phi) - np.cos(dec) * np.sin(phi) * np.cos(hour_angle),
        )
    )
    return altitude, azimuth % 360.0


def _apparent_radec(coords: SkyCoord, site: Observatory, when: datetime) -> tuple[NDArray, NDArray]:
    frame = TETE(obstime=Time(when), location=_location(site))
    apparent = coords.transform_to(frame)
    return np.asarray(apparent.ra.rad).ravel(), np.asarray(apparent.dec.rad).ravel()


def altitude_curve(target: Target, site: Observatory, times: Sequence[datetime]) -> NDArray:
    """Geometric altitudes (degrees) of a fixed ICRS target at aware datetimes.

    Uses the planner's method (apparent place at the middle sample, then sidereal time),
    accurate to well under an arcminute across one night.
    """
    seconds = _seconds(times)
    if seconds.size == 0:
        return np.empty(0, dtype=np.float64)
    middle = datetime.fromtimestamp(float((seconds.min() + seconds.max()) / 2), UTC)
    coords = SkyCoord(ra=target.ra_hours * 15.0 * u.deg, dec=target.dec_degrees * u.deg)
    with offline_astrometry():
        ra, dec = _apparent_radec(coords, site, middle)
        lst = _sidereal_rad(site, seconds)
    return _horizontal(ra, dec, lst, site.latitude)[0][0]


def _body_horizontal(
    names: Sequence[str], site: Observatory, seconds: NDArray[np.float64]
) -> dict[str, tuple[NDArray[np.float64], NDArray[np.float64]]]:
    """Topocentric geometric altitude and azimuth (degrees) of bodies at POSIX seconds."""
    when = _times(seconds)
    result = {}
    with offline_astrometry():
        for name in names:
            horizontal = apparent_track(name, site, when)
            result[name] = (
                np.asarray(horizontal.alt.deg, dtype=np.float64),
                np.asarray(horizontal.az.deg, dtype=np.float64) % 360.0,
            )
    return result


def _separation_deg(alt1: NDArray, az1: NDArray, alt2: NDArray, az2: NDArray) -> NDArray:
    a1, a2 = np.radians(alt1), np.radians(alt2)
    delta = np.radians(az1 - az2)
    cosine = np.sin(a1) * np.sin(a2) + np.cos(a1) * np.cos(a2) * np.cos(delta)
    return np.degrees(np.arccos(np.clip(cosine, -1.0, 1.0)))


@dataclass(frozen=True, slots=True, eq=False)
class _Visibility:
    """Per-target visibility on the evaluation grid, vectorised over targets."""

    hours: NDArray[np.float64]
    best_index: NDArray[np.intp]
    max_altitude: NDArray[np.float64]
    start: NDArray[np.float64]  # POSIX seconds, NaN when never above
    end: NDArray[np.float64]


def _crossing(seconds, alt, lo, hi, minimum) -> NDArray[np.float64]:
    rows = np.arange(alt.shape[0])
    a_lo, a_hi = alt[rows, lo], alt[rows, hi]
    with np.errstate(invalid="ignore", divide="ignore"):
        weight = np.where(a_hi != a_lo, (minimum - a_lo) / (a_hi - a_lo), 0.0)
    return seconds[lo] + np.clip(weight, 0.0, 1.0) * (seconds[hi] - seconds[lo])


def _visibility(
    seconds: NDArray[np.float64], alt: NDArray[np.float64], minimum: float
) -> _Visibility:
    """Hours above ``minimum`` (linear inside each step), peak and first/last moments."""
    delta = alt - minimum
    d0, d1 = delta[:, :-1], delta[:, 1:]
    with np.errstate(invalid="ignore", divide="ignore"):
        partial = np.where(d0 >= 0, d0, d1) / (np.abs(d0) + np.abs(d1))
    fraction = np.where((d0 >= 0) & (d1 >= 0), 1.0, np.where((d0 < 0) & (d1 < 0), 0.0, partial))
    hours = (fraction * np.diff(seconds)[None, :]).sum(axis=1) / 3600.0
    above = delta >= 0
    any_above = above.any(axis=1)
    count = seconds.size
    first = np.argmax(above, axis=1)
    last = count - 1 - np.argmax(above[:, ::-1], axis=1)
    start = np.where(
        first > 0,
        _crossing(seconds, alt, np.maximum(first - 1, 0), first, minimum),
        seconds[first],
    )
    end = np.where(
        last < count - 1,
        _crossing(seconds, alt, last, np.minimum(last + 1, count - 1), minimum),
        seconds[last],
    )
    best = np.argmax(alt, axis=1)
    return _Visibility(
        hours=hours,
        best_index=best,
        max_altitude=alt[np.arange(alt.shape[0]), best],
        start=np.where(any_above, start, np.nan),
        end=np.where(any_above, end, np.nan),
    )


# --- Planning --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Candidate:
    name: str
    kind: str
    category: TargetCategory
    obj: CatalogObject | None = None
    body: str | None = None


def _candidates(request: PlanRequest, objects: Sequence[CatalogObject]) -> list[_Candidate]:
    """Deduplicated fixed objects (in input order) followed by the requested bodies."""
    chosen: list[_Candidate] = []
    seen: set[str] = set()
    for obj in objects:
        kind_category = category(obj)
        if kind_category not in request.categories or kind_category not in DEEP_SKY_CATEGORIES:
            continue
        bright = obj.magnitude is not None and obj.magnitude <= request.magnitude_limit
        if not bright and not is_messier_or_caldwell(obj):
            continue
        key = obj.identifier or obj.target.name
        if key in seen:
            continue
        seen.add(key)
        chosen.append(_Candidate(obj.target.name, obj.kind, kind_category, obj=obj))
    if TargetCategory.PLANET in request.categories:
        chosen.extend(
            _Candidate(name, "Planet", TargetCategory.PLANET, body=name) for name in PLANET_NAMES
        )
    if TargetCategory.MOON in request.categories:
        chosen.append(_Candidate("Moon", "Moon", TargetCategory.MOON, body="Moon"))
    return chosen


def _grid(start: datetime, end: datetime, step: timedelta) -> tuple[datetime, ...]:
    count = int((end - start) // step)
    times = [start + index * step for index in range(count + 1)]
    if times[-1] < end:
        times.append(end)
    return tuple(times)


def _plan_span(night: Night) -> tuple[datetime, datetime]:
    start = night.sunset - PLAN_MARGIN if night.sunset else night.samples[0]
    end = night.sunrise + PLAN_MARGIN if night.sunrise else night.samples[-1]
    return start, end


def _notes(request: PlanRequest, night: Night) -> list[str]:
    notes = []
    level = night.dark_level
    if level is None:
        notes.append("The Sun stays above −6° all night; there is no darkness to plan for")
    elif level is not request.darkness:
        notes.append(f"No {request.darkness} darkness tonight; using {level}")
    sun = night.sun_altitude_deg
    clipped = len(sun) and (sun[0] < SUNRISE_ALTITUDE_DEG or sun[-1] < SUNRISE_ALTITUDE_DEG)
    if level is not None and (night.sunset is None or night.sunrise is None) and clipped:
        notes.append("The Sun does not rise or set between this night's local solar noons")
    zone = ZoneInfo(request.timezone)
    mismatch = zone_offset_mismatch_hours(request.site, zone, night.samples[0])
    if abs(mismatch) > ZONE_MISMATCH_HOURS:
        notes.append(
            f"Times are shown in {request.timezone}, {abs(mismatch):.0f} h from the site's "
            "solar time; choose the site's own zone in Site for local times"
        )
    if not request.categories:
        notes.append("No target categories selected")
    train = request.train
    if train is not None and train.nominal:
        notes.append(
            f"Framing for {train.name} uses the nominal {train.modifier.factor:g}× factor of "
            f"{train.modifier.name}; confirm the scale with a plate solve"
        )
    return notes


def _fixed_sky(
    fixed: Sequence[CatalogObject],
    site: Observatory,
    middle: datetime,
    plan_seconds: NDArray,
    eval_seconds: NDArray,
) -> tuple[NDArray, NDArray, NDArray]:
    seconds = np.concatenate([plan_seconds, eval_seconds])
    with offline_astrometry():
        ra, dec = _apparent_radec(moving_coordinates(tuple(fixed), middle), site, middle)
        lst = _sidereal_rad(site, seconds)
    alt, az = _horizontal(ra, dec, lst, site.latitude)
    split = plan_seconds.size
    return alt[:, :split], alt[:, split:], az[:, split:]


def plan_night(request: PlanRequest, objects: Sequence[CatalogObject]) -> NightPlan:
    """Rank the best targets of one night; see the module docstring for the method."""
    tz = request.tz
    night = night_for(request.site, request.evening_date, tz, request.darkness)
    notes = _notes(request, night)
    start, end = _plan_span(night)
    times = _grid(start, end, PLAN_STEP)
    plan_seconds = _seconds(times)
    candidates = _candidates(request, objects) if night.dark_level is not None else []
    if night.dark_start is None or night.dark_end is None or night.dark_hours <= 0:
        candidates = []
    eval_times = _grid(night.dark_start, night.dark_end, EVALUATION_STEP) if candidates else ()
    eval_seconds = _seconds(eval_times)

    bodies = [item.body for item in candidates if item.body is not None]
    body_names = list(dict.fromkeys(["Sun", "Moon", *bodies]))
    states = _body_horizontal(
        body_names, request.site, np.concatenate([plan_seconds, eval_seconds])
    )
    split = plan_seconds.size
    sun_plan = states["Sun"][0][:split]
    moon_plan = states["Moon"][0][:split]
    if not candidates:
        return NightPlan(request, night, times, sun_plan, moon_plan, (), tuple(notes))

    rows = candidates  # fixed objects first, then bodies (see _candidates)
    fixed = [item.obj for item in rows if item.obj is not None]
    middle = night.dark_start + (night.dark_end - night.dark_start) / 2
    plan_alt = np.empty((len(rows), split))
    eval_alt = np.empty((len(rows), eval_seconds.size))
    eval_az = np.empty_like(eval_alt)
    if fixed:
        count = len(fixed)
        plan_alt[:count], eval_alt[:count], eval_az[:count] = _fixed_sky(
            fixed, request.site, middle, plan_seconds, eval_seconds
        )
    for index, item in enumerate(rows[len(fixed) :], start=len(fixed)):
        alt, az = states[item.body]
        plan_alt[index], eval_alt[index], eval_az[index] = alt[:split], alt[split:], az[split:]

    minimum = request.minimum_altitude_deg
    visibility = _visibility(eval_seconds, eval_alt, minimum)
    moon_alt, moon_az = states["Moon"][0][split:], states["Moon"][1][split:]
    best = visibility.best_index
    rows_index = np.arange(len(rows))
    separation = _separation_deg(
        eval_alt[rows_index, best], eval_az[rows_index, best], moon_alt[best], moon_az[best]
    )
    keep = np.flatnonzero(visibility.hours >= MINIMUM_HOURS)
    planned = [
        _planned(
            request,
            night,
            rows[i],
            visibility,
            int(i),
            eval_times,
            None if rows[i].body == "Moon" else float(separation[i]),
            float(moon_alt[best[i]]),
            plan_alt[i],
        )
        for i in keep
    ]
    planned.sort(key=lambda item: (-item.score, item.name))
    kept: dict[TargetCategory, int] = {}
    chosen: list[PlannedTarget] = []
    for item in planned:
        if kept.get(item.category, 0) < request.limit:
            kept[item.category] = kept.get(item.category, 0) + 1
            chosen.append(item)
    return NightPlan(request, night, times, sun_plan, moon_plan, tuple(chosen), tuple(notes))


def _moment(seconds: float) -> datetime | None:
    return None if not isfinite(seconds) else datetime.fromtimestamp(seconds, UTC)


def _planned(
    request: PlanRequest,
    night: Night,
    item: _Candidate,
    visibility: _Visibility,
    index: int,
    eval_times: Sequence[datetime],
    separation_deg: float | None,
    moon_altitude_deg: float,
    plan_alt: NDArray,
) -> PlannedTarget:
    minimum = request.minimum_altitude_deg
    hours = float(visibility.hours[index])
    max_alt = float(visibility.max_altitude[index])
    best_time = eval_times[int(visibility.best_index[index])]
    obj = item.obj
    if item.body is not None:
        position = body_position(item.body, request.site, best_time)
        target = position.target()
        disc_arcsec: float | None = position.angular_diameter_arcsec
        major = minor = disc_arcsec / 60.0
        magnitude = surface = None
    else:
        assert obj is not None
        target = obj.target if not (obj.pm_ra or obj.pm_dec) else target_at(obj, best_time)
        disc_arcsec = None
        major, minor = obj.major_arcmin, obj.minor_arcmin
        magnitude, surface = obj.magnitude, obj.surface_brightness

    visible_points, visible_reason = visibility_score(hours, night.dark_hours, minimum)
    altitude_points, altitude_reason = altitude_score(max_alt, minimum)
    bright_points, bright_reason = brightness_score(
        magnitude, surface, request.magnitude_limit, body=item.body is not None
    )
    framing_points, framing_reason, fill, diameter_px = framing_score(
        request.train, item.category, major, disc_arcsec=disc_arcsec
    )
    penalty, moon_reason = moon_penalty(
        item.category, night.moon_illumination, separation_deg, moon_altitude_deg
    )
    total = visible_points + altitude_points + bright_points + framing_points - penalty
    reasons = [visible_reason, altitude_reason, bright_reason, framing_reason]
    if moon_reason:
        reasons.append(moon_reason)
    return PlannedTarget(
        name=item.name,
        kind=item.kind,
        category=item.category,
        obj=obj,
        body=item.body,
        target=target,
        magnitude=magnitude,
        major_arcmin=major,
        minor_arcmin=minor,
        best_time=best_time,
        max_altitude_deg=max_alt,
        hours_above_minimum=hours,
        window_start=_moment(float(visibility.start[index])),
        window_end=_moment(float(visibility.end[index])),
        moon_separation_deg=separation_deg,
        fov_fill=fill,
        planet_diameter_px=diameter_px,
        score=float(np.clip(total, 0.0, 100.0)),
        reasons=tuple(reasons),
        altitude_deg=np.asarray(plan_alt, dtype=np.float64),
    )
