"""Bundled planetary moons (JPL Horizons) as offsets from their planet's centre.

``data/satellites.json.gz`` holds, for each moon, its geometric position relative to the parent
planet's centre (ICRF axes, km, TDB), fitted by ``scripts/build_satellite_data.py`` to Horizons
state vectors. Each moon has a reference circle (radius, mean orbital plane, uniform phase rate)
and Chebyshev polynomials over equal segments for its small radial, along-track and normal
departures from that circle, which are smooth and need few coefficients. The build checks the
fit against every fetched Horizons state and against a separate offset-time check fetch, and
records the largest error (km, and arcseconds as seen from Earth at that date). Nothing is
extrapolated outside the fitted span.

Only the planet-relative offset comes from this table. The observed moon is the planet's own
apparent position from the app's ephemeris plus the offset at the moon's emission time, so the
moon always sits correctly relative to the drawn planet. Brightness uses the Horizons
``V(1,0)`` of each moon with the planet's distances and no phase term: a guide, not photometry.
"""

import gzip
import json
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from importlib.resources import files

import numpy as np
from numpy.typing import ArrayLike, NDArray

from aio_astro.sky.spacecraft import LIGHT_KM_S, _utc

DATA_FILE = "satellites.json.gz"
DATA_FORMAT = 1
KIND = "Planetary moon"
AU_KM = 149_597_870.7


class SatelliteCoverageError(ValueError):
    """The requested instant is outside a moon's bundled span."""


def chebyshev(
    coefficients: NDArray[np.float64], start: float, length: float, days: ArrayLike
) -> NDArray[np.float64]:
    """Positions (M, 3) from segment coefficients ``(segments, 3, degree + 1)`` (Clenshaw).

    Segment ``k`` covers ``[start + k·length, start + (k + 1)·length]`` in TDB days. Queries must
    lie inside the whole span.
    """
    query = np.atleast_1d(np.asarray(days, dtype=np.float64))
    segments = coefficients.shape[0]
    offset = (query - start) / length
    if query.size and (offset.min() < 0 or offset.max() > segments):
        raise ValueError("Chebyshev query outside the fitted span")
    index = np.clip(np.floor(offset).astype(np.intp), 0, segments - 1)
    tau = (2.0 * (offset - index) - 1.0)[:, None]
    c = coefficients[index]  # (M, 3, K)
    b1 = np.zeros((query.size, 3))
    b2 = np.zeros((query.size, 3))
    for k in range(c.shape[2] - 1, 0, -1):
        b1, b2 = 2.0 * tau * b1 - b2 + c[:, :, k], b1
    return tau * b1 - b2 + c[:, :, 0]


def circle_series(
    coefficients: NDArray[np.float64],
    start: float,
    length: float,
    frame: NDArray[np.float64],
    circle_km: float,
    phase_rad: float,
    rate_rad_per_day: float,
    days: ArrayLike,
) -> NDArray[np.float64]:
    """Positions (M, 3) km, ICRF axes: a reference circle plus Chebyshev departures.

    The circle has radius ``circle_km`` in the plane of ``frame``'s first two columns (third:
    the mean orbit pole) and a phase ``phase_rad + rate·(days − start)``; the series gives the
    radial, along-track and normal departures from it. Shared by every bundled orbit table.
    """
    query = np.atleast_1d(np.asarray(days, dtype=np.float64))
    departure = chebyshev(coefficients, start, length, query)
    phase = phase_rad + rate_rad_per_day * (query - start)
    radial = circle_km + departure[:, 0]
    cos, sin = np.cos(phase), np.sin(phase)
    plane = np.column_stack(
        [radial * cos - departure[:, 1] * sin, radial * sin + departure[:, 1] * cos,
         departure[:, 2]]
    )  # fmt: skip
    return plane @ frame.T


