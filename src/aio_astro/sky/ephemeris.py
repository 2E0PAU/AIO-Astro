"""Offline Sun, Moon and planet positions and the twilight timeline of a night.

The Moon and the planets come from bundled NASA/JPL Horizons tables for 2000–2050
(:mod:`aio_astro.sky.major_bodies`); the Sun, and every body outside that span, from Astropy's
``builtin`` ephemeris (ERFA ``epv00``/``plan94``), so no kernel download or network access is
ever needed. Each body's barycentric position at its light-emission time goes through Astropy's
ICRS→AltAz transform with distance (parallax and aberration), the path the bundled spacecraft
use. All transforms run inside :func:`offline_astrometry`. Altitudes are geometric (pressure 0, no
refraction) like the rest of the chart; rise/set events therefore use the conventional
geometric centre altitudes that already include standard refraction and the mean
semi-diameter (see :data:`SUNRISE_ALTITUDE_DEG` and :data:`MOONRISE_ALTITUDE_DEG`).

Body directions are topocentric: the apparent Alt/Az as seen from the site, re-expressed as an
ICRS-axes direction treated exactly like a star (unit sphere, no distance). Feeding that
direction back through the normal ICRS→AltAz or ICRS→mount-frame pipeline reproduces the
apparent position, which is what the chart and a slew need. The direction is only valid for the
instant it was computed for; hardware commands must recompute it at the actual current UTC.

Deep-space probes (:mod:`aio_astro.sky.spacecraft`) are bodies too, of kind ``"Spacecraft"``:
their bundled JPL Horizons trajectories are light-time corrected for the site and then take
the same AltAz path, so the chart, slews and image checks treat them like planets. A probe is
only listed while its trajectory covers the instant; asking for it outside that span raises
:class:`~aio_astro.sky.spacecraft.SpacecraftCoverageError`.

Planetary moons (:mod:`aio_astro.sky.satellites`, kind ``"Planetary moon"``) are their planet's
apparent vector plus the bundled planet-centred offset at the moon's emission time, so they
sit exactly where they should relative to the planet as drawn. The Moon and the planets also
carry a :class:`~aio_astro.sky.disc.DiscGeometry` (pole, central meridian, ring tilt) and each
planetary moon a :class:`~aio_astro.sky.disc.SatelliteView` (transit, occultation, eclipse,
shadow on the disc).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

import numpy as np
from astropy import units as u
from astropy.coordinates import (
    GCRS,
    AltAz,
    CartesianRepresentation,
    EarthLocation,
    SkyCoord,
    UnitSphericalRepresentation,
)
from astropy.time import Time
from numpy.typing import NDArray

from aio_astro.domain.models import Observatory, Target
from aio_astro.sky import major_bodies, satellites, spacecraft
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.disc import DiscGeometry, SatelliteView, disc_geometry, satellite_view

BODY_NAMES = ("Sun", "Moon", "Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune")

# IAU 2015 nominal values: Prša et al. 2016, AJ 152, 41 (Resolution B3, nominal solar radius)
# and the IAU WGCCRE 2015 report, Archinal et al. 2018, Celest. Mech. Dyn. Astron. 130, 22
# (mean lunar radius, planetary equatorial radii; Uranus/Neptune at the 1 bar level).
EQUATORIAL_RADIUS_KM = {
    "Sun": 695700.0,
    "Moon": 1737.4,
    "Mercury": 2440.53,
    "Venus": 6051.8,
    "Mars": 3396.19,
    "Jupiter": 71492.0,
    "Saturn": 60268.0,
    "Uranus": 25559.0,
    "Neptune": 24764.0,
}

# Geometric altitude of the centre at apparent rise/set: 34' standard refraction plus the mean
# semi-diameter (Sun 16', Moon 15.5'; topocentric Moon, so no parallax term).
SUNRISE_ALTITUDE_DEG = -50.0 / 60.0
MOONRISE_ALTITUDE_DEG = -49.5 / 60.0

SAMPLE_STEP = timedelta(minutes=5)
EVENT_TOLERANCE_S = 30.0
MOON_EVENT_MARGIN = timedelta(hours=1)


class Darkness(StrEnum):
    ASTRONOMICAL = "astronomical"
    NAUTICAL = "nautical"
    CIVIL = "civil"

    @property
    def sun_altitude_deg(self) -> float:
        """Geometric solar altitude at which this twilight ends (degrees)."""
        return _DARKNESS_LIMITS_DEG[self]


_DARKNESS_LIMITS_DEG = {
    Darkness.ASTRONOMICAL: -18.0,
    Darkness.NAUTICAL: -12.0,
    Darkness.CIVIL: -6.0,
}


@dataclass(frozen=True, slots=True)
class BodyPosition:
    """Apparent topocentric state of a Solar-System body at one instant."""

    name: str
    kind: str  # "Sun" | "Moon" | "Planet"
    ra_deg: float  # ICRS-axes direction as seen from the site
    dec_deg: float
    altitude_deg: float  # geometric (no refraction)
    azimuth_deg: float
    distance_km: float  # topocentric
    angular_diameter_arcsec: float  # 0 for spacecraft (drawn as a point)
    illuminated_fraction: float | None  # (1 + cos phase angle) / 2; None for Sun/spacecraft
    phase_angle_deg: float | None
    elongation_deg: float | None  # Sun–observer–body angle
    bright_limb_angle_deg: float | None  # PA of the bright limb midpoint, east of north
    light_time_s: float | None = None  # spacecraft: light time used for the position
    # Moon and planets: orientation of the disc (derived, so not part of equality)
    disc: DiscGeometry | None = field(default=None, compare=False)
    parent: str | None = None  # planetary moons: the planet they orbit
    view: SatelliteView | None = None  # planetary moons: position against the planet
    magnitude: float | None = None  # planetary moons: Horizons V(1,0) estimate, no phase term
    source: str = ""  # where the position came from (bundled Horizons table or Astropy)

    def target(self) -> Target:
        """Chart/slew target for this instant (ICRS-axes topocentric direction)."""
        return _target(self.name, self.ra_deg, self.dec_deg)


@dataclass(frozen=True, slots=True, eq=False)
class Night:
    """Sun and Moon timeline for the night beginning on ``evening_date`` (local)."""

    evening_date: date
    timezone: str
    sunset: datetime | None
    sunrise: datetime | None
    civil_dusk: datetime | None
    nautical_dusk: datetime | None
    astronomical_dusk: datetime | None
    astronomical_dawn: datetime | None
    nautical_dawn: datetime | None
    civil_dawn: datetime | None
    requested: Darkness
    achieved: Darkness | None  # darkest level reached; None = Sun never below −6°
    dark_start: datetime | None  # window of `dark_level`, clipped to the sampled span
    dark_end: datetime | None
    moon_illumination: float  # at the dark-window midpoint, else local midnight
    moonrise: datetime | None  # first events inside [sunset − 1 h, sunrise + 1 h]
    moonset: datetime | None
    samples: tuple[datetime, ...]  # 5-minute UTC samples over 24 h from local mean solar noon
    sun_altitude_deg: NDArray[np.float64]
    moon_altitude_deg: NDArray[np.float64]

    @property
    def dark_level(self) -> Darkness | None:
        """Level the dark window refers to: the requested one if reached, else ``achieved``."""
        return _window_level(self.requested, self.achieved)

    @property
    def dark_hours(self) -> float:
        """Length of the dark window in hours (0 when there is none)."""
        if self.dark_start is None or self.dark_end is None:
            return 0.0
        return (self.dark_end - self.dark_start).total_seconds() / 3600.0


def _require_aware(when: datetime) -> None:
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("Ephemeris calculations require a timezone-aware datetime")


def _location(site: Observatory) -> EarthLocation:
    return EarthLocation.from_geodetic(
        site.longitude * u.deg, site.latitude * u.deg, site.elevation_m * u.m
    )


def _natural(name: str) -> str | None:
    return next((body for body in BODY_NAMES if body.lower() == name.strip().lower()), None)


def _canonical(name: str) -> str:
    found = _natural(name) or satellites.canonical(name) or spacecraft.canonical(name)
    if found is None:
        raise ValueError(
            f"Unknown Solar-System body {name!r}; expected one of {', '.join(BODY_NAMES)}, "
            "a bundled planetary moon or a bundled spacecraft"
        )
    return found


def is_body_name(name: str) -> bool:
    """Whether ``name`` is a moving body: Sun, Moon, a planet, a planetary moon or a probe.

    Such targets have no fixed ICRS position and must be recomputed for each instant.
    """
    return (
        _natural(name) is not None
        or satellites.find(name) is not None
        or spacecraft.find(name) is not None
    )


def _kind(name: str) -> str:
    return name if name in ("Sun", "Moon") else "Planet"


def _apparent(
    names: Sequence[str],
    site: Observatory | None,
    when: Time,
    moons: Sequence[satellites.Satellite] = (),
) -> tuple[NDArray[np.float64], SkyCoord, dict[str, bool]]:
    """Observer-centred light-time-corrected vectors (N, 3) km, apparent coordinates and,
    per named body, whether its position came from the bundled Horizons table.

    Rows are ``names`` then ``moons``; each moon's parent must be in ``names``. The apparent
    coordinates are AltAz for a site and geocentric GCRS without one.
    """
    location = None if site is None else _location(site)
    observer = spacecraft.observer_barycentric_km(when, location)
    now = spacecraft.tdb_days(when)
    rows, bundled = [], {}
    for name in names:
        position, from_table = major_bodies.emitted_km(name, now, observer[None, :])
        rows.append(position[0])
        bundled[name] = bool(from_table[0])
    vectors = np.array(rows) - observer
    if moons:
        planets = np.array([vectors[list(names).index(item.parent)] for item in moons])
        days = np.full(len(moons), float(now[0]))
        vectors = np.vstack([vectors, satellites.emitted_offsets(tuple(moons), planets, days)])
    coords = SkyCoord(CartesianRepresentation((vectors + observer).T * u.km), frame="icrs")
    if location is None:
        return vectors, coords.transform_to(GCRS(obstime=when)), bundled
    frame = AltAz(obstime=when, location=location, pressure=0 * u.hPa)
    return vectors, coords.transform_to(frame), bundled


def apparent_track(name: str, site: Observatory, moments: Time) -> SkyCoord:
    """Apparent AltAz of the Sun, the Moon or a planet at each of ``moments`` (one site).

    Every sample gets its own light-time-corrected position; call inside
    :func:`offline_astrometry`.
    """
    location = _location(site)
    times = moments if moments.shape else moments.reshape((1,))
    observer = spacecraft.observer_track_km(times, location)
    position, _ = major_bodies.emitted_km(name, spacecraft.tdb_days(times), observer)
    coords = SkyCoord(CartesianRepresentation(position.T * u.km), frame="icrs")
    return coords.transform_to(AltAz(obstime=times, location=location, pressure=0 * u.hPa))


def _source(name: str, bundled: bool) -> str:
    return major_bodies.source_text(name, bundled)


def _emission_days(when: Time, distance_km: float) -> float:
    return float(spacecraft.tdb_days(when)[0]) - distance_km / spacecraft.LIGHT_KM_S / 86400.0


def _discs(
    names: Sequence[str], vectors: NDArray[np.float64], when: Time
) -> dict[str, DiscGeometry]:
    """Disc geometry of the Moon and planets among ``names`` (rows of ``vectors``; Sun first)."""
    sun = vectors[list(names).index("Sun")]
    result = {}
    for row, name in enumerate(names):
        if name == "Sun" or _natural(name) is None:
            continue
        distance = float(np.linalg.norm(vectors[row]))
        result[name] = disc_geometry(name, vectors[row], sun, _emission_days(when, distance))
    return result


def _directions(horizontal: SkyCoord) -> SkyCoord:
    """Distance-free ICRS directions reproducing the apparent Alt/Az (star-like treatment)."""
    unit = SkyCoord(alt=horizontal.alt, az=horizontal.az, frame=horizontal.frame)
    return unit.icrs


def _angle_deg(a: NDArray[np.float64], b: NDArray[np.float64]) -> float:
    cross = np.linalg.norm(np.cross(a, b))
    return float(np.degrees(np.arctan2(cross, np.dot(a, b))))


def _bright_limb_deg(ra_deg: float, dec_deg: float, sun_ra_deg: float, sun_dec_deg: float) -> float:
    """Position angle of the bright limb midpoint (Meeus, Astronomical Algorithms, eq. 48.5)."""
    ra, dec = np.radians(ra_deg), np.radians(dec_deg)
    sun_ra, sun_dec = np.radians(sun_ra_deg), np.radians(sun_dec_deg)
    chi = np.arctan2(
        np.cos(sun_dec) * np.sin(sun_ra - ra),
        np.sin(sun_dec) * np.cos(dec) - np.cos(sun_dec) * np.sin(dec) * np.cos(sun_ra - ra),
    )
    return float(np.degrees(chi) % 360.0)


def _positions(names: Sequence[str], site: Observatory, when: datetime) -> tuple[BodyPosition, ...]:
    _require_aware(when)
    names = [_canonical(name) for name in names]
    moons = tuple(item for name in names if (item := satellites.find(name)) is not None)
    craft = tuple(
        spacecraft.find(name) for name in names if _natural(name) is None and not _is_moon(name)
    )
    natural = [name for name in names if _natural(name)]
    query = list(dict.fromkeys(["Sun", *natural, *(item.parent for item in moons)]))
    moment = Time(when)
    with offline_astrometry():
        vectors, horizontal, bundled = _apparent(query, site, moment, moons)
        directions = _directions(horizontal)
        probes = {item.name: item for item in _spacecraft_states(craft, site, when)}
    ra, dec = directions.ra.deg, directions.dec.deg
    sun = query.index("Sun")
    discs = _discs(query, vectors[: len(query)], moment)
    rows = {name: i for i, name in enumerate(query)}
    rows.update({item.name: len(query) + k for k, item in enumerate(moons)})
    result = []
    for name in names:
        if name in probes:
            state = probes[name]
            result.append(
                BodyPosition(
                    name=name,
                    kind=spacecraft.KIND,
                    ra_deg=state.ra_deg,
                    dec_deg=state.dec_deg,
                    altitude_deg=state.altitude_deg,
                    azimuth_deg=state.azimuth_deg,
                    distance_km=state.distance_km,
                    angular_diameter_arcsec=0.0,
                    illuminated_fraction=None,
                    phase_angle_deg=None,
                    elongation_deg=_angle_deg(state.vector_km, vectors[sun]),
                    bright_limb_angle_deg=None,
                    light_time_s=state.light_time_s,
                )
            )
            continue
        i = rows[name]
        moon = satellites.find(name) if _natural(name) is None else None
        distance_km = float(np.linalg.norm(vectors[i]))
        radius = moon.radius_km if moon is not None else EQUATORIAL_RADIUS_KM[name]
        diameter = 2 * np.degrees(np.arcsin(min(1.0, radius / distance_km)))
        fraction = phase = elongation = limb = None
        if name != "Sun":
            phase = _angle_deg(vectors[sun] - vectors[i], -vectors[i])
            elongation = _angle_deg(vectors[i], vectors[sun])
            fraction = (1 + np.cos(np.radians(phase))) / 2
            limb = _bright_limb_deg(ra[i], dec[i], ra[sun], dec[sun])
        view = magnitude = None
        if moon is not None:
            planet = vectors[rows[moon.parent]]
            view = satellite_view(discs[moon.parent], vectors[i] - planet)
            magnitude = moon.magnitude(
                float(np.linalg.norm(vectors[i] - vectors[sun])), distance_km
            )
            source = (
                f"{moon.parent}: {_source(moon.parent, bundled[moon.parent])}; offset: JPL "
                f"Horizons {moon.horizons_name} ({moon.source})"
            )
        else:
            source = _source(name, bundled[name])
        result.append(
            BodyPosition(
                name=name,
                kind=satellites.KIND if moon is not None else _kind(name),
                ra_deg=float(ra[i]) % 360.0,
                dec_deg=float(dec[i]),
                altitude_deg=float(horizontal.alt.deg[i]),
                azimuth_deg=float(horizontal.az.deg[i]) % 360.0,
                distance_km=distance_km,
                angular_diameter_arcsec=float(diameter * 3600.0),
                illuminated_fraction=None if fraction is None else float(fraction),
                phase_angle_deg=phase,
                elongation_deg=elongation,
                bright_limb_angle_deg=limb,
                disc=discs.get(name),
                parent=None if moon is None else moon.parent,
                view=view,
                magnitude=magnitude,
                source=source,
            )
        )
    return tuple(result)


def _is_moon(name: str) -> bool:
    return satellites.find(name) is not None


@dataclass(frozen=True, slots=True, eq=False)
class _ProbeState:
    name: str
    ra_deg: float
    dec_deg: float
    altitude_deg: float
    azimuth_deg: float
    distance_km: float
    light_time_s: float
    vector_km: NDArray[np.float64]  # observer-centred, ICRS axes


def _spacecraft_states(
    craft: Sequence[spacecraft.Trajectory], site: Observatory, when: datetime
) -> list[_ProbeState]:
    """Light-time-corrected apparent topocentric states (call inside offline_astrometry)."""
    if not craft:
        return []
    moment, location = Time(when), _location(site)
    observer = spacecraft.observer_barycentric_km(moment, location)
    xyz, light = spacecraft.emitted_positions(tuple(craft), moment, observer)
    coords = SkyCoord(CartesianRepresentation(xyz.T * u.km), frame="icrs")
    horizontal = coords.transform_to(AltAz(obstime=moment, location=location, pressure=0 * u.hPa))
    directions = _directions(horizontal)
    relative = xyz - observer
    return [
        _ProbeState(
            item.name,
            float(directions.ra.deg[row]) % 360.0,
            float(directions.dec.deg[row]),
            float(horizontal.alt.deg[row]),
            float(horizontal.az.deg[row]) % 360.0,
            float(np.linalg.norm(relative[row])),
            float(light[row]),
            relative[row],
        )
        for row, item in enumerate(craft)
    ]


def available_spacecraft(when: datetime) -> tuple[spacecraft.Trajectory, ...]:
    """Bundled probes whose trajectory covers ``when`` (and the light-time before it)."""
    _require_aware(when)
    days = float(spacecraft.tdb_days(Time(when))[0])
    margin = 2.0  # days: more than any bundled probe's light time
    return tuple(
        item
        for item in spacecraft.spacecraft_data().trajectories
        if item.covers(days) and item.covers(days - margin)
    )


def available_satellites(when: datetime) -> tuple[satellites.Satellite, ...]:
    """Bundled planetary moons whose table covers ``when`` (and the light time before it)."""
    _require_aware(when)
    days = float(spacecraft.tdb_days(Time(when))[0])
    margin = 0.25  # days: more than Neptune's light time
    return tuple(
        item
        for item in satellites.satellite_data().satellites
        if item.covers(days) and item.covers(days - margin)
    )


def spacecraft_bodies(site: Observatory, when: datetime) -> tuple[BodyPosition, ...]:
    """Bundled probes covered at ``when``, as seen from ``site`` (bundled data order)."""
    return _positions([item.name for item in available_spacecraft(when)], site, when)


def bodies(site: Observatory, when: datetime) -> tuple[BodyPosition, ...]:
    """Sun, Moon and planets (in :data:`BODY_NAMES` order) as seen from ``site`` at ``when``."""
    return _positions(BODY_NAMES, site, when)


def solar_system(site: Observatory, when: datetime) -> tuple[BodyPosition, ...]:
    """:func:`bodies`, then the planetary moons and the spacecraft covered at ``when``."""
    return _positions(
        [
            *BODY_NAMES,
            *(item.name for item in available_satellites(when)),
            *(item.name for item in available_spacecraft(when)),
        ],
        site,
        when,
    )


def body_position(name: str, site: Observatory, when: datetime) -> BodyPosition:
    """One body's apparent topocentric state (case-insensitive name)."""
    return _positions((name,), site, when)[0]


