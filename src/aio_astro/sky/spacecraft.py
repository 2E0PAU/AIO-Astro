"""Bundled deep-space probe trajectories (JPL Horizons) and their observed positions.

``data/spacecraft.json.gz`` holds, for each probe, geometric geocentric ICRF state vectors in
TDB from NASA/JPL Horizons, thinned by ``scripts/build_spacecraft_data.py`` to the nodes a
cubic Hermite interpolant (:func:`hermite`) needs. The build checks every fetched Horizons
state that is not a node and records the largest interpolation error, as seen from Earth, in
the data; no state is extrapolated beyond the fetched span.

Observed positions apply light time (the probe's position when the light left it) for an
observer at the site, or at the geocentre when no site is known. The probe's barycentric
position is its Horizons geocentric vector plus Astropy's own ``builtin`` Earth position at the
emission time. Astropy's ICRS→AltAz (or →GCRS) transform subtracts that same Earth model, so
its few-km error cancels (to metres over a light time) and Earth flybys stay exact; the
transform adds parallax and aberration as for any nearby body. Brightness is not modelled:
Horizons gives no magnitude for these probes and most are far beyond reach of any telescope.

Earth orbiters (Hubble, the ISS, …) are not included: they need frequently refreshed orbital
elements, not a bundled multi-year table.
"""

import gzip
import json
import warnings
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from importlib.resources import files

import numpy as np
from astropy import units as u
from astropy.coordinates import EarthLocation, get_body_barycentric
from astropy.time import Time
from erfa import ErfaWarning
from numpy.typing import ArrayLike, NDArray

DATA_FILE = "spacecraft.json.gz"
DATA_FORMAT = 1
J2000_JD = 2451545.0
SECONDS_PER_DAY = 86400.0
LIGHT_KM_S = 299792.458
LIGHT_TIME_ITERATIONS = 3
KIND = "Spacecraft"


class SpacecraftCoverageError(ValueError):
    """The requested instant is outside a probe's bundled trajectory."""


def hermite(
    node_days: ArrayLike, position_km: ArrayLike, velocity_km_s: ArrayLike, days: ArrayLike
) -> NDArray[np.float64]:
    """Cubic Hermite positions (M, 3) km at ``days`` from nodes (days, km, km/s).

    ``node_days`` must be strictly increasing and every query inside ``[first, last]``.
    """
    t = np.asarray(node_days, dtype=np.float64)
    p = np.asarray(position_km, dtype=np.float64)
    v = np.asarray(velocity_km_s, dtype=np.float64)
    query = np.atleast_1d(np.asarray(days, dtype=np.float64))
    if query.size and (query.min() < t[0] or query.max() > t[-1]):
        raise ValueError("Hermite query outside the node span")
    i = np.clip(np.searchsorted(t, query, side="right") - 1, 0, t.size - 2)
    span_days = t[i + 1] - t[i]
    s = ((query - t[i]) / span_days)[:, None]
    h = (span_days * SECONDS_PER_DAY)[:, None]
    s2, s3 = s * s, s * s * s
    return (
        (2 * s3 - 3 * s2 + 1) * p[i]
        + (s3 - 2 * s2 + s) * h * v[i]
        + (-2 * s3 + 3 * s2) * p[i + 1]
        + (s3 - s2) * h * v[i + 1]
    )


def tdb_days(when: Time) -> NDArray[np.float64]:
    """TDB days since J2000.0 (JD 2451545.0 TDB), keeping both Julian-date parts' precision."""
    tdb = when.tdb
    return np.atleast_1d((tdb.jd1 - J2000_JD) + tdb.jd2).astype(np.float64)


def earth_barycentric_km(days: ArrayLike) -> NDArray[np.float64]:
    """Astropy ``builtin`` (ERFA epv00) barycentric Earth (M, 3) km at TDB ``days``."""
    query = np.atleast_1d(np.asarray(days, dtype=np.float64))
    when = Time(J2000_JD, query, format="jd", scale="tdb")
    earth = get_body_barycentric("earth", when, ephemeris="builtin").xyz.to_value(u.km)
    return np.asarray(earth, dtype=np.float64).reshape(3, -1).T


