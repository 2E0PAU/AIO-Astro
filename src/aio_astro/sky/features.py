"""Rings, surface markings and named lunar features, with their visibility at an instant.

Ring radii are from the NASA NSSDCA planetary ring fact sheets. The Great Red Spot moves in
Jupiter's System II longitude, so its position comes from a measured longitude, its date and a
drift rate (:class:`GreatRedSpot`); the built-in default is the BAA Jupiter Section's
2025 December report, and anything later than a few months is an extrapolation the app labels
as such. Jupiter's belts are drawn schematically at typical latitudes, not from observations.
Mars shows only its perennial (residual) polar caps; the much larger seasonal caps vary from
year to year and are described by season, not drawn. Lunar names are the IAU/USGS Gazetteer
selection in ``data/lunar_features.json.gz`` (see ``scripts/build_lunar_features.py``).
"""

import gzip
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import cache
from importlib.resources import files

import numpy as np
from astropy import units as u
from astropy.coordinates import get_body_barycentric_posvel
from astropy.time import Time

from aio_astro.domain.models import Observatory
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.disc import DiscGeometry, solar_longitude_deg
from aio_astro.sky.spacecraft import J2000_JD

LUNAR_FEATURES_FILE = "lunar_features.json.gz"


@dataclass(frozen=True, slots=True)
class Ring:
    name: str
    inner_km: float
    outer_km: float
    brightness: float  # 0 (invisible gap) … 1 (Saturn's B ring); drawing weight only
    visual: bool  # visible in amateur telescopes


# NSSDCA ring fact sheets (satringfact, jupringfact, uranringfact, nepringfact).
RINGS = {
    "Saturn": (
        Ring("C ring", 74658.0, 91975.0, 0.25, True),
        Ring("B ring", 91975.0, 117507.0, 1.0, True),
        Ring("Cassini Division", 117507.0, 122340.0, 0.08, True),
        Ring("A ring", 122340.0, 136780.0, 0.7, True),
    ),
    "Jupiter": (Ring("Main ring", 123000.0, 128940.0, 0.06, False),),
    "Uranus": (Ring("Epsilon ring", 51129.0, 51169.0, 0.08, False),),  # 51,149 km, ~40 km wide
    "Neptune": (Ring("Adams ring", 62918.0, 62948.0, 0.05, False),),  # 62,933 km
}


@dataclass(frozen=True, slots=True)
class RingTilt:
    earth_deg: float  # B: Earth's latitude above the ring plane (+ north face seen)
    sun_deg: float  # B′: the Sun's (+ north face lit)

    @property
    def lit_face_visible(self) -> bool:
        return self.earth_deg * self.sun_deg > 0

    def text(self) -> str:
        if abs(self.earth_deg) < 0.05:
            return f"Rings edge-on (B {self.earth_deg:+.2f}°)"
        face = "north" if self.earth_deg > 0 else "south"
        lit = "lit" if self.lit_face_visible else "unlit (dark) side"
        return (
            f"Rings open {abs(self.earth_deg):.1f}° ({face} face, {lit}; Sun {self.sun_deg:+.1f}°)"
        )


def ring_tilt(geometry: DiscGeometry) -> RingTilt:
    return RingTilt(geometry.sub_observer_latitude_deg, geometry.sub_solar_latitude_deg)


