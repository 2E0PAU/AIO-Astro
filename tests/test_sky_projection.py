from math import cos, radians, sin

import numpy as np
import pytest

from aio_astro.sky.coordinates import Horizontal
from aio_astro.sky.coordinates import project as legacy_project
from aio_astro.sky.projection import (
    MAX_ZOOM,
    MIN_ZOOM,
    Projection,
    ViewFrame,
    ViewState,
    altaz,
    base_radius_px,
    basis,
    center_on,
    field_diameter_deg,
    horizon_vectors,
    pan,
    parallactic_angle_deg,
    plane_scale_px_per_deg,
    plane_to_screen,
    project,
    radec,
    radec_vectors,
    screen_to_plane,
    unproject,
    zoom_about,
)

RNG_SEED = 20261117


def random_views(count: int, rng: np.random.Generator, max_zoom: float = 50.0):
    for _ in range(count):
        yield ViewState(
            frame=rng.choice(list(ViewFrame)),
            projection=rng.choice(list(Projection)),
            center_lon_deg=rng.uniform(0, 360),
            center_lat_deg=rng.uniform(-80, 80),
            zoom=float(np.exp(rng.uniform(np.log(1.0), np.log(max_zoom)))),
        )


def separation_deg(a, b):
    a, b = np.atleast_2d(a), np.atleast_2d(b)
    cross = np.linalg.norm(np.cross(a, b), axis=1)
    return np.degrees(np.arctan2(cross, np.sum(a * b, axis=1)))


def test_default_view_reproduces_legacy_zenith_chart():
    rng = np.random.default_rng(RNG_SEED)
    alt = rng.uniform(-89.0, 90.0, 2000)
    az = rng.uniform(0.0, 360.0, 2000)
    xy, visible = project(horizon_vectors(alt, az), ViewState())
    expected = np.array([legacy_project(Horizontal(a, z)) for a, z in zip(alt, az, strict=True)])
    assert visible.all()
    np.testing.assert_allclose(xy, expected, atol=1e-12)


@pytest.mark.parametrize(
    "azimuth,expected", [(0, (0, -1)), (90, (-1, 0)), (180, (0, 1)), (270, (1, 0))]
)
def test_default_view_cardinal_points_match_old_orientation(azimuth, expected):
    xy, _ = project(horizon_vectors(0.0, azimuth), ViewState())
    assert xy[0] == pytest.approx(expected, abs=1e-12)


def test_vector_conventions_and_round_trips():
    np.testing.assert_allclose(horizon_vectors(0, 90), [[0, -1, 0]], atol=1e-15)
    np.testing.assert_allclose(horizon_vectors(90, 123), [[0, 0, 1]], atol=1e-15)
    np.testing.assert_allclose(radec_vectors(90, 0), [[0, 1, 0]], atol=1e-15)
    rng = np.random.default_rng(RNG_SEED)
    ra, dec = rng.uniform(0, 360, 500), rng.uniform(-90, 90, 500)
    back_ra, back_dec = radec(radec_vectors(ra, dec))
    assert np.all((back_ra >= 0) & (back_ra < 360))
    np.testing.assert_allclose(back_dec, dec, atol=1e-10)
    interior = np.abs(dec) < 89.999
    np.testing.assert_allclose(back_ra[interior], ra[interior], atol=1e-8)
    alt, az = rng.uniform(-90, 90, 500), rng.uniform(0, 360, 500)
    back_alt, back_az = altaz(horizon_vectors(alt, az))
    assert np.all((back_az >= 0) & (back_az < 360))
    np.testing.assert_allclose(back_alt, alt, atol=1e-10)
    np.testing.assert_allclose(back_az[np.abs(alt) < 89.999], az[np.abs(alt) < 89.999], atol=1e-8)


