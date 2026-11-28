import time
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord
from astropy.time import Time

from aio_astro.domain.models import Observatory, Target
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.catalog import CatalogObject, load_catalog
from aio_astro.sky.coordinates import Horizontal, horizontal
from aio_astro.sky.coordinates import project as legacy_project
from aio_astro.sky.ephemeris import BODY_NAMES
from aio_astro.sky.layers import LAYERS, constellation_names, load_paths
from aio_astro.sky.projection import ViewState, altaz, horizon_vectors, project, radec_vectors
from aio_astro.sky.scene import (
    ROTATION_FIT_DIRECTIONS,
    ScenePath,
    build_scene,
    fibonacci_directions,
    fit_rotation,
    horizon_to_icrs,
    icrs_to_horizon,
    milky_way_texture,
    target_at,
)

LONDON = Observatory(51.48, 0.0, 10.0)
EVENING = datetime(2026, 11, 17, 21, 0, tzinfo=UTC)
ARCSEC = np.deg2rad(1 / 3600)


def angle_rad(a, b):
    a, b = np.atleast_2d(a), np.atleast_2d(b)
    return np.arctan2(np.linalg.norm(np.cross(a, b), axis=1), np.sum(a * b, axis=1))


def astropy_horizon(ra_deg, dec_deg, site=LONDON, when=EVENING):
    location = EarthLocation.from_geodetic(
        site.longitude * u.deg, site.latitude * u.deg, site.elevation_m * u.m
    )
    frame = AltAz(location=location, obstime=Time(when), pressure=0 * u.hPa)
    with offline_astrometry():
        position = SkyCoord(ra=ra_deg * u.deg, dec=dec_deg * u.deg, frame="icrs").transform_to(
            frame
        )
    return horizon_vectors(position.alt.deg, position.az.deg)


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


@pytest.fixture(scope="module")
def scene(catalog):
    return build_scene(catalog, LONDON, EVENING)


def test_fitted_rotation_is_orthonormal_and_proper(scene):
    m = scene.horizon_to_icrs
    assert m.shape == (3, 3)
    np.testing.assert_allclose(m @ m.T, np.eye(3), atol=1e-12)
    assert np.linalg.det(m) == pytest.approx(1.0, abs=1e-12)


def test_rotation_maps_random_stars_within_a_minute_of_arc_of_astropy(scene):
    rng = np.random.default_rng(20261117)
    stars = np.flatnonzero([obj.kind == "Star" for obj in scene.objects])
    sample = rng.choice(stars, 300, replace=False)
    # Rows were computed by one exact Astropy transform; M is only the fitted rotation.
    mapped = icrs_to_horizon(scene.icrs_xyz[sample], scene)
    assert np.max(angle_rad(mapped, scene.horizon_xyz[sample])) < 60 * ARCSEC
    back = horizon_to_icrs(scene.horizon_xyz[sample], scene)
    assert np.max(angle_rad(back, scene.icrs_xyz[sample])) < 60 * ARCSEC
    # An independent Astropy transform of random directions, not taken from the scene.
    ra, dec = rng.uniform(0, 360, 200), np.degrees(np.arcsin(rng.uniform(-1, 1, 200)))
    expected = astropy_horizon(ra, dec)
    assert np.max(angle_rad(icrs_to_horizon(radec_vectors(ra, dec), scene), expected)) < (
        60 * ARCSEC
    )


def test_object_points_equal_the_legacy_zenith_projection(scene):
    rng = np.random.default_rng(7)
    sample = rng.choice(len(scene.objects), 500, replace=False)
    legacy = np.array(
        [legacy_project(Horizontal(scene.altitudes[i], scene.azimuths[i])) for i in sample.tolist()]
    )
    np.testing.assert_allclose(scene.points[sample], legacy, atol=1e-12)
    xy, _ = project(scene.horizon_xyz, ViewState())
    np.testing.assert_allclose(xy, scene.points, atol=1e-9)


