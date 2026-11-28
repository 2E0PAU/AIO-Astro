"""Vectorised astronomy builds a complete chart snapshot away from the UI thread.

A :class:`SkyScene` holds everything the atlas renderer needs for one site and instant, as unit
vectors in both chart frames (see :mod:`aio_astro.sky.projection` for the conventions):

* Catalog objects: ICRS-axes vectors with first-order proper motion applied, and topocentric
  horizon vectors from one Astropy ICRS→AltAz transform (geometric, pressure 0, no refraction).
  ``points`` keeps the 0.7.0 zenith-centred equidistant plane coordinates exactly.
* ``horizon_to_icrs``: the orthonormal rotation ``M`` (``icrs ≈ M @ horizon``) fitted by the
  Kabsch/SVD method to the Astropy transform of a 200-direction grid. Precession, nutation and
  Earth rotation are rotations; annual aberration (≤ 21″) and light deflection are not, so
  directions mapped through ``M`` agree with Astropy within about 25″. Chart lines, labels and the
  Milky Way use ``M``; catalog objects and Solar-System bodies keep their exact positions.
* Chart line layers (:func:`aio_astro.sky.layers.load_paths`), constellation labels, the
  attributed Milky Way texture levels and the Sun, Moon, planets and covered spacecraft from
  :func:`aio_astro.sky.ephemeris.solar_system`.

Every array in a scene is read-only so a scene can be shared between threads safely.
"""

import gzip
import json
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from importlib.resources import files

import numpy as np
from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord
from astropy.time import Time
from numpy.typing import ArrayLike, NDArray

from aio_astro.domain.models import Observatory, Target
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.catalog import CatalogObject
from aio_astro.sky.ephemeris import BodyPosition, solar_system
from aio_astro.sky.layers import constellation_names, load_paths
from aio_astro.sky.projection import altaz, horizon_vectors, radec_vectors

ROTATION_FIT_DIRECTIONS = 200
_MAS_TO_RAD = np.deg2rad(1 / 3_600_000)


@dataclass(frozen=True, slots=True, eq=False)
class ScenePath:
    """One chart polyline in both frames plus its zenith-equidistant plane points."""

    layer: str
    icrs_xyz: NDArray[np.float64]  # (M, 3)
    horizon_xyz: NDArray[np.float64]  # (M, 3)
    points: NDArray[np.float64]  # (M, 2) zenith-centred equidistant, as in 0.7.0


@dataclass(frozen=True, slots=True, eq=False)
class SceneLabel:
    """A constellation name anchored at one sky direction."""

    name: str
    icrs_xyz: NDArray[np.float64]  # (3,)
    horizon_xyz: NDArray[np.float64]  # (3,)


@dataclass(frozen=True, slots=True, eq=False)
class SkyScene:
    """Chart snapshot for one site and UTC instant (row ``i`` of each array is ``objects[i]``)."""

    objects: tuple[CatalogObject, ...]
    points: NDArray[np.float64]  # (N, 2) zenith-centred equidistant plane coordinates
    altitudes: NDArray[np.float64]  # (N,) geometric altitude in degrees
    paths: tuple[ScenePath, ...]
    labels: tuple[SceneLabel, ...]
    when: datetime
    site: Observatory
    azimuths: NDArray[np.float64]  # (N,) degrees from north through east, [0, 360)
    horizon_xyz: NDArray[np.float64]  # (N, 3) horizon-frame unit vectors
    icrs_xyz: NDArray[np.float64]  # (N, 3) ICRS-axes unit vectors, proper motion applied
    horizon_to_icrs: NDArray[np.float64]  # (3, 3) rotation: icrs ≈ M @ horizon
    milky_way_levels: NDArray[np.uint8]  # (720, 1440) texture levels 0..5
    bodies: tuple[BodyPosition, ...]
    sun_altitude_deg: float


def _read_only(array: ArrayLike, dtype=np.float64) -> NDArray:
    result = np.array(array, dtype=dtype)
    result.flags.writeable = False
    return result