def test_view_state_validation_and_normalisation():
    assert ViewState(center_lon_deg=-10.0).center_lon_deg == pytest.approx(350.0)
    assert ViewState(center_lon_deg=720.0).center_lon_deg == 0.0
    assert ViewState(frame="equatorial").frame is ViewFrame.EQUATORIAL
    for bad in (
        {"center_lat_deg": 90.5},
        {"center_lat_deg": float("nan")},
        {"center_lon_deg": float("inf")},
        {"zoom": MIN_ZOOM / 2},
        {"zoom": MAX_ZOOM * 2},
        {"zoom": float("nan")},
    ):
        with pytest.raises(ValueError):
            ViewState(**bad)
    with pytest.raises(ValueError):
        ViewState(projection="mercator")


def test_basis_is_orthonormal_and_centre_vector_matches():
    for view in random_views(50, np.random.default_rng(RNG_SEED)):
        c, e, n = basis(view)
        matrix = np.stack((c, e, n))
        np.testing.assert_allclose(matrix @ matrix.T, np.eye(3), atol=1e-12)
        np.testing.assert_allclose(c, view.center_vector(), atol=1e-15)
        # Right-handed: east × north = centre, so the chart is sky-facing (east left).
        np.testing.assert_allclose(np.cross(e, n), c, atol=1e-12)


def test_project_unproject_round_trip():
    rng = np.random.default_rng(RNG_SEED)
    for view in random_views(40, rng):
        vectors = radec_vectors(rng.uniform(0, 360, 300), rng.uniform(-90, 90, 300))
        xy, visible = project(vectors, view)
        back, valid = unproject(xy[visible], view)
        assert valid.all()
        assert separation_deg(back, vectors[visible]).max() < 1e-8
        np.testing.assert_allclose(project(back, view)[0], xy[visible], atol=1e-8)


def test_visibility_limits_avoid_projection_blow_up():
    equidistant = ViewState(frame="equatorial", center_lon_deg=0.0, center_lat_deg=0.0)
    stereographic = ViewState(
        frame="equatorial", projection="stereographic", center_lon_deg=0.0, center_lat_deg=0.0
    )
    near_antipode = radec_vectors([179.95, 170.0, 150.0], [0.0, 0.0, 0.0])
    assert project(near_antipode, equidistant)[1].tolist() == [False, True, True]
    assert project(near_antipode, stereographic)[1].tolist() == [False, False, True]
    centre_xy, centre_visible = project(radec_vectors(0.0, 0.0), stereographic)
    assert centre_visible[0] and np.all(centre_xy == 0.0)
    _, valid = unproject([[0.0, 0.0], [2.5, 0.0], [100.0, 0.0]], equidistant)
    assert valid.tolist() == [True, False, False]
    assert unproject([[100.0, 0.0]], stereographic)[1].all()


def test_both_projections_have_unit_radius_at_ninety_degrees():
    for projection in Projection:
        view = ViewState(frame="equatorial", projection=projection, center_lat_deg=90.0)
        xy, _ = project(radec_vectors([0.0, 90.0], [0.0, 0.0]), view)
        np.testing.assert_allclose(np.hypot(xy[:, 0], xy[:, 1]), 1.0, atol=1e-12)


@pytest.mark.parametrize("projection", list(Projection))
def test_equatorial_chart_is_east_left_north_up(projection):
    view = ViewState(
        frame="equatorial", projection=projection, center_lon_deg=100.0, center_lat_deg=20.0
    )
    xy, _ = project(radec_vectors([101.0, 100.0, 99.0, 100.0], [20.0, 21.0, 20.0, 19.0]), view)
    east, north, west, south = xy
    assert east[0] < 0 and abs(east[1]) < 2e-3
    assert north[1] < 0 and abs(north[0]) < 1e-12
    assert west[0] > 0 and south[1] > 0


