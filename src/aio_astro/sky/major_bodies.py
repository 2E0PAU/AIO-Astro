"""Bundled JPL Horizons positions of the Moon and the planets, with Astropy as the fallback.

Astropy's offline ``builtin`` ephemeris (VSOP-style ``plan94`` series and a truncated lunar
theory) is off by up to ~30″ for Jupiter and Saturn and several arcseconds for Mars, Uranus,
Neptune and the Moon in the 2020s. ``data/major_bodies.json.gz`` therefore holds NASA/JPL
Horizons positions for 2000–2050, fitted by ``scripts/build_major_body_data.py`` in the same
reference-circle-plus-Chebyshev form as the planetary moons (:func:`satellites.circle_series`)
and checked against every fetched state and an independent Horizons grid.

The planets are the body centres (not system barycentres) relative to the Solar-System
barycentre. Astropy's offline barycentric Earth is ~100 km from Horizons' (enough to move Mars
by 0.2″), and Astropy subtracts its own Earth when it forms the apparent position. So
:func:`emitted_km` shifts each planet by Astropy's Earth minus the bundled Horizons Earth at the
observation instant, and the planet–observer vector is pure Horizons. The Moon is stored
relative to the geocentre and added to Astropy's own Earth, which cancels the same way (the
design of :mod:`aio_astro.sky.spacecraft`). The Sun keeps Astropy's ``builtin`` position,
which is accurate to a few hundredths of an arcsecond. Outside the bundled span every body
falls back to Astropy's ``builtin`` ephemeris and :func:`source_text` says so.
"""

import gzip
import json
from dataclasses import dataclass
from functools import cache
from importlib.resources import files

import numpy as np
from astropy import units as u
from astropy.coordinates import get_body_barycentric
from astropy.time import Time
from numpy.typing import ArrayLike, NDArray

from aio_astro.sky.satellites import circle_series, parse_series
from aio_astro.sky.spacecraft import (
    J2000_JD,
    LIGHT_KM_S,
    LIGHT_TIME_ITERATIONS,
    SECONDS_PER_DAY,
    earth_barycentric_km,
)

DATA_FILE = "major_bodies.json.gz"
DATA_FORMAT = 1
BUILTIN_SOURCE = "Astropy built-in ephemeris (ERFA epv00/plan94 and its lunar series)"
_CENTRES = {"ssb", "geocentre"}


@dataclass(frozen=True, slots=True, eq=False)
class BodyTable:
    """One body's bundled Horizons positions (ICRF axes, TDB)."""

    name: str
    horizons_id: str
    horizons_name: str
    source: str  # Horizons ephemeris label, e.g. "DE441" or "jup365"
    centre: str  # "ssb" (barycentric) or "geocentre"
    start_days: float
    segment_days: float
    coefficients: NDArray[np.float64]
    frame: NDArray[np.float64]
    circle_km: float
    phase_rad: float
    rate_rad_per_day: float
    max_error_km: float
    max_error_arcsec: float

    @property
    def end_days(self) -> float:
        return self.start_days + self.segment_days * self.coefficients.shape[0]

    def covered(self, days: ArrayLike) -> NDArray[np.bool_]:
        query = np.atleast_1d(np.asarray(days, dtype=np.float64))
        return (query >= self.start_days) & (query <= self.end_days)

    def position_km(self, days: ArrayLike) -> NDArray[np.float64]:
        """Stored position (M, 3) km relative to :attr:`centre`; every day must be covered."""
        if not np.all(self.covered(days)):
            raise ValueError(f"{self.name}: outside the bundled span")
        return circle_series(
            self.coefficients, self.start_days, self.segment_days, self.frame, self.circle_km,
            self.phase_rad, self.rate_rad_per_day, days,
        )  # fmt: skip


@dataclass(frozen=True, slots=True, eq=False)
class MajorBodyData:
    fetched: str
    tolerance_arcsec: float
    tables: dict[str, BodyTable]

    @property
    def span_text(self) -> str:
        first = max(t.start_days for t in self.tables.values())
        last = min(t.end_days for t in self.tables.values())
        return f"{_tdb_date(first)} to {_tdb_date(last)}"


def _tdb_date(days: float) -> str:
    return Time(J2000_JD + days, format="jd", scale="tdb").iso[:10]