def parse_series(name: str, item: dict) -> dict:
    """Validated arrays and scalars of one bundled orbit table (``ValueError`` if unusable)."""
    degrees = np.asarray(item["degrees"], dtype=np.intp)
    values = np.asarray(item["c"], dtype=np.float64) * float(item["quantum_km"])
    if degrees.size == 0:
        raise ValueError(f"{name}: no segments")
    width = int(degrees.max()) + 1
    coefficients = np.zeros((degrees.size, 3, width))
    cursor = 0
    for row, degree in enumerate(degrees):
        count = 3 * (degree + 1)
        if degree < 0 or cursor + count > values.size:
            raise ValueError(f"{name}: coefficient table is truncated")
        coefficients[row, :, : degree + 1] = values[cursor : cursor + count].reshape(3, -1)
        cursor += count
    if cursor != values.size or float(item["segment_days"]) <= 0:
        raise ValueError(f"{name}: coefficient table does not match its segments")
    coefficients.setflags(write=False)
    frame = np.asarray(item["frame"], dtype=np.float64).reshape(3, 3)
    if not np.allclose(frame.T @ frame, np.eye(3), atol=1e-9):
        raise ValueError(f"{name}: reference frame is not orthonormal")
    frame.setflags(write=False)
    return {
        "start_days": float(item["start_days"]),
        "segment_days": float(item["segment_days"]),
        "coefficients": coefficients,
        "frame": frame,
        "circle_km": float(item["circle_km"]),
        "phase_rad": float(item["phase_rad"]),
        "rate_rad_per_day": float(item["rate_rad_per_day"]),
        "max_error_km": float(item["max_error_km"]),
        "max_error_arcsec": float(item["max_error_arcsec"]),
    }


@dataclass(frozen=True, slots=True, eq=False)
class Satellite:
    """One moon's planet-centred Chebyshev table."""

    name: str
    parent: str  # planet name as in ephemeris.BODY_NAMES
    designation: str  # e.g. "Jupiter I"
    description: str
    horizons_id: str
    horizons_name: str
    source: str  # Horizons satellite ephemeris label, e.g. "jup365_merged"
    radius_km: float  # Horizons mean radius
    v10: float | None  # Horizons V(1,0): magnitude at 1 AU from Sun and observer, phase 0
    start_days: float  # TDB days since J2000.0
    segment_days: float
    coefficients: NDArray[np.float64]  # (segments, 3, degree + 1) km: radial, along, normal
    frame: NDArray[np.float64]  # (3, 3) columns: plane x, plane y, mean orbit pole (ICRF)
    circle_km: float  # reference circle radius
    phase_rad: float  # reference phase at ``start_days``
    rate_rad_per_day: float
    max_error_km: float
    max_error_arcsec: float  # as seen from Earth

    @property
    def end_days(self) -> float:
        return self.start_days + self.segment_days * self.coefficients.shape[0]

    @property
    def start(self) -> datetime:
        return _utc(self.start_days)

    @property
    def end(self) -> datetime:
        return _utc(self.end_days)

    def covers(self, days: ArrayLike) -> bool:
        query = np.atleast_1d(np.asarray(days, dtype=np.float64))
        return bool(np.all((query >= self.start_days) & (query <= self.end_days)))

    def offset_km(self, days: ArrayLike) -> NDArray[np.float64]:
        """Planet-centred geometric position (M, 3) km, ICRF axes, at TDB ``days``."""
        if not self.covers(days):
            raise SatelliteCoverageError(
                f"{self.name} data covers {self.start:%Y-%m-%d} to {self.end:%Y-%m-%d} UTC"
            )
        return circle_series(
            self.coefficients, self.start_days, self.segment_days, self.frame, self.circle_km,
            self.phase_rad, self.rate_rad_per_day, days,
        )  # fmt: skip

    def magnitude(self, sun_distance_km: float, observer_distance_km: float) -> float | None:
        """V(1,0) + 5·log10(r·Δ) with distances in AU; no phase term (planets' moons are
        seen at small phase angles). ``None`` when Horizons gives no V(1,0)."""
        if self.v10 is None:
            return None
        return self.v10 + 5.0 * float(
            np.log10(sun_distance_km / AU_KM * observer_distance_km / AU_KM)
        )

    def coverage_text(self) -> str:
        return f"{self.start:%Y-%m-%d} to {self.end:%Y-%m-%d} UTC"

    def matches(self, name: str) -> bool:
        key = name.strip().lower()
        return key in (self.name.lower(), self.designation.lower())


