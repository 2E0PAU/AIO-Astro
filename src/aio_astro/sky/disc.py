"""Orientation of the Moon's and planets' discs: poles, central meridians, rings and surfaces.

Rotation models are the IAU Working Group on Cartographic Coordinates and Rotational Elements
recommendations (Archinal et al. 2011, Celest. Mech. Dyn. Astron. 109, 101; 2018, 130, 22):
the north pole's ICRF right ascension and declination and the prime-meridian angle ``W``,
evaluated at the instant the light left the body. Long-period terms below 0.01° are omitted;
Mars uses the 2009 form, which the 2015 series reproduces to 0.01°. Jupiter's System III is
the body frame; the traditional cloud-top Systems I and II use the IAU rotation rates 877.90°
and 870.27° per day.

All vectors are ICRF axes. "Planetocentric" latitude is the angle at the centre;
"planetographic" latitude is measured from the ellipsoid normal (what Horizons and most maps
call planetodetic). Longitudes are east-positive internally; for prograde rotators the
traditional observing convention (central meridian, System II, Mars) is west longitude, and
:attr:`DiscGeometry.west_longitudes` says which applies. Nothing here imports Qt.
"""

from dataclasses import dataclass
from math import atan2, cos, degrees, radians, sin

import numpy as np
from numpy.typing import ArrayLike, NDArray

ARCSEC_PER_RAD = 206264.80624709636

# IAU 2015 equatorial and polar radii (km); the Moon and Venus are spheres.
RADII_KM = {
    "Moon": (1737.4, 1737.4),
    "Mercury": (2440.53, 2438.26),
    "Venus": (6051.8, 6051.8),
    "Mars": (3396.19, 3376.20),
    "Jupiter": (71492.0, 66854.0),
    "Saturn": (60268.0, 54364.0),
    "Uranus": (25559.0, 24973.0),
    "Neptune": (24764.0, 24341.0),
}

# Bodies whose observing convention is west longitude (prograde rotation).
_WEST = frozenset({"Mercury", "Mars", "Jupiter", "Saturn", "Neptune"})

# Jupiter's traditional cloud-top systems: W = W0 + rate·d (IAU; Systems I and II).
JUPITER_SYSTEM_I = (67.1, 877.900)
JUPITER_SYSTEM_II = (43.3, 870.270)
JUPITER_SYSTEM_III = (284.95, 870.5360000)


def _moon(d: float, t: float) -> tuple[float, float, float]:
    e = [
        radians(v)
        for v in (
            125.045 - 0.0529921 * d,
            250.089 - 0.1059842 * d,
            260.008 + 13.0120009 * d,
            176.625 + 13.3407154 * d,
            357.529 + 0.9856003 * d,
            311.589 + 26.4057084 * d,
            134.963 + 13.0649930 * d,
            276.617 + 0.3287146 * d,
            34.226 + 1.7484877 * d,
            15.134 - 0.1589763 * d,
            119.743 + 0.0036096 * d,
            239.961 + 0.1643573 * d,
            25.053 + 12.9590088 * d,
        )
    ]
    ra = (
        269.9949 + 0.0031 * t - 3.8787 * sin(e[0]) - 0.1204 * sin(e[1]) + 0.0700 * sin(e[2])
        - 0.0172 * sin(e[3]) + 0.0072 * sin(e[5]) - 0.0052 * sin(e[9]) + 0.0043 * sin(e[12])
    )  # fmt: skip
    dec = (
        66.5392 + 0.0130 * t + 1.5419 * cos(e[0]) + 0.0239 * cos(e[1]) - 0.0278 * cos(e[2])
        + 0.0068 * cos(e[3]) - 0.0029 * cos(e[5]) + 0.0009 * cos(e[6]) + 0.0008 * cos(e[9])
        - 0.0009 * cos(e[12])
    )  # fmt: skip
    w = (
        38.3213 + 13.17635815 * d - 1.4e-12 * d * d + 3.5610 * sin(e[0]) + 0.1208 * sin(e[1])
        - 0.0642 * sin(e[2]) + 0.0158 * sin(e[3]) + 0.0252 * sin(e[4]) - 0.0066 * sin(e[5])
        - 0.0047 * sin(e[6]) - 0.0046 * sin(e[7]) + 0.0028 * sin(e[8]) + 0.0052 * sin(e[9])
        + 0.0040 * sin(e[10]) + 0.0019 * sin(e[11]) - 0.0044 * sin(e[12])
    )  # fmt: skip
    return ra, dec, w