def parse(raw: dict) -> MajorBodyData:
    """Validate a bundled document; raise ``ValueError`` on anything unusable."""
    if raw.get("format") != DATA_FORMAT:
        raise ValueError("Unsupported major-body data format")
    tables: dict[str, BodyTable] = {}
    for item in raw["bodies"]:
        name = str(item["name"])
        if name in tables:
            raise ValueError(f"Duplicate body {name!r}")
        centre = str(item["centre"])
        if centre not in _CENTRES:
            raise ValueError(f"{name}: unsupported centre {centre!r}")
        tables[name] = BodyTable(
            name=name,
            horizons_id=str(item["horizons_id"]),
            horizons_name=str(item["horizons_name"]),
            source=str(item["source"]),
            centre=centre,
            **parse_series(name, item),
        )
    return MajorBodyData(str(raw["fetched"]), float(raw["tolerance_arcsec"]), tables)


@cache
def major_body_data() -> MajorBodyData:
    raw = (files("aio_astro.data") / DATA_FILE).read_bytes()
    return parse(json.loads(gzip.decompress(raw)))


def table(name: str) -> BodyTable | None:
    return major_body_data().tables.get(name)


def _builtin(name: str, days: NDArray[np.float64]) -> NDArray[np.float64]:
    when = Time(J2000_JD, days, format="jd", scale="tdb")
    xyz = get_body_barycentric(name.lower(), when, ephemeris="builtin").xyz.to_value(u.km)
    return np.asarray(xyz, dtype=np.float64).reshape(3, -1).T


def barycentric_km(name: str, days: ArrayLike) -> tuple[NDArray[np.float64], NDArray[np.bool_]]:
    """Barycentric ICRF positions (M, 3) km at TDB ``days`` and which came from Horizons.

    Call inside :func:`~aio_astro.sky.astrometry.offline_astrometry`.
    """
    query = np.atleast_1d(np.asarray(days, dtype=np.float64))
    item = table(name)
    bundled = np.zeros(query.size, dtype=bool) if item is None else item.covered(query)
    result = np.empty((query.size, 3))
    if bundled.any():
        assert item is not None
        position = item.position_km(query[bundled])
        if item.centre == "geocentre":
            position = position + earth_barycentric_km(query[bundled])
        result[bundled] = position
    if not bundled.all():
        result[~bundled] = _builtin(name, query[~bundled])
    return result, bundled


def emitted_km(
    name: str, days: ArrayLike, observer_km: ArrayLike
) -> tuple[NDArray[np.float64], NDArray[np.bool_]]:
    """Light-time-corrected barycentric positions (M, 3) km for observers at ``observer_km``.

    ``days`` (M,) are the observation TDB days and ``observer_km`` (M, 3) the observers'
    barycentric positions. Also returns which rows used the bundled Horizons table.
    """
    now = np.atleast_1d(np.asarray(days, dtype=np.float64))
    observer = np.asarray(observer_km, dtype=np.float64).reshape(-1, 3)
    delay = np.zeros(now.size)
    for _ in range(LIGHT_TIME_ITERATIONS):
        position, bundled = barycentric_km(name, now - delay / SECONDS_PER_DAY)
        delay = np.linalg.norm(position - observer, axis=1) / LIGHT_KM_S
    item = table(name)
    if item is not None and item.centre == "ssb" and bundled.any():
        position = position.copy()
        position[bundled] += _earth_correction(now[bundled])
    return position, bundled


def _earth_correction(days: NDArray[np.float64]) -> NDArray[np.float64]:
    """Astropy's builtin barycentric Earth minus Horizons' (M, 3) km, zero where uncovered."""
    earth = table("Earth")
    result = np.zeros((days.size, 3))
    if earth is None:
        return result
    inside = earth.covered(days)
    if inside.any():
        result[inside] = earth_barycentric_km(days[inside]) - earth.position_km(days[inside])
    return result


def source_text(name: str, bundled: bool) -> str:
    """Where a body's position came from, for the details card and logs."""
    item = table(name)
    if bundled and item is not None:
        data = major_body_data()
        return (
            f"JPL Horizons {item.horizons_name} ({item.source}), fetched {data.fetched}; "
            f"bundled fit within {item.max_error_arcsec:.2f}″"
        )
    if item is None:
        return BUILTIN_SOURCE
    return f"{BUILTIN_SOURCE}: outside the bundled Horizons span ({major_body_data().span_text})"