def body_target(name: str, site: Observatory, when: datetime) -> Target:
    """ICRS-axes topocentric direction of a body at ``when`` for charting or slewing.

    For hardware, pass the mount's reported site and the actual current UTC.
    """
    _require_aware(when)
    canonical = _canonical(name)
    if _natural(canonical) is None:  # planetary moon or spacecraft
        position = body_position(canonical, site, when)
        return _target(canonical, position.ra_deg, position.dec_deg)
    with offline_astrometry():
        _, horizontal, _ = _apparent((canonical,), site, Time(when))
        direction = _directions(horizontal)
    return _target(canonical, float(direction.ra.deg[0]), float(direction.dec.deg[0]))


EARTH_EQUATORIAL_RADIUS_KM = 6378.137  # WGS84


@dataclass(frozen=True, slots=True)
class BodyDirection:
    """Star-like ICRS direction of a body for comparison with an image's celestial WCS."""

    name: str
    kind: str
    ra_deg: float
    dec_deg: float
    distance_km: float  # from the site, or from the geocentre when ``topocentric`` is False
    topocentric: bool
    status: str | None = None  # planetary moons: "transit", "occulted" or "eclipsed"
    parent: str | None = None

    @property
    def parallax_bound_arcsec(self) -> float:
        """Largest topocentric shift a geocentric direction may omit (0 when topocentric)."""
        if self.topocentric:
            return 0.0
        ratio = min(1.0, EARTH_EQUATORIAL_RADIUS_KM / self.distance_km)
        return float(np.degrees(np.arcsin(ratio)) * 3600.0)