def _moving_vectors(objects: tuple[CatalogObject, ...], when: datetime) -> NDArray[np.float64]:
    """ICRS-axes unit vectors (N, 3) with first-order tangential proper motion from J2000."""
    if not objects:
        return np.empty((0, 3))
    years = Time(when).jyear - 2000.0
    ra = np.deg2rad([obj.target.ra_hours * 15 for obj in objects])
    dec = np.deg2rad([obj.target.dec_degrees for obj in objects])
    pm_ra = np.array([obj.pm_ra for obj in objects], dtype=np.float64)  # mas/yr, μα* (cos δ)
    pm_dec = np.array([obj.pm_dec for obj in objects], dtype=np.float64)  # mas/yr
    unit = np.array([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)])
    east = np.array([-np.sin(ra), np.cos(ra), np.zeros_like(ra)])
    north = np.array([-np.sin(dec) * np.cos(ra), -np.sin(dec) * np.sin(ra), np.cos(dec)])
    vector = unit + _MAS_TO_RAD * years * (east * pm_ra + north * pm_dec)
    vector /= np.linalg.norm(vector, axis=0)
    return vector.T


def _icrs(vectors: NDArray[np.float64]) -> SkyCoord:
    return SkyCoord(
        x=vectors[:, 0],
        y=vectors[:, 1],
        z=vectors[:, 2],
        representation_type="cartesian",
        frame="icrs",
    )


def moving_coordinates(objects: tuple[CatalogObject, ...], when: datetime) -> SkyCoord:
    """First-order tangential proper motion from J2000, without radial perspective."""
    return _icrs(_moving_vectors(objects, when))


def target_at(obj: CatalogObject, when: datetime) -> Target:
    """Catalog target with proper motion applied to ``when`` (the catalog stays unchanged)."""
    coords = moving_coordinates((obj,), when).spherical
    return Target(obj.target.name, float(coords.lon.hour[0]) % 24, float(coords.lat.deg[0]))


def _zenith_points(alt_deg: NDArray, az_deg: NDArray) -> NDArray[np.float64]:
    """0.7.0 zenith-centred equidistant plane: north up, east left, horizon radius 1."""
    radius = (90 - np.asarray(alt_deg)) / 90
    angle = np.deg2rad(az_deg)
    return np.column_stack((-radius * np.sin(angle), -radius * np.cos(angle)))


def projected(coords: SkyCoord, frame: AltAz) -> tuple[NDArray, NDArray]:
    """Zenith-equidistant plane points and altitudes (degrees) of ``coords`` in ``frame``."""
    position = coords.transform_to(frame)
    return _zenith_points(position.alt.deg, position.az.deg), position.alt.deg


@cache
def milky_way_texture() -> NDArray[np.uint8]:
    """Attributed Milky Way levels 0..5: rows Dec +90→−90, columns RA −180→+180 (read-only)."""
    raw = files("aio_astro.data").joinpath("milky_way_texture.json.gz").read_bytes()
    return _read_only(json.loads(gzip.decompress(raw)), dtype=np.uint8)


def fibonacci_directions(count: int = ROTATION_FIT_DIRECTIONS) -> NDArray[np.float64]:
    """Near-uniform deterministic unit vectors (count, 3) over the whole sphere."""
    if count < 3:
        raise ValueError("A rotation fit needs at least three directions")
    index = np.arange(count) + 0.5
    z = 1 - 2 * index / count
    longitude = np.pi * (1 + 5**0.5) * index
    radius = np.sqrt(1 - z * z)
    return np.column_stack((radius * np.cos(longitude), radius * np.sin(longitude), z))


def fit_rotation(source: ArrayLike, target: ArrayLike) -> NDArray[np.float64]:
    """Proper rotation ``R`` (det +1) minimising Σ|target_i − R source_i|² (Kabsch, SVD)."""
    a = np.asarray(source, dtype=np.float64)
    b = np.asarray(target, dtype=np.float64)
    if a.shape != b.shape or a.ndim != 2 or a.shape[1] != 3 or len(a) < 3:
        raise ValueError("Rotation fit needs matching (N, 3) direction arrays with N ≥ 3")
    u_, _, vt = np.linalg.svd(b.T @ a)
    sign = np.sign(np.linalg.det(u_ @ vt)) or 1.0
    return u_ @ np.diag([1.0, 1.0, sign]) @ vt


def _horizon(coords: SkyCoord, frame: AltAz) -> tuple[NDArray, NDArray, NDArray]:
    """Altitude, azimuth (degrees) and horizon-frame vectors of ``coords``."""
    position = coords.transform_to(frame)
    alt = position.alt.deg
    az = position.az.deg % 360.0
    return alt, az, horizon_vectors(alt, az)