def _neptune(d: float, t: float) -> tuple[float, float, float]:
    n = radians(357.85 + 52.316 * t)
    return 299.36 + 0.70 * sin(n), 43.46 - 0.51 * cos(n), 249.978 + 541.1397757 * d - 0.48 * sin(n)


def rotation_elements(name: str, days: float) -> tuple[float, float, float]:
    """Pole RA, pole Dec and prime-meridian angle W (degrees) at TDB ``days`` since J2000.0."""
    t = days / 36525.0
    d = days
    if name == "Moon":
        return _moon(d, t)
    if name == "Neptune":
        return _neptune(d, t)
    if name == "Mercury":
        return 281.0103 - 0.0328 * t, 61.4155 - 0.0049 * t, 329.5988 + 6.1385108 * d
    if name == "Venus":
        return 272.76, 67.16, 160.20 - 1.4813688 * d
    if name == "Mars":
        return 317.68143 - 0.1061 * t, 52.88650 - 0.0609 * t, 176.630 + 350.89198226 * d
    if name == "Jupiter":
        w0, rate = JUPITER_SYSTEM_III
        return 268.056595 - 0.006499 * t, 64.495303 + 0.002413 * t, w0 + rate * d
    if name == "Saturn":
        return 40.589 - 0.036 * t, 83.537 - 0.004 * t, 38.90 + 810.7939024 * d
    if name == "Uranus":
        return 257.311, -15.175, 203.81 - 501.1600928 * d
    raise ValueError(f"No rotation model for {name!r}")


def body_to_icrf(name: str, days: float) -> NDArray[np.float64]:
    """Rotation (3, 3) taking body-fixed vectors to ICRF axes: Rz(90°+α0)·Rx(90°−δ0)·Rz(W)."""
    ra, dec, w = (radians(v) for v in rotation_elements(name, days))

    def rz(a: float) -> NDArray[np.float64]:
        return np.array([[cos(a), -sin(a), 0.0], [sin(a), cos(a), 0.0], [0.0, 0.0, 1.0]])

    def rx(a: float) -> NDArray[np.float64]:
        return np.array([[1.0, 0.0, 0.0], [0.0, cos(a), -sin(a)], [0.0, sin(a), cos(a)]])

    return rz(np.pi / 2 + ra) @ rx(np.pi / 2 - dec) @ rz(w)