@pytest.mark.parametrize("projection", list(Projection))
@pytest.mark.parametrize("facing", [0.0, 180.0, 250.0])
def test_horizon_chart_is_sky_facing_with_zenith_up(projection, facing):
    view = ViewState(projection=projection, center_lon_deg=facing, center_lat_deg=30.0)
    # Facing an azimuth, smaller azimuths lie to the observer's left (the overhead limit of
    # this is the old chart's east-left orientation).
    xy, _ = project(horizon_vectors([30.0, 31.0], [facing - 1.0, facing]), view)
    to_the_left, higher = xy
    assert to_the_left[0] < 0
    assert higher[1] < 0 and abs(higher[0]) < 1e-12


def test_pan_moves_the_grabbed_sky_point_with_the_cursor():
    rng = np.random.default_rng(RNG_SEED)
    checked = 0
    for view in random_views(400, rng):
        anchor = tuple(rng.uniform(-0.3, 0.3, 2))
        delta = rng.uniform(-0.02, 0.02, 2)
        sky, valid = unproject([anchor], view)
        assert valid[0]
        if abs(sky[0][2]) > sin(radians(55.0)):
            continue  # near the pole a pole-up chart cannot always follow exactly (see below)
        checked += 1
        moved = pan(view, *delta, anchor_xy=anchor)
        xy, visible = project(sky, moved)
        assert visible[0]
        np.testing.assert_allclose(xy[0], np.add(anchor, delta), atol=1e-9)
    assert checked > 250


def test_unreachable_grab_falls_back_to_dragging_the_centre():
    # In a wide north-up chart near the south pole, this grabbed point cannot follow the cursor
    # sideways exactly; the view centre then follows the drag instead.
    view = ViewState(
        frame="equatorial", projection="stereographic", center_lon_deg=49.8, center_lat_deg=-67.8
    )
    anchor = (-0.2, 0.18)
    sky, _ = unproject([anchor], view)
    moved = pan(view, -0.02, 0.0, anchor_xy=anchor)
    assert np.abs(project(sky, moved)[0][0] - (-0.22, 0.18)).max() > 1e-3
    np.testing.assert_allclose(project(view.center_vector(), moved)[0][0], (-0.02, 0), atol=1e-12)


def test_default_pan_grabs_the_view_centre_and_follows_drag_direction():
    view = ViewState(frame="equatorial", center_lon_deg=100.0, center_lat_deg=20.0, zoom=4.0)
    centre = view.center_vector()
    moved = pan(view, 0.01, -0.02)
    np.testing.assert_allclose(project(centre, moved)[0][0], (0.01, -0.02), atol=1e-12)
    # Dragging right shows more of the eastern sky; dragging down shows more of the north.
    assert pan(view, 0.05, 0.0).center_lon_deg > view.center_lon_deg
    assert pan(view, 0.0, 0.05).center_lat_deg > view.center_lat_deg
    assert pan(view, 0.0, 0.0) is view
    with pytest.raises(ValueError):
        pan(view, float("nan"), 0.0)


def test_pan_clamps_at_the_pole_and_keeps_longitude():
    view = ViewState(center_lon_deg=200.0, center_lat_deg=85.0)
    for _ in range(30):
        view = pan(view, 0.0, 0.01)
        assert view.center_lat_deg <= 90.0
        assert view.center_lon_deg == pytest.approx(200.0)
    assert view.center_lat_deg == 90.0
    away = pan(view, 0.0, -0.1)
    assert away.center_lat_deg == pytest.approx(81.0)
    assert away.center_lon_deg == pytest.approx(200.0)
    south = ViewState(frame="equatorial", center_lon_deg=30.0, center_lat_deg=-88.0)
    for _ in range(10):
        south = pan(south, 0.0, -0.05)
    assert south.center_lat_deg == -90.0 and south.center_lon_deg == pytest.approx(30.0)