# --- Jupiter ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GreatRedSpot:
    """A measured System II longitude, its date and drift (degrees per 30 days, + increasing)."""

    longitude_deg: float
    measured: date
    drift_deg_per_30d: float
    source: str

    def __post_init__(self) -> None:
        if not 0.0 <= self.longitude_deg < 360.0:
            raise ValueError("GRS longitude must be in [0, 360) degrees")
        if not -10.0 <= self.drift_deg_per_30d <= 10.0:
            raise ValueError("GRS drift must be within ±10° per 30 days")

    def longitude_at(self, when: datetime) -> float:
        days = (when - datetime.combine(self.measured, datetime.min.time(), UTC)).total_seconds()
        return (self.longitude_deg + self.drift_deg_per_30d * days / 86400.0 / 30.0) % 360.0

    def age_days(self, when: datetime) -> float:
        start = datetime.combine(self.measured, datetime.min.time(), UTC)
        return (when - start).total_seconds() / 86400.0

    def provenance(self, when: datetime) -> str:
        age = self.age_days(when)
        text = (
            f"System II {self.longitude_deg:.0f}° on {self.measured:%Y-%m-%d}, drift "
            f"{self.drift_deg_per_30d:+.2f}°/30 d ({self.source})"
        )
        if age > 90:
            text += f"; extrapolated {age:.0f} days — enter a current measurement"
        return text


DEFAULT_GRS = GreatRedSpot(
    79.0,
    date(2025, 12, 1),
    0.8,
    "BAA Jupiter Section, J. Rogers, 2025/26 Report no. 4, 2025 Dec 31, with JUPOS and "
    "ALPO-Japan data",
)

# Approximate GRS shape for drawing: centre about 22°S planetographic, 11.6° long (BAA,
# 2025 Dec) and roughly three-quarters as wide.
GRS_LATITUDE_DEG = -22.0
GRS_LENGTH_DEG = 11.6
GRS_WIDTH_DEG = 8.5

# Schematic belts (planetographic latitude ranges, typical positions only).
JUPITER_BELTS = (("North Equatorial Belt", 7.0, 17.0), ("South Equatorial Belt", -21.0, -7.0))


def grs_outline(
    geometry: DiscGeometry, spot: GreatRedSpot, when: datetime, count: int = 48
) -> tuple[np.ndarray, np.ndarray]:
    """Latitude/longitude (System III, west) vertices of the GRS oval at ``when``."""
    centre = geometry.system_ii_to_iii(spot.longitude_at(when))
    t = np.linspace(0.0, 2 * np.pi, count, endpoint=False)
    latitude = GRS_LATITUDE_DEG + GRS_WIDTH_DEG / 2 * np.sin(t)
    longitude = centre + GRS_LENGTH_DEG / 2 * np.cos(t)
    return latitude, longitude % 360.0


@dataclass(frozen=True, slots=True)
class GrsState:
    longitude_ii_deg: float
    longitude_iii_deg: float
    central_meridian_ii_deg: float
    from_central_meridian_deg: float  # + : past the CM (west of it; it will set), − : coming
    visible: bool  # on the Earth-facing hemisphere

    def text(self) -> str:
        if not self.visible:
            return "Great Red Spot on the far side"
        offset = self.from_central_meridian_deg
        if abs(offset) < 5:
            where = "on the central meridian"
        elif offset < 0:
            where = f"{-offset:.0f}° before the central meridian (approaching)"
        else:
            where = f"{offset:.0f}° past the central meridian"
        return f"Great Red Spot {where}"


def grs_state(geometry: DiscGeometry, spot: GreatRedSpot, when: datetime) -> GrsState:
    longitude = spot.longitude_at(when)
    cm = geometry.jupiter_system(2)
    offset = (cm - longitude + 180.0) % 360.0 - 180.0
    point = geometry.surface([GRS_LATITUDE_DEG], [geometry.system_ii_to_iii(longitude)])
    return GrsState(
        longitude, geometry.system_ii_to_iii(longitude), cm, offset, bool(point.facing[0] > 0)
    )


