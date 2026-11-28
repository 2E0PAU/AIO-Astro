"""Chart line layers: constellation figures and boundaries, grids, ecliptic, galactic equator.

Every path is an (M, 2) array of ICRS/J2000 RA and Dec in degrees. RA is kept continuous
along a path (it may run outside [0, 360)), so a path can be drawn as a polyline after
projection. Constellation figures join stars along great circles (a straight line on the
sky) sampled every ≤ 1° of arc; boundary edges are interpolated in RA/Dec in steps ≤ 1° in
each coordinate, following their parallels. The ecliptic and galactic equator are sampled
every 1° of their own longitude.

Layers: ``constellations`` (d3-celestial stick figures), ``boundaries`` (IAU constellation
boundaries; each shared edge appears once), ``grid`` (equatorial grid), ``ecliptic`` (J2000
mean ecliptic) and ``galactic`` (galactic equator, b = 0°).
"""

import gzip
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from importlib.resources import files

import astropy.units as u
import numpy as np
from astropy.coordinates import SkyCoord
from numpy.typing import NDArray

from aio_astro.sky.astrometry import offline_astrometry

# IAU 2006 mean obliquity of the ecliptic at J2000.0 (84381.406″).
OBLIQUITY_J2000_DEG = 23.4392911
LAYERS = ("constellations", "boundaries", "grid", "ecliptic", "galactic")


@dataclass(frozen=True, slots=True)
class SkyPath:
    coordinates: NDArray[np.float64]  # (M, 2) RA, Dec in degrees
    layer: str


def _read(name: str) -> dict:
    return json.loads(gzip.decompress(files("aio_astro.data").joinpath(name).read_bytes()))


def densify(line: Sequence[Sequence[float]]) -> NDArray[np.float64]:
    """Linearly interpolate RA/Dec vertices so steps are ≤ 1° in each coordinate.

    RA differences take the short way round (±180°), and the result keeps RA continuous.
    Interpolating in RA/Dec follows parallels exactly, as boundary edges along declination
    circles require.
    """
    points = [np.asarray(line[0], dtype=float)]
    for lon2, lat2 in line[1:]:
        lon1, lat1 = points[-1]
        delta = (lon2 - lon1 + 180) % 360 - 180
        steps = max(1, int(np.ceil(max(abs(delta), abs(lat2 - lat1)))))
        fraction = np.arange(1, steps + 1)[:, None] / steps
        points.extend(np.array([lon1, lat1]) + fraction * np.array([delta, lat2 - lat1]))
    return np.asarray(points, dtype=float)


def _unit(ra_deg: float, dec_deg: float) -> NDArray[np.float64]:
    ra, dec = np.radians(ra_deg), np.radians(dec_deg)
    return np.array([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)])


def densify_great_circle(
    line: Sequence[Sequence[float]], max_step_deg: float = 1.0
) -> NDArray[np.float64]:
    """Interpolate RA/Dec vertices along great circles in steps of ≤ ``max_step_deg`` of arc.

    A straight star-to-star figure line is a great-circle arc (as d3-geo draws GeoJSON
    LineStrings); the result keeps RA continuous with the previous point.
    """
    points = [np.asarray(line[0], dtype=float)]
    for ra2, dec2 in line[1:]:
        ra1, dec1 = points[-1]
        a, b = _unit(ra1, dec1), _unit(ra2, dec2)
        angle = float(np.arccos(np.clip(a @ b, -1.0, 1.0)))
        steps = max(1, int(np.ceil(np.degrees(angle) / max_step_deg)))
        fraction = np.arange(1, steps + 1)[:, None] / steps
        if angle < 1e-12:
            vectors = np.repeat(b[None, :], steps, axis=0)
        else:
            vectors = (
                np.sin((1.0 - fraction) * angle) * a + np.sin(fraction * angle) * b
            ) / np.sin(angle)
        ra = np.arctan2(vectors[:, 1], vectors[:, 0])
        dec = np.degrees(np.arcsin(np.clip(vectors[:, 2], -1.0, 1.0)))
        ra = np.degrees(np.unwrap(np.concatenate(([np.radians(ra1)], ra))))[1:]
        points.extend(np.column_stack((ra, dec)))
    return np.asarray(points, dtype=float)