def test_horizontal_drag_at_the_zenith_spins_without_flipping():
    view = ViewState()
    spun = pan(view, 0.1, 0.0)
    assert spun.center_lat_deg == 90.0
    assert spun.center_lon_deg == pytest.approx(171.0)
    # The rotation is about the centre: points keep their distance from it.
    stars = horizon_vectors([40.0, 10.0], [30.0, 200.0])
    before, _ = project(stars, view)
    after, _ = project(stars, spun)
    np.testing.assert_allclose(np.hypot(*after.T), np.hypot(*before.T), atol=1e-12)
    south = ViewState(frame="equatorial", center_lon_deg=10.0, center_lat_deg=-90.0)
    assert pan(south, 0.1, 0.0).center_lat_deg == -90.0


def test_random_drags_near_the_pole_stay_finite():
    rng = np.random.default_rng(RNG_SEED)
    view = ViewState(projection="stereographic", center_lat_deg=89.0, zoom=3.0)
    for _ in range(2000):
        anchor = tuple(rng.uniform(-0.5, 0.5, 2))
        view = pan(view, *rng.normal(0.0, 0.01, 2), anchor_xy=anchor)
        assert np.isfinite(view.center_vector()).all()
        assert -90.0 <= view.center_lat_deg <= 90.0
        assert 0.0 <= view.center_lon_deg < 360.0


def test_horizon_views_may_be_dragged_below_the_horizon():
    view = ViewState(center_lon_deg=180.0, center_lat_deg=5.0)
    for _ in range(10):
        view = pan(view, 0.0, -0.05)
    assert view.center_lat_deg == pytest.approx(5.0 - 45.0)


def test_zoom_about_keeps_the_anchor_fixed():
    rng = np.random.default_rng(RNG_SEED)
    for view in random_views(300, rng):
        anchor = tuple(rng.uniform(-0.6, 0.6, 2))
        factor = float(rng.uniform(1.0, 3.0))
        sky, _ = unproject([anchor], view)
        zoomed = zoom_about(view, factor, anchor)
        assert zoomed.zoom == pytest.approx(min(MAX_ZOOM, view.zoom * factor))
        np.testing.assert_allclose(project(sky, zoomed)[0][0], anchor, atol=1e-9)


def test_zoom_out_about_an_off_centre_anchor_keeps_it_fixed():
    view = ViewState(frame="equatorial", center_lon_deg=83.0, center_lat_deg=-5.0, zoom=8.0)
    anchor = (0.4, -0.3)
    sky, _ = unproject([anchor], view)
    zoomed = zoom_about(view, 0.5, anchor)
    np.testing.assert_allclose(project(sky, zoomed)[0][0], anchor, atol=1e-9)


def test_zoom_about_clamps_and_validates():
    view = ViewState(zoom=MAX_ZOOM)
    assert zoom_about(view, 2.0, (0.1, 0.1)) is view
    assert zoom_about(ViewState(), 0.01, (0.0, 0.0)).zoom == MIN_ZOOM
    for factor in (0.0, -1.0, float("inf")):
        with pytest.raises(ValueError):
            zoom_about(view, factor, (0.0, 0.0))
    # An anchor outside the projected sky zooms about the centre.
    outside = zoom_about(ViewState(), 2.0, (3.0, 0.0))
    assert (outside.center_lon_deg, outside.center_lat_deg, outside.zoom) == (180.0, 90.0, 2.0)


def test_center_on_targets_vector_and_keeps_longitude_at_pole():
    view = ViewState(frame="equatorial", center_lon_deg=40.0, center_lat_deg=0.0)
    target = radec_vectors(10.6847, 41.2690)[0]
    centred = center_on(view, target, zoom=20.0)
    assert centred.center_lon_deg == pytest.approx(10.6847)
    assert centred.center_lat_deg == pytest.approx(41.2690)
    assert centred.zoom == 20.0
    assert center_on(view, target * 5).center_lat_deg == pytest.approx(41.2690)
    polar = center_on(view, [0.0, 0.0, 1.0])
    assert (polar.center_lon_deg, polar.center_lat_deg) == (40.0, 90.0)
    assert center_on(view, target, zoom=1e9).zoom == MAX_ZOOM
    with pytest.raises(ValueError):
        center_on(view, [0.0, 0.0, 0.0])