def sky_basis(direction: ArrayLike) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Unit east and north vectors on the sky at an observer→body ICRF ``direction``."""
    d = np.asarray(direction, dtype=np.float64)
    d = d / np.linalg.norm(d)
    east = np.cross([0.0, 0.0, 1.0], d)
    norm = np.linalg.norm(east)
    east = np.array([0.0, 1.0, 0.0]) if norm < 1e-12 else east / norm
    return east, np.cross(d, east)


def position_angle_deg(vector: ArrayLike, direction: ArrayLike) -> float:
    """Position angle (east of north, degrees) of ``vector`` projected on the sky at
    ``direction``."""
    east, north = sky_basis(direction)
    v = np.asarray(vector, dtype=np.float64)
    return degrees(atan2(float(v @ east), float(v @ north))) % 360.0


def planetographic_deg(name: str, planetocentric_deg: float) -> float:
    a, b = RADII_KM[name]
    return degrees(atan2((a / b) ** 2 * sin(radians(planetocentric_deg)),
                         cos(radians(planetocentric_deg))))  # fmt: skip


@dataclass(frozen=True, slots=True, eq=False)
class DiscGeometry:
    """How a body's disc is presented to the observer at one instant."""

    name: str
    equatorial_radius_km: float
    polar_radius_km: float
    distance_km: float
    rotation: NDArray[np.float64]  # (3, 3) body-fixed → ICRF at emission
    to_observer: NDArray[np.float64]  # unit, body → observer
    to_sun: NDArray[np.float64]  # unit, body → Sun
    east: NDArray[np.float64]  # sky basis at the body (unit ICRF vectors)
    north: NDArray[np.float64]
    emission_days: float  # TDB days since J2000.0 when the light left the body

    @property
    def west_longitudes(self) -> bool:
        return self.name in _WEST

    @property
    def pole(self) -> NDArray[np.float64]:
        return self.rotation[:, 2]

    @property
    def pole_position_angle_deg(self) -> float:
        """Position angle of the north pole on the sky, east of (ICRF) north."""
        return degrees(atan2(float(self.pole @ self.east), float(self.pole @ self.north))) % 360

    def _sub_point(self, vector: NDArray[np.float64]) -> tuple[float, float]:
        body = self.rotation.T @ vector
        latitude = degrees(atan2(body[2], float(np.hypot(body[0], body[1]))))
        east = degrees(atan2(body[1], body[0])) % 360.0
        return latitude, east

    @property
    def sub_observer_latitude_deg(self) -> float:
        """Planetocentric latitude of the disc centre (Saturn: ring opening angle B)."""
        return self._sub_point(self.to_observer)[0]

    @property
    def sub_solar_latitude_deg(self) -> float:
        """Planetocentric latitude of the Sun (Saturn: B′, the lit face of the rings)."""
        return self._sub_point(self.to_sun)[0]

    def longitude(self, east_deg: float) -> float:
        """An east longitude in this body's observing convention."""
        return (-east_deg) % 360.0 if self.west_longitudes else east_deg % 360.0

    @property
    def central_meridian_deg(self) -> float:
        """Longitude of the disc centre in the observing convention (Jupiter: System III)."""
        return self.longitude(self._sub_point(self.to_observer)[1])

    @property
    def sub_solar_longitude_deg(self) -> float:
        return self.longitude(self._sub_point(self.to_sun)[1])

    @property
    def apparent_radii_arcsec(self) -> tuple[float, float]:
        """Semi-major (equatorial) and projected polar semi-axis of the disc outline."""
        a, b = self.equatorial_radius_km, self.polar_radius_km
        tilt = radians(self.sub_observer_latitude_deg)
        polar = float(np.sqrt((a * sin(tilt)) ** 2 + (b * cos(tilt)) ** 2))
        scale = ARCSEC_PER_RAD / self.distance_km
        return a * scale, polar * scale

    def jupiter_system(self, system: int) -> float:
        """Jupiter's central meridian in System I, II or III (west longitude, degrees)."""
        w0, rate = {1: JUPITER_SYSTEM_I, 2: JUPITER_SYSTEM_II, 3: JUPITER_SYSTEM_III}[system]
        w3 = JUPITER_SYSTEM_III[0] + JUPITER_SYSTEM_III[1] * self.emission_days
        return (self.central_meridian_deg + (w0 + rate * self.emission_days) - w3) % 360.0

    def system_ii_to_iii(self, longitude_deg: float) -> float:
        """Convert a Jupiter System II west longitude to System III at this instant."""
        return (longitude_deg - (self.jupiter_system(2) - self.central_meridian_deg)) % 360.0

    def colongitude_deg(self) -> float:
        """Moon: the Sun's selenographic colongitude (morning terminator longitude, east)."""
        return (90.0 - self._sub_point(self.to_sun)[1]) % 360.0

    def surface(
        self,
        latitude_deg: ArrayLike,
        longitude_deg: ArrayLike,
        *,
        planetographic: bool = True,
        height_km: float = 0.0,
    ) -> "SurfacePoints":
        """Sky offsets and visibility of surface points (longitudes in the body's convention)."""
        lat = np.radians(np.atleast_1d(np.asarray(latitude_deg, dtype=np.float64)))
        lon = np.atleast_1d(np.asarray(longitude_deg, dtype=np.float64))
        east = np.radians(-lon if self.west_longitudes else lon)
        a, b = self.equatorial_radius_km + height_km, self.polar_radius_km + height_km
        if planetographic:
            normal = np.column_stack([np.cos(lat) * np.cos(east), np.cos(lat) * np.sin(east),
                                      np.sin(lat)])  # fmt: skip
            scale = 1.0 / np.sqrt(a * a * normal[:, 0] ** 2 + a * a * normal[:, 1] ** 2
                                  + b * b * normal[:, 2] ** 2)  # fmt: skip
            point = normal * np.array([a * a, a * a, b * b]) * scale[:, None]
        else:
            radius = a * b / np.sqrt((b * np.cos(lat)) ** 2 + (a * np.sin(lat)) ** 2)
            point = radius[:, None] * np.column_stack(
                [np.cos(lat) * np.cos(east), np.cos(lat) * np.sin(east), np.sin(lat)]
            )
        normal = point / np.array([a * a, a * a, b * b])
        normal /= np.linalg.norm(normal, axis=1)[:, None]
        icrf = point @ self.rotation.T
        normal_icrf = normal @ self.rotation.T
        scale = ARCSEC_PER_RAD / self.distance_km
        return SurfacePoints(
            east_arcsec=icrf @ self.east * scale,
            north_arcsec=icrf @ self.north * scale,
            facing=normal_icrf @ self.to_observer,
            sunlit=normal_icrf @ self.to_sun,
        )

    def rotated(self, seconds: float) -> "DiscGeometry":
        """The same view ``seconds`` later with only the body's rotation advanced.

        Over a day the viewing directions change by a few tenths of a degree, so this is a
        cheap way to predict central-meridian transits (the body still needs recomputing for
        its position on the sky).
        """
        days = self.emission_days + seconds / 86400.0
        return DiscGeometry(
            self.name, self.equatorial_radius_km, self.polar_radius_km, self.distance_km,
            body_to_icrf(self.name, days), self.to_observer, self.to_sun, self.east,
            self.north, days,
        )  # fmt: skip

    def sky_offset_arcsec(self, vector_km: ArrayLike) -> tuple[float, float]:
        """East and north sky offsets of a body-centred ICRF vector (km), in arcseconds."""
        v = np.asarray(vector_km, dtype=np.float64)
        scale = ARCSEC_PER_RAD / self.distance_km
        return float(v @ self.east) * scale, float(v @ self.north) * scale