def test_object_altitudes_match_the_planning_transform_with_proper_motion(scene, catalog):
    index = {obj.identifier: row for row, obj in enumerate(catalog)}
    rows = [index[obj.identifier] for obj in catalog if obj.target.name in ("Vega", "Polaris")]
    rows.append(next(row for row, obj in enumerate(catalog) if "M31" in obj.aliases))
    rows.append(max(range(len(catalog)), key=lambda row: abs(catalog[row].pm_ra)))
    expected = horizontal([target_at(catalog[row], EVENING) for row in rows], LONDON, EVENING)
    for row, position in zip(rows, expected, strict=True):
        assert scene.altitudes[row] == pytest.approx(position.altitude, abs=1e-6)
        assert scene.azimuths[row] == pytest.approx(position.azimuth % 360, abs=1e-6)
    alt, az = altaz(scene.horizon_xyz[rows])
    np.testing.assert_allclose(alt, scene.altitudes[rows], atol=1e-9)


def test_icrs_vectors_carry_proper_motion():
    obj = CatalogObject(Target("Moving star", 0, 0), "Star", 5, pm_ra=1000, pm_dec=2000)
    when = datetime(2010, 1, 1, 12, tzinfo=UTC)
    scene = build_scene((obj,), LONDON, when)
    moved = target_at(obj, when)
    np.testing.assert_allclose(
        scene.icrs_xyz[0], radec_vectors(moved.ra_hours * 15, moved.dec_degrees)[0], atol=1e-14
    )
    assert np.degrees(scene.icrs_xyz[0, 2]) * 3600 == pytest.approx(20, abs=0.01)


def test_all_solar_system_bodies_are_present(scene):
    names = tuple(body.name for body in scene.bodies)
    assert names[: len(BODY_NAMES)] == BODY_NAMES
    kinds = [body.kind for body in scene.bodies[len(BODY_NAMES) :]]
    assert set(kinds) == {"Planetary moon", "Spacecraft"}
    assert kinds == sorted(kinds)  # moons first, then spacecraft
    assert {"Voyager 1", "JWST", "New Horizons"} <= set(names)
    sun = next(body for body in scene.bodies if body.name == "Sun")
    assert scene.sun_altitude_deg == sun.altitude_deg
    assert scene.sun_altitude_deg < -18  # 21:00 UTC in November at London is fully dark.


def test_paths_for_every_layer_are_present_and_consistent(scene):
    assert {path.layer for path in scene.paths} == set(LAYERS)
    sources = load_paths()
    assert len(scene.paths) == len(sources)
    for path, source in zip(scene.paths, sources, strict=True):
        assert isinstance(path, ScenePath)
        assert path.layer == source.layer
        count = len(source.coordinates)
        assert path.icrs_xyz.shape == path.horizon_xyz.shape == (count, 3)
        assert path.points.shape == (count, 2)
    path = next(path for path in scene.paths if path.layer == "ecliptic")
    source = next(source for source in sources if source.layer == "ecliptic")
    np.testing.assert_allclose(
        path.icrs_xyz, radec_vectors(source.coordinates[:, 0], source.coordinates[:, 1])
    )
    np.testing.assert_allclose(path.horizon_xyz, icrs_to_horizon(path.icrs_xyz, scene))
    alt, az = altaz(path.horizon_xyz)
    np.testing.assert_allclose(
        path.points, [legacy_project(Horizontal(a, z)) for a, z in zip(alt, az, strict=True)]
    )
    expected = astropy_horizon(source.coordinates[:, 0], source.coordinates[:, 1])
    assert np.max(angle_rad(path.horizon_xyz, expected)) < 60 * ARCSEC


def test_constellation_labels_carry_both_frames(scene):
    names = constellation_names()
    assert [label.name for label in scene.labels] == [name for name, _, _ in names]
    label = scene.labels[0]
    assert label.icrs_xyz.shape == label.horizon_xyz.shape == (3,)
    np.testing.assert_allclose(label.icrs_xyz, radec_vectors(names[0][1], names[0][2])[0])
    np.testing.assert_allclose(label.horizon_xyz, icrs_to_horizon(label.icrs_xyz, scene))


def test_milky_way_levels_are_the_attributed_texture(scene):
    levels = scene.milky_way_levels
    assert levels is milky_way_texture()
    assert levels.shape == (720, 1440) and levels.dtype == np.uint8
    assert set(np.unique(levels)) == set(range(6))