def body_directions(site: Observatory | None, when: datetime) -> tuple[BodyDirection, ...]:
    """Every natural body and covered spacecraft at ``when``, as stars would be catalogued.

    With a site the directions are topocentric (:func:`solar_system`). Without one they are
    geocentric: apparent GCRS positions re-expressed as ICRS star-like directions, each with
    :attr:`BodyDirection.parallax_bound_arcsec` stating what a real site could shift.
    """
    _require_aware(when)
    if site is not None:
        return tuple(
            BodyDirection(
                b.name, b.kind, b.ra_deg, b.dec_deg, b.distance_km, True,
                None if b.view is None else b.view.status, b.parent,
            )
            for b in solar_system(site, when)
        )  # fmt: skip
    moment = Time(when)
    craft = available_spacecraft(when)
    moons = available_satellites(when)
    with offline_astrometry():
        vectors, natural, _ = _apparent(BODY_NAMES, None, moment, moons)
        discs = _discs(BODY_NAMES, vectors[: len(BODY_NAMES)], moment)
        status = {
            item.name: satellite_view(
                discs[item.parent],
                vectors[len(BODY_NAMES) + k] - vectors[BODY_NAMES.index(item.parent)],
            ).status
            for k, item in enumerate(moons)
        }
        geocentre = spacecraft.observer_barycentric_km(moment, None)
        xyz, _ = spacecraft.emitted_positions(craft, moment, geocentre)
        probes = SkyCoord(CartesianRepresentation(xyz.T * u.km), frame="icrs").transform_to(
            GCRS(obstime=moment)
        )
        rows = [*(natural[i] for i in range(len(natural))), *(probes[i] for i in range(len(craft)))]
        names = [*BODY_NAMES, *(item.name for item in moons), *(item.name for item in craft)]
        parents = {item.name: item.parent for item in moons}
        result = []
        for name, coord in zip(names, rows, strict=True):
            unit = SkyCoord(
                coord.frame.realize_frame(coord.represent_as(UnitSphericalRepresentation))
            )
            icrs = unit.icrs
            result.append(
                BodyDirection(
                    name,
                    _kind(name)
                    if _natural(name)
                    else satellites.KIND
                    if name in parents
                    else spacecraft.KIND,
                    float(icrs.ra.deg) % 360.0,
                    float(icrs.dec.deg),
                    float(coord.distance.to_value(u.km)),
                    False,
                    status.get(name),
                    parents.get(name),
                )
            )
    return tuple(result)