def grs_transits(
    geometry_at: Callable[[datetime], DiscGeometry],
    spot: GreatRedSpot,
    start: datetime,
    hours: float = 24.0,
) -> list[datetime]:
    """Times when the GRS crosses Jupiter's central meridian between ``start`` and ``+hours``.

    ``geometry_at`` gives Jupiter's disc geometry at an instant (for the observer's site).
    Each transit is refined by Newton steps on the System II central meridian (≈ 870°/day).
    """
    rate = 870.27 / 86400.0  # degrees per second, close enough to converge in a few steps
    result: list[datetime] = []
    when = start
    end = start + timedelta(hours=hours)
    while when <= end:
        geometry = geometry_at(when)
        gap = (spot.longitude_at(when) - geometry.jupiter_system(2)) % 360.0
        guess = when + timedelta(seconds=gap / rate)
        for _ in range(3):
            g = geometry_at(guess)
            error = (spot.longitude_at(guess) - g.jupiter_system(2) + 180.0) % 360.0 - 180.0
            guess += timedelta(seconds=error / rate)
        if guess > end:
            break
        if guess >= start and (not result or (guess - result[-1]).total_seconds() > 3600):
            result.append(guess)
        when = guess + timedelta(hours=1)
    return result


# --- Mars ------------------------------------------------------------------------------------

# Perennial (residual) caps, approximate: the north cap is about 1,100 km across around the
# pole; the south cap about 400 km across, centred 87°S, 315°E (it is offset from the pole).
MARS_NORTH_CAP_EDGE_DEG = 80.7
MARS_SOUTH_CAP_CENTRE = (-87.0, 45.0)  # planetographic latitude, west longitude
MARS_SOUTH_CAP_RADIUS_DEG = 3.4


def mars_caps(count: int = 72) -> list[tuple[str, np.ndarray, np.ndarray]]:
    """Perennial cap outlines: (name, latitudes, west longitudes)."""
    t = np.linspace(0.0, 360.0, count, endpoint=False)
    north = ("North polar cap (perennial)", np.full(count, MARS_NORTH_CAP_EDGE_DEG), t)
    lat0, lon0 = MARS_SOUTH_CAP_CENTRE
    angle = np.radians(t)
    lat = lat0 + MARS_SOUTH_CAP_RADIUS_DEG * np.sin(angle)
    lon = lon0 + MARS_SOUTH_CAP_RADIUS_DEG * np.cos(angle) / np.cos(np.radians(lat0 + 1.5))
    return [north, ("South polar cap (perennial)", lat, lon % 360.0)]