def test_scene_arrays_are_read_only(scene):
    arrays = [
        scene.points,
        scene.altitudes,
        scene.azimuths,
        scene.horizon_xyz,
        scene.icrs_xyz,
        scene.horizon_to_icrs,
        scene.milky_way_levels,
        scene.paths[0].icrs_xyz,
        scene.paths[0].horizon_xyz,
        scene.paths[0].points,
        scene.labels[0].icrs_xyz,
    ]
    for array in arrays:
        with pytest.raises(ValueError):
            array[0] = 0


def test_polaris_horizon_vector_tracks_latitude(scene):
    row = next(row for row, obj in enumerate(scene.objects) if obj.target.name == "Polaris")
    altitude = np.degrees(np.arcsin(scene.horizon_xyz[row, 2]))
    assert altitude == pytest.approx(LONDON.latitude, abs=1.0)
    assert scene.altitudes[row] == pytest.approx(altitude, abs=1e-9)


def test_rotation_follows_the_sky_through_time():
    zenith = np.array([0.0, 0.0, 1.0])
    location = EarthLocation.from_geodetic(
        LONDON.longitude * u.deg, LONDON.latitude * u.deg, LONDON.elevation_m * u.m
    )
    previous = None
    for when in (EVENING, EVENING + timedelta(hours=1)):
        frame = AltAz(location=location, obstime=Time(when), pressure=0 * u.hPa)
        with offline_astrometry():
            icrs = SkyCoord(alt=90 * u.deg, az=0 * u.deg, frame=frame).icrs
        expected = radec_vectors(icrs.ra.deg, icrs.dec.deg)
        mapped = horizon_to_icrs(zenith, build_scene((), LONDON, when))
        assert angle_rad(mapped, expected)[0] < 60 * ARCSEC
        if previous is not None:
            ra_step = np.degrees(np.arctan2(mapped[1], mapped[0]) - np.arctan2(*previous[1::-1]))
            # About one sidereal hour per solar hour (ICRS axes, so not exactly 15.041°).
            assert ra_step % 360 == pytest.approx(15.04, abs=0.2)
        previous = mapped


def test_empty_scene_still_has_layers_and_bodies():
    scene = build_scene((), LONDON, EVENING)
    assert scene.points.shape == (0, 2)
    assert scene.horizon_xyz.shape == scene.icrs_xyz.shape == (0, 3)
    assert scene.altitudes.shape == scene.azimuths.shape == (0,)
    assert scene.paths and scene.labels and len(scene.bodies) > len(BODY_NAMES)


def test_naive_time_is_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        build_scene((), LONDON, datetime(2026, 11, 17, 21))


def test_fit_rotation_recovers_a_known_rotation_and_stays_proper():
    rng = np.random.default_rng(3)
    q, _ = np.linalg.qr(rng.normal(size=(3, 3)))
    rotation = q * np.sign(np.linalg.det(q))
    source = fibonacci_directions()
    assert source.shape == (ROTATION_FIT_DIRECTIONS, 3)
    np.testing.assert_allclose(np.linalg.norm(source, axis=1), 1.0)
    np.testing.assert_allclose(fit_rotation(source, source @ rotation.T), rotation, atol=1e-12)
    mirrored = source * [1, 1, -1]  # a reflection: the best proper rotation is returned instead
    assert np.linalg.det(fit_rotation(source, mirrored)) == pytest.approx(1.0)
    with pytest.raises(ValueError):
        fit_rotation(source[:2], source[:2])
    with pytest.raises(ValueError):
        fibonacci_directions(2)


def test_frame_helpers_keep_shapes_and_reject_bad_input(scene):
    single = icrs_to_horizon([1.0, 0.0, 0.0], scene)
    assert single.shape == (3,)
    many = icrs_to_horizon(np.eye(3), scene)
    assert many.shape == (3, 3)
    np.testing.assert_allclose(horizon_to_icrs(many, scene), np.eye(3), atol=1e-12)
    with pytest.raises(ValueError):
        icrs_to_horizon(np.zeros((2, 2)), scene)


def test_full_catalog_scene_builds_quickly(catalog):
    build_scene(catalog[:10], LONDON, EVENING)  # warm Astropy caches
    started = time.perf_counter()
    build_scene(catalog, LONDON, EVENING)
    elapsed = time.perf_counter() - started
    print(f"build_scene: {len(catalog)} objects in {elapsed:.3f} s")
    assert elapsed < 3.0  # target ≲ 1.5 s; generous for shared CI runners