def _target(name: str, ra_deg: float, dec_deg: float) -> Target:
    return Target(name, ((ra_deg % 360.0) / 15.0) % 24.0, dec_deg)


def _altitudes_at(name: str, site: Observatory, seconds: NDArray[np.float64]) -> NDArray:
    """Geometric topocentric altitudes (degrees) at POSIX UTC seconds."""
    if seconds.size == 0:
        return np.empty(0, dtype=np.float64)
    when = Time(seconds.ravel(), format="unix", scale="utc")
    with offline_astrometry():
        horizontal = apparent_track(name, site, when)
    return np.asarray(horizontal.alt.deg, dtype=np.float64).reshape(seconds.shape)


def spacecraft_altitudes(
    name: str, site: Observatory, times: Sequence[datetime]
) -> NDArray[np.float64]:
    """Geometric topocentric altitudes (degrees) of a bundled probe at each aware datetime.

    Every sample gets its own light-time-corrected position, so fast Earth flybys are followed.
    Raises :class:`~aio_astro.sky.spacecraft.SpacecraftCoverageError` outside the data span.
    """
    item = spacecraft.find(name)
    if item is None:
        raise ValueError(f"Unknown spacecraft {name!r}")
    seconds = _seconds(times)
    if seconds.size == 0:
        return np.empty(0, dtype=np.float64)
    moments = Time(seconds, format="unix", scale="utc")
    location = _location(site)
    with offline_astrometry():
        observer = spacecraft.observer_track_km(moments, location)
        xyz, _ = spacecraft.emitted_track(item, moments, observer)
        coords = SkyCoord(CartesianRepresentation(xyz.T * u.km), frame="icrs")
        horizontal = coords.transform_to(
            AltAz(obstime=moments, location=location, pressure=0 * u.hPa)
        )
    return np.asarray(horizontal.alt.deg, dtype=np.float64)