def _utc(days: float) -> datetime:
    """UTC of a TDB day; data ends far ahead have no leap-second table (ERFA "dubious year")."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ErfaWarning)
        when = Time(J2000_JD + days, format="jd", scale="tdb").utc
        return when.to_datetime(timezone=UTC)


@dataclass(frozen=True, slots=True, eq=False)
class Trajectory:
    """One probe's thinned Horizons state vectors (ICRF, geocentric, TDB)."""

    name: str
    aliases: tuple[str, ...]
    description: str
    horizons_id: str
    horizons_name: str
    source: str  # Horizons trajectory source label, e.g. "Voyager_1_ST+refit2022_m"
    days: NDArray[np.float64]  # (N,) TDB days since J2000.0
    position_km: NDArray[np.float64]  # (N, 3)
    velocity_km_s: NDArray[np.float64]  # (N, 3)
    max_error_km: float  # largest interpolation error found against Horizons
    max_error_arcsec: float  # the same, as seen from the geocentre

    @property
    def start(self) -> datetime:
        return _utc(float(self.days[0]))

    @property
    def end(self) -> datetime:
        return _utc(float(self.days[-1]))

    def covers(self, days: ArrayLike) -> bool:
        query = np.asarray(days, dtype=np.float64)
        return bool(np.all((query >= self.days[0]) & (query <= self.days[-1])))

    def position(self, days: ArrayLike) -> NDArray[np.float64]:
        """Geometric geocentric positions (M, 3) km at TDB ``days``; raises outside coverage."""
        if not self.covers(days):
            raise SpacecraftCoverageError(self.coverage_text())
        return hermite(self.days, self.position_km, self.velocity_km_s, days)

    def barycentric(self, days: ArrayLike) -> NDArray[np.float64]:
        """Barycentric positions (M, 3) km: geocentric state plus Astropy's builtin Earth."""
        query = np.atleast_1d(np.asarray(days, dtype=np.float64))
        return self.position(query) + earth_barycentric_km(query)

    def coverage_text(self) -> str:
        data = spacecraft_data()
        return (
            f"{self.name} trajectory data covers {self.start:%Y-%m-%d} to {self.end:%Y-%m-%d} "
            f"UTC (JPL Horizons, fetched {data.fetched}); rebuild the bundled spacecraft data "
            "for other dates"
        )

    def matches(self, name: str) -> bool:
        key = name.strip().casefold()
        return key == self.name.casefold() or key in (alias.casefold() for alias in self.aliases)


@dataclass(frozen=True, slots=True, eq=False)
class SpacecraftData:
    fetched: str  # ISO date the Horizons states were retrieved
    tolerance_arcsec: float
    trajectories: tuple[Trajectory, ...]


def _read_only(values, shape=None) -> NDArray[np.float64]:
    array = np.array(values, dtype=np.float64)
    if shape is not None:
        array = array.reshape(shape)
    array.flags.writeable = False
    return array


def parse(raw: dict) -> SpacecraftData:
    """Validate and convert the bundled JSON document."""
    if raw.get("format") != DATA_FORMAT or raw.get("centre") != "geocentre":
        raise ValueError(f"Unsupported spacecraft data format {raw.get('format')!r}")
    trajectories = []
    for item in raw["spacecraft"]:
        days = _read_only(item["t"])
        position = _read_only(item["p"], (-1, 3))
        velocity = _read_only(item["v"], (-1, 3))
        if days.size < 2 or position.shape != (days.size, 3) or velocity.shape != position.shape:
            raise ValueError(f"Malformed trajectory for {item.get('name')!r}")
        if not np.all(np.diff(days) > 0) or not np.all(np.isfinite(position)):
            raise ValueError(f"Trajectory nodes for {item['name']!r} are not usable")
        trajectories.append(
            Trajectory(
                name=item["name"],
                aliases=tuple(item.get("aliases", ())),
                description=item["description"],
                horizons_id=item["horizons_id"],
                horizons_name=item["horizons_name"],
                source=item["source"],
                days=days,
                position_km=position,
                velocity_km_s=velocity,
                max_error_km=float(item["max_error_km"]),
                max_error_arcsec=float(item["max_error_arcsec"]),
            )
        )
    names = [item.name.casefold() for item in trajectories]
    if len(set(names)) != len(names):
        raise ValueError("Duplicate spacecraft names in bundled data")
    return SpacecraftData(raw["fetched"], float(raw["tolerance_arcsec"]), tuple(trajectories))