@dataclass(frozen=True, slots=True)
class MarsSeason:
    solar_longitude_deg: float
    north_tilt_deg: float  # sub-Earth latitude: + north pole tipped towards Earth
    sun_latitude_deg: float

    @property
    def northern_season(self) -> str:
        return ("spring", "summer", "autumn", "winter")[int(self.solar_longitude_deg // 90) % 4]

    def text(self) -> list[str]:
        ls = self.solar_longitude_deg
        lines = [f"Ls {ls:.1f}°: northern {self.northern_season}, southern "
                 f"{('autumn', 'winter', 'spring', 'summer')[int(ls // 90) % 4]}"]  # fmt: skip
        pole = "north" if self.north_tilt_deg > 0 else "south"
        lines.append(
            f"{pole.capitalize()} pole tipped {abs(self.north_tilt_deg):.1f}° towards Earth"
        )
        night = "south" if self.sun_latitude_deg > 0 else "north"
        lines.append(f"{night.capitalize()} polar region in seasonal darkness")
        if 0 <= ls < 90:
            lines.append("North seasonal cap shrinking towards the perennial cap")
        elif 180 <= ls < 315:
            lines.append("South seasonal cap shrinking towards the perennial cap")
        elif 90 <= ls < 180:
            lines.append("North perennial cap exposed; south cap under the winter polar hood")
        else:
            lines.append("South perennial cap exposed; north cap under the winter polar hood")
        return lines


def mars_orbit_normal(days: float) -> np.ndarray:
    """Mars's heliocentric orbital angular momentum direction (ICRF) at TDB ``days``."""
    when = Time(J2000_JD, days, format="jd", scale="tdb")
    with offline_astrometry():
        mars = get_body_barycentric_posvel("mars", when, ephemeris="builtin")
        sun = get_body_barycentric_posvel("sun", when, ephemeris="builtin")
    r = (mars[0] - sun[0]).xyz.to_value(u.km)
    v = (mars[1] - sun[1]).xyz.to_value(u.km / u.s)
    normal = np.cross(r, v)
    return normal / np.linalg.norm(normal)


def mars_season(geometry: DiscGeometry) -> MarsSeason:
    """Season on Mars as seen in ``geometry`` (Ls at the instant the light left Mars)."""
    normal = mars_orbit_normal(geometry.emission_days)
    ls = solar_longitude_deg(geometry.pole, normal, geometry.to_sun)
    return MarsSeason(ls, geometry.sub_observer_latitude_deg, geometry.sub_solar_latitude_deg)


def mars_season_at(site: Observatory, when: datetime) -> MarsSeason:
    from aio_astro.sky.ephemeris import body_position  # here: ephemeris must not import us

    geometry = body_position("Mars", site, when).disc
    assert geometry is not None
    return mars_season(geometry)


# --- Moon ------------------------------------------------------------------------------------

PLAIN_CODES = frozenset({"ME", "OC", "SI", "LC", "PA", "PL"})
RELIEF_CODES = frozenset({"AA", "MO", "RU", "VA", "PR"})  # craters, mountains, scarps, valleys


@dataclass(frozen=True, slots=True)
class LunarFeature:
    name: str
    code: str  # IAU feature type code: AA crater, ME mare, MO mons, …
    latitude_deg: float
    longitude_deg: float  # east, 0–360
    diameter_km: float

    @property
    def plain(self) -> bool:
        return self.code in PLAIN_CODES


@dataclass(frozen=True, slots=True)
class LunarFeatures:
    source: str
    exported: str
    features: tuple[LunarFeature, ...]  # largest first


@cache
def lunar_features() -> LunarFeatures:
    raw = json.loads(gzip.decompress((files("aio_astro.data") / LUNAR_FEATURES_FILE).read_bytes()))
    if raw.get("format") != 1:
        raise ValueError("Unsupported lunar feature data")
    items = tuple(LunarFeature(str(n), str(c), float(la), float(lo), float(d))
                  for n, c, la, lo, d in raw["features"])  # fmt: skip
    return LunarFeatures(str(raw["source"]), str(raw["exported"]), items)


@dataclass(frozen=True, slots=True)
class FeatureView:
    feature: LunarFeature
    east_arcsec: float
    north_arcsec: float
    facing: float  # cosine of the angle from the sub-Earth point (> 0 visible)
    sun_altitude_deg: float  # Sun's altitude seen from the feature (< 0 in darkness)


def lunar_views(geometry: DiscGeometry, minimum_km: float = 0.0) -> list[FeatureView]:
    """Visible lunar features at least ``minimum_km`` across, largest first."""
    chosen = [f for f in lunar_features().features if f.diameter_km >= minimum_km or f.plain]
    if not chosen:
        return []
    points = geometry.surface([f.latitude_deg for f in chosen], [f.longitude_deg for f in chosen])
    result = []
    for k, feature in enumerate(chosen):
        if points.facing[k] <= 0:
            continue
        result.append(
            FeatureView(
                feature,
                float(points.east_arcsec[k]),
                float(points.north_arcsec[k]),
                float(points.facing[k]),
                float(np.degrees(np.arcsin(np.clip(points.sunlit[k], -1, 1)))),
            )
        )
    return result


def near_terminator(views: list[FeatureView], limit: int = 8) -> list[FeatureView]:
    """Lit craters, mountains, scarps and valleys with the Sun under 12°: the best relief."""
    lit = [v for v in views if 0 < v.sun_altitude_deg < 12 and v.feature.code in RELIEF_CODES]
    lit.sort(key=lambda v: -v.feature.diameter_km)
    return lit[:limit]