def satellite_altitudes(
    name: str, site: Observatory, times: Sequence[datetime]
) -> NDArray[np.float64]:
    """Geometric topocentric altitudes (degrees) of a planetary moon at each aware datetime.

    Raises :class:`~aio_astro.sky.satellites.SatelliteCoverageError` outside the data span.
    """
    item = satellites.find(name)
    if item is None:
        raise ValueError(f"Unknown planetary moon {name!r}")
    seconds = _seconds(times)
    if seconds.size == 0:
        return np.empty(0, dtype=np.float64)
    moments = Time(seconds, format="unix", scale="utc")
    location = _location(site)
    with offline_astrometry():
        observer = spacecraft.observer_track_km(moments, location)
        days = spacecraft.tdb_days(moments)
        planet, _ = major_bodies.emitted_km(item.parent, days, observer)
        moon = satellites.emitted_track(item, planet - observer, days)
        coords = SkyCoord(CartesianRepresentation((moon + observer).T * u.km), frame="icrs")
        horizontal = coords.transform_to(
            AltAz(obstime=moments, location=location, pressure=0 * u.hPa)
        )
    return np.asarray(horizontal.alt.deg, dtype=np.float64)


def sun_altitudes(site: Observatory, times: Sequence[datetime]) -> NDArray[np.float64]:
    """Geometric solar altitudes in degrees at aware datetimes."""
    return _altitudes_at("Sun", site, _seconds(times))