@cache
def spacecraft_data() -> SpacecraftData:
    """The bundled trajectories (loaded once)."""
    with gzip.open(files("aio_astro.data").joinpath(DATA_FILE).open("rb")) as stream:
        return parse(json.load(stream))


def spacecraft_names() -> tuple[str, ...]:
    return tuple(item.name for item in spacecraft_data().trajectories)


def find(name: str) -> Trajectory | None:
    """Trajectory by name or alias (case-insensitive)."""
    return next((item for item in spacecraft_data().trajectories if item.matches(name)), None)


def canonical(name: str) -> str | None:
    found = find(name)
    return None if found is None else found.name


def observer_track_km(when: Time, location: EarthLocation | None) -> NDArray[np.float64]:
    """Barycentric ICRS positions (N, 3) km of the site (or geocentre) at each of ``when``."""
    moments = when if when.shape else when.reshape((1,))
    earth = get_body_barycentric("earth", moments, ephemeris="builtin").xyz.to_value(u.km)
    if location is not None:
        geocentric, _ = location.get_gcrs_posvel(moments)
        earth = earth + geocentric.xyz.to_value(u.km)
    return np.asarray(earth, dtype=np.float64).reshape(3, -1).T


def observer_barycentric_km(when: Time, location: EarthLocation | None) -> NDArray[np.float64]:
    """Barycentric ICRS position (3,) km of the site, or of the geocentre without a site."""
    return observer_track_km(when, location)[0]


def emitted_track(
    item: Trajectory, when: Time, observer_km: NDArray[np.float64]
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """One probe's light-time-corrected positions (N, 3) km and light times (N,) s.

    ``observer_km`` is (N, 3), one row per instant of ``when``. Raises
    :class:`SpacecraftCoverageError` if any emission time is outside the trajectory.
    """
    now = tdb_days(when)
    if not item.covers(now):
        raise SpacecraftCoverageError(item.coverage_text())
    delay = np.zeros(now.size)
    for _ in range(LIGHT_TIME_ITERATIONS):
        position = item.barycentric(now - delay / SECONDS_PER_DAY)
        delay = np.linalg.norm(position - observer_km, axis=1) / LIGHT_KM_S
    return position, delay


def emitted_positions(
    trajectories: tuple[Trajectory, ...], when: Time, observer_km: NDArray[np.float64]
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Light-time-corrected barycentric positions (N, 3) km and light times (N,) seconds.

    One instant, several probes. Raises :class:`SpacecraftCoverageError` when an emission
    time falls outside a trajectory.
    """
    count = len(trajectories)
    if count == 0:
        return np.empty((0, 3)), np.empty(0)
    now = float(tdb_days(when)[0])
    for item in trajectories:
        if not item.covers(now):
            raise SpacecraftCoverageError(item.coverage_text())
    observer = np.asarray(observer_km, dtype=np.float64).reshape(1, 3)
    delay = np.zeros(count)
    for _ in range(LIGHT_TIME_ITERATIONS):
        emitted = now - delay / SECONDS_PER_DAY
        geocentric = np.vstack(
            [item.position(day) for item, day in zip(trajectories, emitted, strict=True)]
        )
        position = geocentric + earth_barycentric_km(emitted)
        delay = np.linalg.norm(position - observer, axis=1) / LIGHT_KM_S
    return position, delay