def test_horizon_center_on_uses_azimuth():
    view = center_on(ViewState(), horizon_vectors(35.0, 120.0)[0])
    assert view.center_lon_deg == pytest.approx(120.0)
    assert view.center_lat_deg == pytest.approx(35.0)
    xy, _ = project(horizon_vectors(35.0, 120.0), view)
    np.testing.assert_allclose(xy, [[0.0, 0.0]], atol=1e-12)


def test_screen_mapping_and_scales():
    assert base_radius_px(1200, 800) == 370.0
    assert base_radius_px(40, 40) == 1.0
    points = np.array([[0.0, 0.0], [1.0, -0.5]])
    screen = plane_to_screen(points, 1200, 800)
    np.testing.assert_allclose(screen, [[600, 400], [970, 215]])
    np.testing.assert_allclose(screen_to_plane(screen, 1200, 800), points)
    # Equidistant default: 400 px half side / 370 px per unit = 1.081 units = 97.30°.
    assert field_diameter_deg(ViewState(), 1200, 800) == pytest.approx(2 * 90 * 400 / 370)
    assert field_diameter_deg(ViewState(zoom=MIN_ZOOM), 1200, 800) == 360.0
    stereo = ViewState(projection="stereographic", zoom=10.0)
    expected = 2 * np.degrees(2 * np.arctan(400 / 370 / 10))
    assert field_diameter_deg(stereo, 1200, 800) == pytest.approx(expected)


@pytest.mark.parametrize("projection", list(Projection))
@pytest.mark.parametrize("zoom", [1.0, 37.0, 2500.0])
def test_plane_scale_matches_projected_offsets(projection, zoom):
    view = ViewState(
        frame="equatorial", projection=projection, center_lon_deg=10, center_lat_deg=41, zoom=zoom
    )
    step_deg = 1e-4
    xy, _ = project(radec_vectors(10.0, 41.0 + step_deg), view)
    measured = abs(xy[0][1]) * 370.0 / step_deg
    assert plane_scale_px_per_deg(view, 370.0) == pytest.approx(measured, rel=1e-6)


def _zenith_position_angle(ha_deg: float, dec_deg: float, lat_deg: float) -> float:
    """Independent check: PA of the zenith at the star from local vectors (HA/Dec frame)."""
    h, d, phi = radians(ha_deg), radians(dec_deg), radians(lat_deg)
    # Right-handed frame: x to the meridian on the equator, y east, z to the celestial pole.
    zenith = np.array([cos(phi), 0.0, sin(phi)])
    north = np.array([-sin(d) * cos(h), sin(d) * sin(h), cos(d)])  # d(star)/d(dec)
    east = np.array([sin(h), cos(h), 0.0])  # direction of increasing RA (decreasing HA)
    return float(np.degrees(np.arctan2(zenith @ east, zenith @ north)))


def test_parallactic_angle_matches_vector_geometry():
    rng = np.random.default_rng(RNG_SEED)
    ha, dec, lat = rng.uniform(-180, 180, 200), rng.uniform(-80, 80, 200), rng.uniform(-80, 80, 200)
    computed = parallactic_angle_deg(ha, dec, lat)
    expected = np.array([_zenith_position_angle(*row) for row in zip(ha, dec, lat, strict=True)])
    difference = (computed - expected + 180) % 360 - 180
    assert np.abs(difference).max() < 1e-9
    assert parallactic_angle_deg(0.0, 20.0, 51.5) == pytest.approx(0.0)
    assert parallactic_angle_deg(30.0, 20.0, 51.5) > 0
    assert parallactic_angle_deg(-30.0, 20.0, 51.5) < 0