def moon_altitudes(site: Observatory, times: Sequence[datetime]) -> NDArray[np.float64]:
    """Geometric topocentric lunar altitudes in degrees at aware datetimes."""
    return _altitudes_at("Moon", site, _seconds(times))


def _seconds(times: Sequence[datetime]) -> NDArray[np.float64]:
    for when in times:
        _require_aware(when)
    return np.array([when.timestamp() for when in times], dtype=np.float64)


def moon_illumination(site: Observatory, when: datetime) -> float:
    """Illuminated fraction of the Moon's disc at ``when`` (0 new … 1 full)."""
    fraction = body_position("Moon", site, when).illuminated_fraction
    assert fraction is not None
    return fraction


def tonight(now: datetime, tz: ZoneInfo) -> date:
    """Local date whose evening owns the current or next night (before local noon: yesterday)."""
    _require_aware(now)
    local = now.astimezone(tz)
    return local.date() - timedelta(days=1) if local.hour < 12 else local.date()


AltitudeFunction = Callable[[NDArray[np.float64]], NDArray[np.float64]]


def _refine(
    altitude: AltitudeFunction,
    lo: NDArray[np.float64],
    hi: NDArray[np.float64],
    f_lo: NDArray[np.float64],
    f_hi: NDArray[np.float64],
    level: float,
) -> NDArray[np.float64]:
    """Vectorised bisection of bracketed crossings to ≤ 30 s, then linear interpolation."""
    lo, hi = lo.astype(np.float64).copy(), hi.astype(np.float64).copy()
    f_lo, f_hi = f_lo - level, f_hi - level
    while lo.size and float(np.max(hi - lo)) > EVENT_TOLERANCE_S:
        mid = (lo + hi) / 2
        f_mid = altitude(mid) - level
        left = np.sign(f_mid) == np.sign(f_lo)
        lo, f_lo = np.where(left, mid, lo), np.where(left, f_mid, f_lo)
        hi, f_hi = np.where(left, hi, mid), np.where(left, f_hi, f_mid)
    with np.errstate(invalid="ignore", divide="ignore"):
        weight = np.where(f_hi != f_lo, f_lo / (f_lo - f_hi), 0.5)
    return lo + np.clip(weight, 0.0, 1.0) * (hi - lo)