@dataclass(frozen=True, slots=True, eq=False)
class SurfacePoints:
    """Projected surface points: offsets from the disc centre and cosines of the normal with
    the directions to the observer (> 0: on the visible face) and the Sun (> 0: in daylight)."""

    east_arcsec: NDArray[np.float64]
    north_arcsec: NDArray[np.float64]
    facing: NDArray[np.float64]
    sunlit: NDArray[np.float64]


def disc_geometry(
    name: str,
    observer_to_body_km: ArrayLike,
    observer_to_sun_km: ArrayLike,
    emission_days: float,
) -> DiscGeometry:
    """Geometry for a body seen along ``observer_to_body_km`` (light-time corrected)."""
    body = np.asarray(observer_to_body_km, dtype=np.float64)
    sun = np.asarray(observer_to_sun_km, dtype=np.float64) - body
    distance = float(np.linalg.norm(body))
    east, north = sky_basis(body)
    a, b = RADII_KM[name]
    return DiscGeometry(
        name=name,
        equatorial_radius_km=a,
        polar_radius_km=b,
        distance_km=distance,
        rotation=body_to_icrf(name, emission_days),
        to_observer=-body / distance,
        to_sun=sun / np.linalg.norm(sun),
        east=east,
        north=north,
        emission_days=emission_days,
    )