def _apply(vectors: ArrayLike, matrix: NDArray[np.float64]) -> NDArray[np.float64]:
    """``matrix @ v`` for one (3,) vector or each row of an (N, 3) array, keeping the shape."""
    v = np.asarray(vectors, dtype=np.float64)
    if v.shape[-1:] != (3,) or v.ndim > 2:
        raise ValueError("Expected a (3,) vector or an (N, 3) array of vectors")
    return v @ matrix.T


def icrs_to_horizon(vectors: ArrayLike, scene: SkyScene) -> NDArray[np.float64]:
    """ICRS-axes vectors to the scene's horizon frame through the fitted rotation (``M.T @ v``)."""
    return _apply(vectors, scene.horizon_to_icrs.T)


def horizon_to_icrs(vectors: ArrayLike, scene: SkyScene) -> NDArray[np.float64]:
    """Horizon-frame vectors to ICRS axes through the fitted rotation (``M @ v``)."""
    return _apply(vectors, scene.horizon_to_icrs)


def _scene_paths(icrs_to_horizon_matrix: NDArray[np.float64]) -> tuple[ScenePath, ...]:
    sources = load_paths()
    if not sources:
        return ()
    # One matrix product for every layer, then split back into the individual polylines.
    lengths = [len(path.coordinates) for path in sources]
    coordinates = np.concatenate([path.coordinates for path in sources])
    icrs = radec_vectors(coordinates[:, 0], coordinates[:, 1])
    horizon = icrs @ icrs_to_horizon_matrix.T
    alt, az = altaz(horizon)
    points = _zenith_points(alt, az)
    edges = np.cumsum(lengths)[:-1]
    return tuple(
        ScenePath(path.layer, _read_only(i), _read_only(h), _read_only(p))
        for path, i, h, p in zip(
            sources,
            np.split(icrs, edges),
            np.split(horizon, edges),
            np.split(points, edges),
            strict=True,
        )
    )


def _scene_labels(icrs_to_horizon_matrix: NDArray[np.float64]) -> tuple[SceneLabel, ...]:
    names = constellation_names()
    if not names:
        return ()
    icrs = radec_vectors([item[1] for item in names], [item[2] for item in names])
    horizon = icrs @ icrs_to_horizon_matrix.T
    return tuple(
        SceneLabel(item[0], _read_only(i), _read_only(h))
        for item, i, h in zip(names, icrs, horizon, strict=True)
    )


def build_scene(objects: tuple[CatalogObject, ...], site: Observatory, when: datetime) -> SkyScene:
    """Compute a chart snapshot of ``objects`` for ``site`` at the aware instant ``when``."""
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("Sky scene requires a timezone-aware time")
    objects = tuple(objects)
    location = EarthLocation.from_geodetic(
        site.longitude * u.deg, site.latitude * u.deg, site.elevation_m * u.m
    )
    frame = AltAz(location=location, obstime=Time(when), pressure=0 * u.hPa)
    icrs = _moving_vectors(objects, when)
    grid = fibonacci_directions()
    with offline_astrometry():
        if objects:
            alt, az, horizon = _horizon(_icrs(icrs), frame)
        else:
            alt, az, horizon = np.empty(0), np.empty(0), np.empty((0, 3))
        _, _, grid_horizon = _horizon(_icrs(grid), frame)
    rotation = fit_rotation(grid_horizon, grid)
    to_horizon = rotation.T
    solar_bodies = solar_system(site, when)
    sun = next(body for body in solar_bodies if body.name == "Sun")
    return SkyScene(
        objects=objects,
        points=_read_only(_zenith_points(alt, az).reshape(-1, 2)),
        altitudes=_read_only(alt),
        paths=_scene_paths(to_horizon),
        labels=_scene_labels(to_horizon),
        when=when,
        site=site,
        azimuths=_read_only(az),
        horizon_xyz=_read_only(horizon),
        icrs_xyz=_read_only(icrs),
        horizon_to_icrs=_read_only(rotation),
        milky_way_levels=milky_way_texture(),
        bodies=solar_bodies,
        sun_altitude_deg=float(sun.altitude_deg),
    )