def _datetime(seconds: float) -> datetime:
    return datetime.fromtimestamp(float(seconds), UTC)


@dataclass(frozen=True, slots=True)
class _Segment:
    start: datetime | None  # None when the segment began before the sampled span
    end: datetime | None
    span_start: datetime  # clipped to the sampled span
    span_end: datetime


def _dark_segments(
    seconds: NDArray[np.float64],
    values: NDArray[np.float64],
    levels: Sequence[float],
    altitude: AltitudeFunction,
) -> dict[float, _Segment | None]:
    """For each level, the below-level run containing the lowest sample, with refined ends."""
    lowest = int(np.argmin(values))
    brackets: list[tuple[float, int, int]] = []
    runs: dict[float, tuple[int, int] | None] = {}
    for level in levels:
        below = values < level
        if not below[lowest]:
            runs[level] = None
            continue
        first, last = lowest, lowest
        while first > 0 and below[first - 1]:
            first -= 1
        while last < values.size - 1 and below[last + 1]:
            last += 1
        runs[level] = (first, last)
        if first > 0:
            brackets.append((level, first - 1, first))
        if last < values.size - 1:
            brackets.append((level, last, last + 1))
    refined: dict[tuple[float, int], datetime] = {}
    for level in dict.fromkeys(item[0] for item in brackets):
        pairs = [(i, j) for lvl, i, j in brackets if lvl == level]
        lo_i = np.array([i for i, _ in pairs])
        hi_i = np.array([j for _, j in pairs])
        times = _refine(altitude, seconds[lo_i], seconds[hi_i], values[lo_i], values[hi_i], level)
        for i, when in zip(lo_i, times, strict=True):
            refined[(level, int(i))] = _datetime(when)
    result: dict[float, _Segment | None] = {}
    for level, run in runs.items():
        if run is None:
            result[level] = None
            continue
        first, last = run
        start = refined.get((level, first - 1)) if first > 0 else None
        end = refined.get((level, last)) if last < values.size - 1 else None
        result[level] = _Segment(
            start,
            end,
            start or _datetime(seconds[0]),
            end or _datetime(seconds[-1]),
        )
    return result


def _moon_events(
    seconds: NDArray[np.float64],
    values: NDArray[np.float64],
    begin: datetime,
    finish: datetime,
    altitude: AltitudeFunction,
) -> tuple[datetime | None, datetime | None]:
    """First moonrise and moonset inside [begin, finish]."""
    level = MOONRISE_ALTITUDE_DEG
    above = values >= level
    change = np.flatnonzero(above[1:] != above[:-1])
    if change.size == 0:
        return None, None
    lo, hi = seconds[change], seconds[change + 1]
    inside = (hi >= begin.timestamp()) & (lo <= finish.timestamp())
    change, lo, hi = change[inside], lo[inside], hi[inside]
    times = _refine(altitude, lo, hi, values[change], values[change + 1], level)
    rise = set_ = None
    for index, when in zip(change, times, strict=True):
        moment = _datetime(when)
        if not begin <= moment <= finish:
            continue
        if above[index + 1] and rise is None:
            rise = moment
        elif not above[index + 1] and set_ is None:
            set_ = moment
    return rise, set_


def solar_noon(day: date, longitude_deg: float) -> datetime:
    """UTC instant of local mean solar noon on ``day`` at ``longitude_deg`` (east positive).

    The night's sampled span starts here, from the site itself, so a display zone far from
    the site's solar time cannot cut the night in two.
    """
    return datetime.combine(day, time(12), tzinfo=UTC) - timedelta(hours=longitude_deg / 15.0)