def solar_longitude_deg(pole: ArrayLike, orbit_normal: ArrayLike, to_sun: ArrayLike) -> float:
    """Areocentric (planetocentric) solar longitude Ls: 0° at the northern spring equinox.

    The equinox direction is where the body's equator meets its orbital plane, ascending for
    the Sun: ``pole × orbit_normal``. Ls is the Sun's angle from it, in the orbital plane.
    """
    z = np.asarray(pole, dtype=np.float64)
    h = np.asarray(orbit_normal, dtype=np.float64)
    h = h / np.linalg.norm(h)
    x = np.cross(z, h)
    x /= np.linalg.norm(x)
    y = np.cross(h, x)
    s = np.asarray(to_sun, dtype=np.float64)
    return degrees(atan2(float(s @ y), float(s @ x))) % 360.0


def ray_ellipsoid(origin: ArrayLike, direction: ArrayLike, a: float, b: float) -> float | None:
    """Smallest ``t ≥ 0`` with ``origin + t·direction`` on the spheroid (body frame), else None."""
    scale = np.array([1.0, 1.0, a / b])
    o = np.asarray(origin, dtype=np.float64) * scale
    d = np.asarray(direction, dtype=np.float64) * scale
    qa, qb, qc = float(d @ d), 2.0 * float(o @ d), float(o @ o) - a * a
    disc = qb * qb - 4 * qa * qc
    if disc < 0:
        return None
    root = float(np.sqrt(disc))
    for t in ((-qb - root) / (2 * qa), (-qb + root) / (2 * qa)):
        if t >= 0:
            return t
    return None


@dataclass(frozen=True, slots=True)
class SatelliteView:
    """A moon seen against its planet: offsets (arcsec) and transit/occultation/eclipse state."""

    east_arcsec: float  # from the planet's disc centre
    north_arcsec: float
    in_front: bool  # nearer than the planet's centre
    transit: bool  # in front of the planet's disc
    occulted: bool  # hidden behind the planet's disc
    eclipsed: bool  # inside the planet's shadow (umbra of a point Sun)
    shadow_east_arcsec: float | None  # the moon's shadow on the visible disc, if any
    shadow_north_arcsec: float | None

    @property
    def status(self) -> str | None:
        if self.occulted:
            return "occulted"
        if self.eclipsed:
            return "eclipsed"
        if self.transit:
            return "transit"
        return None


def satellite_view(geometry: DiscGeometry, offset_km: ArrayLike) -> SatelliteView:
    """Where a moon at ``offset_km`` (planet-centred, ICRF) appears relative to its planet."""
    m = np.asarray(offset_km, dtype=np.float64)
    a, b = geometry.equatorial_radius_km, geometry.polar_radius_km
    to_body = geometry.rotation.T
    m_body = to_body @ m
    observer = to_body @ geometry.to_observer
    sun = to_body @ geometry.to_sun
    in_front = float(m @ geometry.to_observer) > 0
    # Sight line through the moon: it overlaps the disc when the line meets the spheroid.
    behind = ray_ellipsoid(m_body, observer, a, b)
    crossing = ray_ellipsoid(m_body - observer * 1e9, observer, a, b) is not None
    occulted = behind is not None
    transit = in_front and crossing
    eclipsed = ray_ellipsoid(m_body, sun, a, b) is not None
    east, north = geometry.sky_offset_arcsec(m)
    shadow_east = shadow_north = None
    hit = ray_ellipsoid(m_body, -sun, a, b)
    if hit is not None and float(m @ geometry.to_sun) > 0:
        point = m_body - sun * hit
        normal = point / np.array([a * a, a * a, b * b])
        if float(normal @ observer) > 0:
            shadow_east, shadow_north = geometry.sky_offset_arcsec(geometry.rotation @ point)
    return SatelliteView(
        east, north, in_front, transit, occulted, eclipsed, shadow_east, shadow_north
    )