@dataclass(frozen=True, slots=True, eq=False)
class SatelliteData:
    fetched: str
    tolerance_arcsec: float
    satellites: tuple[Satellite, ...]


def parse(raw: dict) -> SatelliteData:
    """Validate a bundled document; raise ``ValueError`` on anything unusable."""
    if raw.get("format") != DATA_FORMAT or raw.get("centre") != "parent":
        raise ValueError("Unsupported satellite data format")
    result, seen = [], set()
    for item in raw["satellites"]:
        name = str(item["name"])
        if name.lower() in seen:
            raise ValueError(f"Duplicate satellite {name!r}")
        seen.add(name.lower())
        series = parse_series(name, item)
        v10 = item.get("v10")
        result.append(
            Satellite(
                name=name,
                parent=str(item["parent"]),
                designation=str(item["designation"]),
                description=str(item["description"]),
                horizons_id=str(item["horizons_id"]),
                horizons_name=str(item["horizons_name"]),
                source=str(item["source"]),
                radius_km=float(item["radius_km"]),
                v10=None if v10 is None else float(v10),
                **series,
            )
        )
    return SatelliteData(str(raw["fetched"]), float(raw["tolerance_arcsec"]), tuple(result))


@cache
def satellite_data() -> SatelliteData:
    raw = (files("aio_astro.data") / DATA_FILE).read_bytes()
    return parse(json.loads(gzip.decompress(raw)))


def find(name: str) -> Satellite | None:
    """Moon by name or designation ("Titan", "Saturn VI"), case-insensitive."""
    return next((item for item in satellite_data().satellites if item.matches(name)), None)


def canonical(name: str) -> str | None:
    found = find(name)
    return None if found is None else found.name


def of(parent: str) -> tuple[Satellite, ...]:
    return tuple(item for item in satellite_data().satellites if item.parent == parent)


def emitted_offsets(
    items: tuple[Satellite, ...],
    planet_km: NDArray[np.float64],
    days: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Observer-centred moon vectors (M, 3): planet vector plus offset at emission time.

    ``planet_km`` (M, 3) is each parent's light-time-corrected observer-centred vector and
    ``days`` (M,) the observation TDB days. Two light-time passes from the planet's distance.
    """
    result = np.empty((len(items), 3))
    for row, item in enumerate(items):
        planet = planet_km[row]
        emitted = days[row] - float(np.linalg.norm(planet)) / LIGHT_KM_S / 86400.0
        vector = planet + item.offset_km(emitted)[0]
        emitted = days[row] - float(np.linalg.norm(vector)) / LIGHT_KM_S / 86400.0
        offset = item.offset_km(emitted)[0]
        # The planet vector is already for the planet's own emission time; the moon's extra
        # light time (≤ 7 s for Iapetus) is applied to the offset only.
        result[row] = planet + offset
    return result


def emitted_track(
    item: Satellite, planet_km: NDArray[np.float64], days: NDArray[np.float64]
) -> NDArray[np.float64]:
    """One moon over time: ``planet_km`` (M, 3) and ``days`` (M,) as in :func:`emitted_offsets`."""
    emitted = days - np.linalg.norm(planet_km, axis=1) / LIGHT_KM_S / 86400.0
    vector = planet_km + item.offset_km(emitted)
    emitted = days - np.linalg.norm(vector, axis=1) / LIGHT_KM_S / 86400.0
    return planet_km + item.offset_km(emitted)