def zone_offset_mismatch_hours(site: Observatory, tz: ZoneInfo, when: datetime) -> float:
    """Hours by which ``tz``'s UTC offset at ``when`` differs from the site's mean solar time."""
    offset = when.astimezone(tz).utcoffset()
    hours = 0.0 if offset is None else offset.total_seconds() / 3600.0
    return (hours - site.longitude / 15.0 + 12.0) % 24.0 - 12.0


def _zone_name(tz: ZoneInfo) -> str:
    return getattr(tz, "key", None) or str(tz)


def _darkness_reached(minimum_deg: float) -> Darkness | None:
    for level in (Darkness.ASTRONOMICAL, Darkness.NAUTICAL, Darkness.CIVIL):
        if minimum_deg < level.sun_altitude_deg:
            return level
    return None


def _window_level(requested: Darkness, achieved: Darkness | None) -> Darkness | None:
    if achieved is None:
        return None
    return requested if achieved.sun_altitude_deg <= requested.sun_altitude_deg else achieved


def night_for(
    site: Observatory,
    evening_date: date,
    tz: ZoneInfo,
    requested: Darkness = Darkness.ASTRONOMICAL,
) -> Night:
    """Twilight, darkness window and Moon events for the night starting on ``evening_date``.

    Samples run every 5 minutes for 24 h from the site's local mean solar noon on
    ``evening_date`` (from its longitude, not from ``tz``, which only labels the night). Events
    are the edges of the below-threshold run containing the darkest sample, located by
    bisection to ≤ 30 s and linear interpolation. Events outside the sampled span are ``None``
    (polar day/night); the dark window is then clipped to the span.
    """
    requested = Darkness(requested)
    start = solar_noon(evening_date, site.longitude)
    end = start + timedelta(days=1)
    count = int((end - start) // SAMPLE_STEP)
    samples = [start + index * SAMPLE_STEP for index in range(count + 1)]
    if samples[-1] < end:
        samples.append(end)
    seconds = np.array([when.timestamp() for when in samples], dtype=np.float64)

    def sun(values: NDArray[np.float64]) -> NDArray[np.float64]:
        return _altitudes_at("Sun", site, values)

    def moon(values: NDArray[np.float64]) -> NDArray[np.float64]:
        return _altitudes_at("Moon", site, values)

    sun_alt, moon_alt = sun(seconds), moon(seconds)
    achieved = _darkness_reached(float(np.min(sun_alt)))
    levels = [SUNRISE_ALTITUDE_DEG, *(level.sun_altitude_deg for level in Darkness)]
    segments = _dark_segments(seconds, sun_alt, levels, sun)

    def edge(level: float, attribute: str) -> datetime | None:
        segment = segments[level]
        return None if segment is None else getattr(segment, attribute)

    night_level = _window_level(requested, achieved)
    window = None if night_level is None else segments[night_level.sun_altitude_deg]
    dark_start = None if window is None else window.span_start
    dark_end = None if window is None else window.span_end
    if dark_start is not None and dark_end is not None:
        reference = dark_start + (dark_end - dark_start) / 2
    else:
        reference = start + timedelta(hours=12)  # local mean solar midnight
    sunset, sunrise = edge(SUNRISE_ALTITUDE_DEG, "start"), edge(SUNRISE_ALTITUDE_DEG, "end")
    begin = max(samples[0], sunset - MOON_EVENT_MARGIN) if sunset else samples[0]
    finish = min(samples[-1], sunrise + MOON_EVENT_MARGIN) if sunrise else samples[-1]
    moonrise, moonset = _moon_events(seconds, moon_alt, begin, finish, moon)
    return Night(
        evening_date=evening_date,
        timezone=_zone_name(tz),
        sunset=sunset,
        sunrise=sunrise,
        civil_dusk=edge(_DARKNESS_LIMITS_DEG[Darkness.CIVIL], "start"),
        nautical_dusk=edge(_DARKNESS_LIMITS_DEG[Darkness.NAUTICAL], "start"),
        astronomical_dusk=edge(_DARKNESS_LIMITS_DEG[Darkness.ASTRONOMICAL], "start"),
        astronomical_dawn=edge(_DARKNESS_LIMITS_DEG[Darkness.ASTRONOMICAL], "end"),
        nautical_dawn=edge(_DARKNESS_LIMITS_DEG[Darkness.NAUTICAL], "end"),
        civil_dawn=edge(_DARKNESS_LIMITS_DEG[Darkness.CIVIL], "end"),
        requested=requested,
        achieved=achieved,
        dark_start=dark_start,
        dark_end=dark_end,
        moon_illumination=moon_illumination(site, reference),
        moonrise=moonrise,
        moonset=moonset,
        samples=tuple(samples),
        sun_altitude_deg=sun_alt,
        moon_altitude_deg=moon_alt,
    )