# --- Outlines (sky offsets in arcseconds; east, north) -----------------------------------------
#
# Work in "scaled" body coordinates (z multiplied by a/b), where the spheroid is a sphere of the
# equatorial radius: there the limb is the great circle normal to ``o''`` and the terminator the
# one normal to ``s''`` (the observer and Sun directions with z multiplied by a/b, so that
# ``normal · direction = 0`` is preserved).


def _scaled(geometry: DiscGeometry) -> tuple[NDArray, NDArray, NDArray, float]:
    a, b = geometry.equatorial_radius_km, geometry.polar_radius_km
    scale = np.array([1.0, 1.0, a / b])
    to_body = geometry.rotation.T
    o = (to_body @ geometry.to_observer) * scale
    s = (to_body @ geometry.to_sun) * scale
    return scale, o / np.linalg.norm(o), s / np.linalg.norm(s), a


def _project(geometry: DiscGeometry, scaled_points: NDArray, scale: NDArray) -> NDArray:
    body = scaled_points / scale
    icrf = body @ geometry.rotation.T
    factor = ARCSEC_PER_RAD / geometry.distance_km
    return np.column_stack([icrf @ geometry.east, icrf @ geometry.north]) * factor


def _arc(start: NDArray, end: NDArray, axis: NDArray, radius: float, count: int) -> NDArray:
    """Points from ``start`` to ``end`` along the great circle normal to ``axis`` (short way)."""
    u = start - axis * (start @ axis)
    v = end - axis * (end @ axis)
    u, v = u / np.linalg.norm(u), v / np.linalg.norm(v)
    angle = atan2(float(np.linalg.norm(np.cross(u, v))), float(u @ v))
    if angle < 1e-9:
        return (u * radius)[None, :]
    w = np.cross(axis, u)
    if float(w @ v) < 0:
        w = -w
    t = np.linspace(0.0, angle, max(2, count))
    return radius * (np.cos(t)[:, None] * u + np.sin(t)[:, None] * w)