def _vertex_key(point: Sequence[float]) -> tuple[float, float]:
    return round(point[0] % 360, 4) % 360, round(point[1], 4)


def boundary_lines(rings: Iterable[Sequence[Sequence[float]]]) -> list[list[Sequence[float]]]:
    """Chain polygon rings into polylines, keeping each shared (undirected) edge once."""
    seen: set[frozenset] = set()
    lines: list[list[Sequence[float]]] = []
    for ring in rings:
        current: list[Sequence[float]] = []
        for first, second in zip(ring, ring[1:], strict=False):
            edge = frozenset((_vertex_key(first), _vertex_key(second)))
            if edge in seen or len(edge) == 1:
                if len(current) > 1:
                    lines.append(current)
                current = []
                continue
            seen.add(edge)
            if not current:
                current = [first]
            current.append(second)
        if len(current) > 1:
            lines.append(current)
    return lines


def ecliptic_coordinates(step_deg: float = 1.0) -> NDArray[np.float64]:
    """J2000 mean ecliptic (β = 0) as continuous RA/Dec degrees, closed at λ = 360°."""
    longitude = np.deg2rad(np.arange(0.0, 360.0 + step_deg / 2, step_deg))
    obliquity = np.deg2rad(OBLIQUITY_J2000_DEG)
    ra = np.unwrap(np.arctan2(np.sin(longitude) * np.cos(obliquity), np.cos(longitude)))
    dec = np.arcsin(np.sin(obliquity) * np.sin(longitude))
    return np.column_stack((np.rad2deg(ra), np.rad2deg(dec)))


def galactic_coordinates(step_deg: float = 1.0) -> NDArray[np.float64]:
    """Galactic equator (b = 0) transformed by Astropy Galactic→ICRS, RA kept continuous."""
    longitude = np.arange(0.0, 360.0 + step_deg / 2, step_deg)
    with offline_astrometry():
        galactic = SkyCoord(
            l=longitude * u.deg, b=np.zeros_like(longitude) * u.deg, frame="galactic"
        )
        icrs = galactic.icrs
    ra = np.rad2deg(np.unwrap(icrs.ra.rad))
    return np.column_stack((ra, icrs.dec.deg))


@cache
def load_paths() -> tuple[SkyPath, ...]:
    paths = []
    for feature in _read("constellations.json.gz")["features"]:
        for line in feature["geometry"]["coordinates"]:
            paths.append(SkyPath(densify_great_circle(line), "constellations"))
    rings = []
    for feature in _read("constellation_bounds.json.gz")["features"]:
        geometry = feature["geometry"]
        polygons = (
            [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
        )
        rings.extend(ring for polygon in polygons for ring in polygon)
    paths.extend(SkyPath(densify(line), "boundaries") for line in boundary_lines(rings))
    for ra in range(0, 360, 30):
        paths.append(
            SkyPath(np.column_stack((np.full(179, ra), np.linspace(-89, 89, 179))), "grid")
        )
    for dec in (-60, -30, 0, 30, 60):
        paths.append(
            SkyPath(np.column_stack((np.linspace(0, 360, 361), np.full(361, dec))), "grid")
        )
    paths.append(SkyPath(ecliptic_coordinates(), "ecliptic"))
    paths.append(SkyPath(galactic_coordinates(), "galactic"))
    return tuple(paths)


@cache
def constellation_names() -> tuple[tuple[str, float, float], ...]:
    data = _read("constellation_names.json.gz")
    return tuple(
        (item["properties"]["name"], *item["geometry"]["coordinates"]) for item in data["features"]
    )