def limb_outline(geometry: DiscGeometry, count: int = 120) -> NDArray[np.float64]:
    """The disc outline (N, 2)."""
    scale, o, _, a = _scaled(geometry)
    seed = np.array([0.0, 0.0, 1.0]) if abs(o[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    u = np.cross(o, seed)
    u /= np.linalg.norm(u)
    v = np.cross(o, u)
    t = np.linspace(0.0, 2 * np.pi, count, endpoint=False)
    return _project(geometry, a * (np.cos(t)[:, None] * u + np.sin(t)[:, None] * v), scale)


def lit_outline(geometry: DiscGeometry, count: int = 90) -> NDArray[np.float64]:
    """The sunlit part of the visible disc (N, 2): lit limb half then the terminator."""
    scale, o, s, a = _scaled(geometry)
    c = np.cross(s, o)
    if np.linalg.norm(c) < 1e-9:  # full or new: the limb, or nothing
        return limb_outline(geometry, count) if float(s @ o) > 0 else np.empty((0, 2))
    c /= np.linalg.norm(c)
    limb_mid = np.cross(o, c)  # lit side of the limb
    term_mid = np.cross(s, c)
    if float(term_mid @ o) < 0:
        term_mid = -term_mid
    t = np.linspace(0.0, np.pi, count)
    limb = np.cos(t)[:, None] * c + np.sin(t)[:, None] * limb_mid
    terminator = np.cos(t)[:, None] * (-c) + np.sin(t)[:, None] * term_mid
    return _project(geometry, a * np.vstack([limb, terminator[1:-1]]), scale)


def visible_region(
    geometry: DiscGeometry,
    latitude_deg: ArrayLike,
    longitude_deg: ArrayLike,
    *,
    planetographic: bool = True,
) -> NDArray[np.float64]:
    """A closed surface polygon clipped to the visible face, as a sky polygon (N, 2).

    Vertices are latitude/longitude pairs in the body's convention, without repeating the first.
    Where the polygon passes behind the limb the limb itself (the short way) closes it.
    """
    lat = np.radians(np.atleast_1d(np.asarray(latitude_deg, dtype=np.float64)))
    lon = np.atleast_1d(np.asarray(longitude_deg, dtype=np.float64))
    east = np.radians(-lon if geometry.west_longitudes else lon)
    a, b = geometry.equatorial_radius_km, geometry.polar_radius_km
    if planetographic:
        normal = np.column_stack([np.cos(lat) * np.cos(east), np.cos(lat) * np.sin(east),
                                  np.sin(lat)])  # fmt: skip
        body = normal * np.array([a * a, a * a, b * b])
        body /= np.sqrt(a * a * normal[:, 0] ** 2 + a * a * normal[:, 1] ** 2
                        + b * b * normal[:, 2] ** 2)[:, None]  # fmt: skip
    else:
        radius = a * b / np.sqrt((b * np.cos(lat)) ** 2 + (a * np.sin(lat)) ** 2)
        body = radius[:, None] * np.column_stack(
            [np.cos(lat) * np.cos(east), np.cos(lat) * np.sin(east), np.sin(lat)]
        )
    scale, o, _, radius = _scaled(geometry)
    scaled = body * scale
    side = scaled @ o
    if np.all(side >= 0):
        return _project(geometry, scaled, scale)
    if np.all(side < 0):
        return np.empty((0, 2))
    out: list[NDArray] = []
    exit_point: NDArray | None = None
    first_entry: NDArray | None = None
    count = len(scaled)
    start = int(np.argmax(side >= 0))  # begin on a visible vertex
    for step in range(count):
        i = (start + step) % count
        j = (i + 1) % count
        p, q = scaled[i], scaled[j]
        sp, sq = side[i], side[j]
        if sp >= 0:
            out.append(p[None, :])
        if (sp >= 0) != (sq >= 0):
            cross = p + (q - p) * (sp / (sp - sq))
            cross = cross - o * (cross @ o)
            cross = radius * cross / np.linalg.norm(cross)
            if sp >= 0:
                exit_point = cross
                out.append(cross[None, :])
            else:
                if exit_point is not None:
                    out.append(_arc(exit_point, cross, o, radius, 16))
                    exit_point = None
                else:
                    first_entry = cross
                out.append(cross[None, :])
    if exit_point is not None and first_entry is not None:
        out.append(_arc(exit_point, first_entry, o, radius, 16))
    return _project(geometry, np.vstack(out), scale)


def ring_outline(
    geometry: DiscGeometry, radius_km: float, front: bool | None = None, count: int = 120
) -> NDArray[np.float64]:
    """A circle in the equatorial (ring) plane as a sky polyline (N, 2).

    ``front`` keeps only the half nearer the observer (True) or farther (False), as an open arc
    ordered by angle; ``None`` returns the whole closed circle.
    """
    o_body = geometry.rotation.T @ geometry.to_observer
    centre = atan2(float(o_body[1]), float(o_body[0]))  # ring azimuth nearest the observer
    if front is None:
        t = np.linspace(0.0, 2 * np.pi, count, endpoint=False)
    elif front:
        t = np.linspace(centre - np.pi / 2, centre + np.pi / 2, count // 2 + 1)
    else:
        t = np.linspace(centre + np.pi / 2, centre + 3 * np.pi / 2, count // 2 + 1)
    body = radius_km * np.column_stack([np.cos(t), np.sin(t), np.zeros_like(t)])
    icrf = body @ geometry.rotation.T
    factor = ARCSEC_PER_RAD / geometry.distance_km
    return np.column_stack([icrf @ geometry.east, icrf @ geometry.north]) * factor
