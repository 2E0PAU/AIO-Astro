"""Sky-atlas renderer and chart widget.

Qt tests need a QApplication, which must not share a process with tests that create a
QGuiApplication, so ``test_atlas_render_in_separate_qt_process`` re-runs this module in a child
pytest process (offscreen Qt); tests marked ``qt`` run only there. Pure geometry and formatting
tests run in the parent process.
"""

import logging
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from math import cos, radians
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from aio_astro.domain.models import Observatory, Target
from aio_astro.domain.optics import DEFAULT_TRAINS, Mounting
from aio_astro.sky.projection import (
    Projection,
    ViewFrame,
    ViewState,
    base_radius_px,
    center_on,
    parallactic_angle_deg,
    radec,
    radec_vectors,
)

_CHILD_ENV = "AIO_ASTRO_ATLAS_RENDER_CHILD"
_CHILD = os.environ.get(_CHILD_ENV) == "1"
qt = pytest.mark.skipif(not _CHILD, reason="runs in the separate Qt process")
pure = pytest.mark.skipif(_CHILD, reason="runs in the parent process")

SITE = Observatory(51.4769, 0.0, 46.0)
# Jupiter, M31 and Polaris are all above the horizon from London at this instant.
WHEN = datetime(2026, 11, 18, 1, 0, tzinfo=UTC)
W, H = 1200, 800
TRAINS = {train.name: train for train in DEFAULT_TRAINS}
GT71 = TRAINS["GT71 + 0.8× reducer + ASI2600MC Pro"]
SEESTAR_ALT_AZ = TRAINS["Seestar S30 Pro"]
PLANETARY = TRAINS['LX200 10" + Powermate 2.5× + ASI662MC']


@pytest.mark.skipif(_CHILD, reason="this is the parent launcher")
def test_atlas_render_in_separate_qt_process():
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", __file__],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", _CHILD_ENV: "1"},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert " passed" in result.stdout and "failed" not in result.stdout


# --- Pure geometry and formatting (parent process) -----------------------------------------


@pure
def test_frame_corners_span_the_train_field_on_the_sphere():
    from aio_astro.gui.chart_render import frame_corners

    anchor = radec_vectors(10.68, 41.27)[0]
    samples = 24
    corners = frame_corners(anchor, GT71, 0.0, samples)
    assert corners.shape == (4 * samples + 1, 3)
    np.testing.assert_allclose(np.linalg.norm(corners, axis=1), 1.0)
    np.testing.assert_allclose(corners[0], corners[-1])
    top_left, top_right, bottom_right = corners[0], corners[samples], corners[2 * samples]
    # Corner-to-corner angles of a gnomonic rectangle: width and height through the corners
    # are slightly smaller than through the centre, so compare the half-angles at the centre.
    mid_top = corners[samples // 2]
    mid_right = corners[samples + samples // 2]
    height = 2 * np.degrees(np.arccos(np.clip(mid_top @ anchor, -1, 1)))
    width = 2 * np.degrees(np.arccos(np.clip(mid_right @ anchor, -1, 1)))
    assert width == pytest.approx(GT71.fov_width_deg, rel=1e-6)
    assert height == pytest.approx(GT71.fov_height_deg, rel=1e-6)
    # PA 0: the +height edge midpoint is due north and +width (right) is west.
    _, dec_top = radec(mid_top[None, :])
    assert dec_top[0] == pytest.approx(41.27 + GT71.fov_height_deg / 2, abs=1e-6)
    ra_right, _ = radec(mid_right[None, :])
    assert ra_right[0] < 10.68
    assert np.degrees(np.arccos(top_left @ top_right)) > 0
    assert np.degrees(np.arccos(top_right @ bottom_right)) > 0


@pure
def test_frame_corners_rotate_with_position_angle():
    from aio_astro.gui.chart_render import frame_corners

    anchor = radec_vectors(83.82, -5.39)[0]
    corners = frame_corners(anchor, GT71, 90.0, 24)
    ra, dec = radec(corners[12][None, :])  # +height edge midpoint
    # PA 90°: the top of the sensor points east (larger RA), at the anchor's declination.
    assert ra[0] > 83.82
    assert dec[0] == pytest.approx(-5.39, abs=0.05)


@pure
def test_milky_way_lookup_stays_inside_the_texture_at_the_ra_seam():
    from aio_astro.gui.chart_render import milky_way_intensity

    # np.mod rounds a tiny negative column to exactly ``cols``; this read column cols + 1.
    seam32 = np.nextafter(np.float32(-179.875), np.float32(-200))
    ra = np.array([seam32, np.float32(-179.875), np.float32(180.0)], dtype=np.float32)
    dec = np.full(3, 10.0, dtype=np.float32)
    values = milky_way_intensity(ra, dec)
    assert values.shape == (3,) and np.all(np.isfinite(values))
    assert np.all((values >= 0) & (values <= 1))
    seam64 = np.array([np.nextafter(-179.875, -200.0), -180.0 - 1e-13, 180.0])
    assert np.all(np.isfinite(milky_way_intensity(seam64, np.zeros(3))))
    # Continuous across the seam: both sides read (nearly) the same texel.
    assert abs(float(values[0]) - float(values[1])) < 1e-3


@pure
def test_polylines_split_at_hidden_points_jumps_and_breaks():
    from aio_astro.gui.chart_render import polylines

    xy = np.array([[0, 0], [1, 0], [2, 0], [500, 0], [501, 0], [502, 0], [503, 0]], float)
    keep = np.array([True, True, True, True, True, False, True])
    pieces = polylines(xy, keep, 10.0)
    assert [len(piece) for piece in pieces] == [3, 2]
    breaks = np.zeros(6, dtype=bool)
    breaks[0] = True
    assert [len(piece) for piece in polylines(xy[:3], keep[:3], 10.0, breaks[:2])] == [2]


@pure
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("35Nu And", ("ν And", 1)),
        ("41The1Ori", ("θ¹ Ori", 1)),
        ("81Pi 2Cyg", ("π² Cyg", 1)),
        ("16Omi1CMa", ("ο¹ CMa", 1)),
        ("Ross 614", ("Ross 614", 0)),
        ("61 Cyg", ("61 Cyg", 1)),
        ("Polaris", ("Polaris", 0)),
        ("HIP 26258", ("HIP 26258", 2)),
    ],
)
def test_star_labels_use_greek_letters_and_rank_catalogue_numbers_last(name, expected):
    from aio_astro.gui.chart_render import star_label

    assert star_label(name) == expected


@pure
def test_style_rules_are_monotonic_and_formatted():
    from aio_astro.gui import atlas_style as style

    diameters = style.star_diameter_px([0.0, 3.0, 6.0, 9.0], 9.0)
    assert np.all(np.diff(diameters) < 0)
    assert diameters[-1] == pytest.approx(style.STAR_MIN_DIAMETER_PX)
    assert style.star_magnitude_limit(1.0, 10.0) < style.star_magnitude_limit(16.0, 10.0) <= 10.0
    assert style.dso_magnitude_limit(1000.0, 14.0) == 14.0
    assert style.night_fraction(-18.0) == 1.0 and style.night_fraction(5.0) == 0.0
    assert style.sky_rgb(-30.0).sum() < style.sky_rgb(-8.0).sum() < style.sky_rgb(10.0).sum()
    assert style.format_ra(83.5, 15.0) == "5h"
    assert style.format_ra(83.75, 2.5) == "5h35m"
    assert style.format_latitude(-5.5, 0.5) == "−5°30′"
    assert style.format_latitude(40.0, 10.0) == "+40°"
    assert style.format_scale(2.0) == "2°" and style.format_scale(20 / 60) == "20′"
    assert style.format_field(195.3) == "195°" and style.format_field(0.5) == "30.0′"
    assert style.nice_scale_deg(2.7) == 2.0


# --- Qt fixtures (child process) --------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    return app


@pytest.fixture(scope="module")
def scene(qapp):
    from aio_astro.sky.catalog import load_catalog
    from aio_astro.sky.scene import build_scene

    return build_scene(load_catalog(), SITE, WHEN)


def find(scene, alias: str):
    return next(
        obj
        for obj in scene.objects
        if alias in obj.aliases or obj.target.name == alias or obj.identifier == alias
    )


def render(renderer, width: int = W, height: int = H):
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QImage, QPainter

    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    try:
        renderer.paint(painter, QRect(0, 0, width, height))
    finally:
        painter.end()
    return image


def pixels(image) -> np.ndarray:
    image = image.convertToFormat(image.Format.Format_RGBA8888)
    data = np.frombuffer(image.constBits(), np.uint8, image.sizeInBytes())
    # Copy: the converted QImage owns the buffer and is freed when this function returns.
    return (
        data.reshape(image.height(), image.bytesPerLine())[:, : image.width() * 4]
        .reshape(image.height(), image.width(), 4)
        .copy()
    )


def make_renderer(scene):
    from aio_astro.gui.chart_render import ChartRenderer

    renderer = ChartRenderer()
    renderer.set_scene(scene)
    return renderer


def centre_view(renderer, obj, field_deg, frame=ViewFrame.EQUATORIAL):
    view = ViewState(frame, Projection.STEREOGRAPHIC)
    vector = renderer.frame_vector(obj, view)
    renderer.view = center_on(view, vector, renderer.zoom_for_field(field_deg, W, H, view))
    assert renderer.viewport(W, H).px_per_deg * field_deg == pytest.approx(H, rel=0.01)


# --- Renderer ----------------------------------------------------------------------------------


@qt
def test_default_view_reproduces_the_old_zenith_chart_mapping(scene):
    renderer = make_renderer(scene)
    assert renderer.view == ViewState()
    radius = base_radius_px(W, H)
    centre = np.array([W / 2, H / 2])
    rows = np.flatnonzero(scene.altitudes > 5)[::997]
    assert len(rows) > 20
    for row in rows:
        point = renderer.screen_position(scene.objects[row], W, H)
        assert point is not None
        expected = centre + np.asarray(scene.points[row]) * radius
        assert point.x() == pytest.approx(expected[0], abs=1e-6)
        assert point.y() == pytest.approx(expected[1], abs=1e-6)


@qt
@pytest.mark.parametrize(
    "view",
    [
        ViewState(),
        ViewState(ViewFrame.HORIZON, Projection.STEREOGRAPHIC, 120.0, 25.0, 2.0),
        ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC, 10.7, 41.3, 20.0),
        ViewState(ViewFrame.EQUATORIAL, Projection.EQUIDISTANT, 0.0, 90.0, 1.0),
        ViewState(ViewFrame.HORIZON, Projection.EQUIDISTANT, 0.0, -30.0, 0.5),
    ],
)
def test_views_render_into_an_image(scene, view):
    renderer = make_renderer(scene)
    renderer.view = view
    image = render(renderer)
    data = pixels(image)
    assert data[..., :3].std() > 3.0, "the chart must not be a flat fill"
    assert renderer.last_paint_s > 0


@qt
def test_every_layer_flag_renders_and_changes_the_chart(scene):
    renderer = make_renderer(scene)
    baseline = pixels(render(renderer)).copy()
    flags = (
        "show_milky_way",
        "show_constellations",
        "show_grid",
        "show_boundaries",
        "show_ecliptic",
        "show_altaz_grid",
        "show_labels",
        "show_deep_sky",
        "show_ground",
    )
    for flag in flags:
        default = getattr(renderer, flag)
        setattr(renderer, flag, not default)
        changed = pixels(render(renderer))
        setattr(renderer, flag, default)
        assert np.abs(changed.astype(int) - baseline).sum() > 0, flag
    renderer.show_below = True
    renderer.show_galactic = True
    render(renderer)


@qt
def test_planets_flag_hides_bodies_from_drawing_and_hit_testing(scene):
    renderer = make_renderer(scene)
    jupiter = next(o for o in renderer.body_objects() if o.target.name == "Jupiter")
    render(renderer)
    point = renderer.screen_position(jupiter, W, H)
    assert renderer.hit(point).identifier == "BODY:Jupiter"
    renderer.show_planets = False
    render(renderer)
    hit = renderer.hit(point)
    # Juno orbits Jupiter: with planets hidden the spacecraft layer may still answer.
    assert hit is None or hit.identifier in ("BODY:Juno")
    assert hit is None or renderer.lookup(hit.identifier).kind == "Spacecraft"
    renderer.show_spacecraft = False
    render(renderer)
    hit = renderer.hit(point)
    assert hit is None or not hit.identifier.startswith("BODY:")


@qt
def test_spacecraft_draw_hit_test_and_have_their_own_flag(scene):
    renderer = make_renderer(scene)
    probes = [body for body in scene.bodies if body.kind == "Spacecraft"]
    assert probes, "the bundled spacecraft should be in the scene"

    def isolated(body):
        others = [b for b in scene.bodies if b is not body]
        here = radec_vectors(body.ra_deg, body.dec_deg)[0]
        return all(
            np.degrees(np.arccos(np.clip(here @ radec_vectors(o.ra_deg, o.dec_deg)[0], -1, 1))) > 5
            for o in others
        )

    probe = max((b for b in probes if isolated(b)), key=lambda b: b.altitude_deg)
    assert probe.altitude_deg > 0
    obj = renderer.lookup(f"BODY:{probe.name}")
    render(renderer)
    point = renderer.screen_position(obj, W, H)
    assert renderer.hit(point).identifier == f"BODY:{probe.name}"
    card = renderer.describe(obj)
    assert card[0].startswith("Spacecraft · ") and "light time" in card[0]
    renderer.show_spacecraft = False
    render(renderer)
    hit = renderer.hit(point)
    assert hit is None or hit.identifier != f"BODY:{probe.name}"
    renderer.show_spacecraft, renderer.show_planets = True, False
    render(renderer)
    assert renderer.hit(point).identifier == f"BODY:{probe.name}"


@qt
def test_resolved_discs_rings_moons_and_lunar_names(scene):
    from PySide6.QtGui import QColor

    renderer = make_renderer(scene)
    renderer.show_below = True

    def zoom_on(name, field_deg):
        obj = renderer.lookup(f"BODY:{name}")
        view = ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC)
        renderer.view = center_on(
            view, renderer.frame_vector(obj, view), renderer.zoom_for_field(field_deg, W, H, view)
        )
        image = render(renderer)
        assert renderer.last_paint_s < 0.6, (name, renderer.last_paint_s)
        return obj, image

    jupiter, image = zoom_on("Jupiter", 0.2)
    body = renderer.body("Jupiter")
    radius = body.angular_diameter_arcsec / 7200 * renderer.viewport(W, H).px_per_deg
    assert radius > 20
    centre = QColor(image.pixel(W // 2, H // 2))
    assert centre.red() > 60  # the lit disc, not the night sky
    moons = [b for b in scene.bodies if b.parent == "Jupiter"]
    assert len(moons) == 4
    free = [
        m for m in moons
        if m.view.status is None and np.hypot(m.view.east_arcsec, m.view.north_arcsec) > 120
    ]  # fmt: skip
    for moon in free:
        obj = renderer.lookup(f"BODY:{moon.name}")
        point = renderer.screen_position(obj, W, H)
        if point is not None and 0 < point.x() < W and 0 < point.y() < H:
            assert renderer.hit(point).identifier == f"BODY:{moon.name}"
            assert renderer.describe(obj)[0].startswith("Moon of Jupiter")
            break
    else:
        pytest.skip("no Galilean moon clear of Jupiter on this chart")
    renderer.show_satellites = False
    render(renderer)
    assert all(not obj.identifier.startswith("BODY:Io") for obj, *_ in renderer._drawn_bodies)
    renderer.show_satellites = True
    zoom_on("Saturn", 0.06)
    zoom_on("Mars", 0.02)
    renderer.show_surface = False
    zoom_on("Moon", 0.8)
    renderer.show_surface = True
    zoom_on("Moon", 0.8)
    zoom_on("Moon", 0.15)  # zoomed into the disc: names and craters drawn


@qt
def test_paint_time_is_bounded(scene):
    renderer = make_renderer(scene)
    render(renderer)  # warm caches (Milky Way glow, fonts)
    timings = []
    for view in (
        ViewState(),
        ViewState(ViewFrame.HORIZON, Projection.STEREOGRAPHIC, 110.0, 25.0, 2.2),
        ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC, 10.7, 41.3, 30.0),
    ):
        renderer.view = view
        started = time.perf_counter()
        render(renderer)  # includes rebuilding the sky raster for the new view
        timings.append(time.perf_counter() - started)
    print("atlas paint ms:", [round(t * 1000, 1) for t in timings])
    assert max(timings) < 0.4


@qt
def test_hit_testing_finds_polaris_m31_and_jupiter(scene):
    renderer = make_renderer(scene)
    render(renderer)
    polaris = find(scene, "Polaris")
    m31 = find(scene, "M31")
    jupiter = next(o for o in renderer.body_objects() if o.target.name == "Jupiter")
    assert renderer.body("Jupiter").altitude_deg > 5
    for obj in (polaris, m31, jupiter):
        point = renderer.screen_position(obj, W, H)
        assert point is not None, obj.target.name
        hit = renderer.hit(point)
        assert hit is not None and hit.identifier == obj.identifier, obj.target.name
    assert jupiter.identifier == "BODY:Jupiter" and jupiter.kind == "Planet"
    assert jupiter.magnitude is None
    from PySide6.QtCore import QPointF

    assert renderer.hit(QPointF(3, 3)) is None


@qt
def test_body_stand_ins_cover_every_scene_body(scene):
    renderer = make_renderer(scene)
    names = {obj.target.name for obj in renderer.body_objects()}
    assert names == {body.name for body in scene.bodies}
    sun = renderer.lookup("BODY:Sun")
    assert sun is not None and sun.kind == "Sun"
    lines = renderer.describe(sun)
    assert "topocentric" in lines[-1]


@qt
def test_fov_frame_size_matches_the_train_field(scene):
    from aio_astro.gui.chart_render import FOV_EDGE_SAMPLES
    from aio_astro.gui.fov_frame import FovFrame, frame_color

    renderer = make_renderer(scene)
    m31 = find(scene, "M31")
    renderer.highlight = m31.identifier
    centre_view(renderer, m31, 8.0)
    renderer.fov_frames = [FovFrame(GT71, frame_color(0))]
    renderer.fov_rotation_deg = 0.0
    (outline,) = renderer.fov_outlines(W, H)
    assert len(outline.pieces) == 1
    points = outline.pieces[0]
    s = FOV_EDGE_SAMPLES
    scale = renderer.viewport(W, H).px_per_deg
    top = np.hypot(*(points[s] - points[0]))
    side = np.hypot(*(points[2 * s] - points[s]))
    # Corner-to-corner lengths of a 4° gnomonic frame differ from the centre-line field by
    # well under 0.1 %, far inside the 3 % tolerance.
    assert top == pytest.approx(GT71.fov_width_deg * scale, rel=0.03)
    assert side == pytest.approx(GT71.fov_height_deg * scale, rel=0.03)
    # North up, east left: the +height (top) edge is above the anchor on screen.
    assert points[s // 2][1] < outline.anchor_px[1]
    anchor = renderer.screen_position(m31, W, H)
    assert outline.anchor_px[0] == pytest.approx(anchor.x(), abs=0.5)
    assert outline.anchor_px[1] == pytest.approx(anchor.y(), abs=0.5)
    render(renderer)


@qt
def test_fov_anchor_sits_exactly_on_the_object_in_the_horizon_frame(scene):
    from aio_astro.gui.fov_frame import FovFrame, frame_color

    renderer = make_renderer(scene)
    m42 = find(scene, "M42")
    renderer.highlight = m42.identifier
    centre_view(renderer, m42, 3.0, ViewFrame.HORIZON)
    renderer.fov_frames = [FovFrame(GT71, frame_color(1))]
    (outline,) = renderer.fov_outlines(W, H)
    point = renderer.screen_position(m42, W, H)
    assert outline.anchor_px[0] == pytest.approx(point.x(), abs=0.05)
    assert outline.anchor_px[1] == pytest.approx(point.y(), abs=0.05)


@qt
def test_alt_az_frames_follow_the_parallactic_angle(scene):
    renderer = make_renderer(scene)
    m31 = find(scene, "M31")
    anchor = np.asarray(scene.icrs_xyz[renderer.by_id[m31.identifier]])
    renderer.fov_rotation_deg = 10.0
    assert renderer.fov_position_angle_deg(GT71, anchor) == pytest.approx(10.0)
    assert Mounting(SEESTAR_ALT_AZ.mounting) is Mounting.ALT_AZ
    zenith = np.asarray(scene.horizon_to_icrs)[:, 2]
    lst, latitude = (float(v[0]) for v in radec(zenith[None, :]))
    ra, dec = (float(v[0]) for v in radec(anchor[None, :]))
    expected = (float(parallactic_angle_deg(lst - ra, dec, latitude)) + 10.0) % 360.0
    actual = renderer.fov_position_angle_deg(SEESTAR_ALT_AZ, anchor)
    assert (actual - expected + 180.0) % 360.0 - 180.0 == pytest.approx(0.0, abs=0.2)


@qt
def test_fov_anchor_modes(scene):
    from aio_astro.gui.fov_frame import FovFrame, frame_color

    renderer = make_renderer(scene)
    renderer.fov_frames = [FovFrame(PLANETARY, frame_color(2))]
    m31 = find(scene, "M31")
    renderer.highlight = m31.identifier
    centre_view(renderer, m31, 2.0)
    port = renderer.viewport(W, H)
    icrs, exact = renderer.fov_anchor_vectors(port)
    assert exact is not None
    np.testing.assert_allclose(icrs, scene.icrs_xyz[renderer.by_id[m31.identifier]])
    renderer.fov_anchor = Target("Mount", 1.0, 40.0)
    icrs, exact = renderer.fov_anchor_vectors(port)
    assert exact is None
    np.testing.assert_allclose(icrs, radec_vectors(15.0, 40.0)[0])
    renderer.fov_follow_view = True
    icrs, _ = renderer.fov_anchor_vectors(port)
    np.testing.assert_allclose(icrs, port.to_icrs(port.view.center_vector()[None, :])[0])
    renderer.show_fov = False
    assert renderer.fov_outlines(W, H) == []


@qt
def test_large_outline_is_kept_while_the_view_is_inside_it(scene):
    renderer = make_renderer(scene)
    renderer.show_below = True
    lmc = find(scene, "Large Magellanic Cloud")
    renderer.highlight = lmc.identifier
    row = renderer.by_id[lmc.identifier]
    view = ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC)
    for offset in (0.0, 3.0, 4.0):
        centre = radec_vectors(lmc.target.ra_hours * 15.0, lmc.target.dec_degrees + offset)[0]
        renderer.view = center_on(view, centre, renderer.zoom_for_field(1.0, W, H, view))
        drawn = renderer._visible_catalog(renderer.viewport(W, H))
        assert row in drawn.indices, f"LMC outline dropped {offset}° from its centre"


@qt
def test_small_frames_get_a_visible_marker_and_name(scene):
    from aio_astro.gui.chart_render import (
        FOV_MARKER_MIN_PX,
        fov_marker_rect,
        fov_marker_text,
    )
    from aio_astro.gui.fov_frame import FovFrame, frame_color

    renderer = make_renderer(scene)  # Whole-sky home view.
    renderer.fov_frames = [FovFrame(PLANETARY, frame_color(0)), FovFrame(GT71, frame_color(1))]
    tiny, gt71 = renderer.fov_outlines(W, H)
    box = fov_marker_rect(tiny)
    assert box is not None and max(box.width(), box.height()) == pytest.approx(FOV_MARKER_MIN_PX)
    assert box.center().x() == pytest.approx(float(tiny.anchor_px[0]))
    assert box.center().y() == pytest.approx(float(tiny.anchor_px[1]))
    assert fov_marker_text(PLANETARY).endswith("…") and len(fov_marker_text(PLANETARY)) <= 24
    assert fov_marker_text(GT71) == GT71.name[:23].rstrip() + "…"
    centre_view(renderer, find(scene, "M31"), 8.0)
    renderer.highlight = find(scene, "M31").identifier
    big = renderer.fov_outlines(W, H)[1]
    assert fov_marker_rect(big) is None, "a frame large enough for its label needs no marker"
    renderer.view = ViewState()
    renderer.highlight = None
    renderer.fov_frames = [FovFrame(PLANETARY, frame_color(0))]
    with_marker = pixels(render(renderer)).copy()  # Own the pixels: the QImage is temporary.
    renderer.fov_frames = []
    without = pixels(render(renderer)).copy()
    changed = np.any(with_marker[..., :3] != without[..., :3], axis=2)
    ys, xs = np.nonzero(changed)
    assert len(xs) > 40, "the marker and its label must be drawn"
    assert abs(np.median(ys) - float(tiny.anchor_px[1])) < 20


@qt
def test_frame_conversion_keeps_the_centre_and_home_view_shows_the_zenith(scene):
    renderer = make_renderer(scene)
    renderer.view = ViewState(ViewFrame.HORIZON, Projection.STEREOGRAPHIC, 135.0, 40.0, 3.0)
    before = renderer.sky_at(_centre(), W, H)[0]
    renderer.view = renderer.converted_view(ViewFrame.EQUATORIAL)
    after = renderer.sky_at(_centre(), W, H)[0]
    assert np.linalg.norm(before - after) < 1e-9
    home = renderer.home_view()
    assert home.frame == ViewFrame.EQUATORIAL and home.zoom == 1.0
    renderer.view = home
    _, horizon = renderer.sky_at(_centre(), W, H)
    assert horizon[2] == pytest.approx(1.0, abs=1e-9)


def _centre():
    from PySide6.QtCore import QPointF

    return QPointF(W / 2, H / 2)


@qt
def test_planetary_zoom_draws_jupiter_at_its_true_size(scene):
    renderer = make_renderer(scene)
    jupiter = next(o for o in renderer.body_objects() if o.target.name == "Jupiter")
    renderer.highlight = jupiter.identifier
    centre_view(renderer, jupiter, 0.1)
    render(renderer)
    (body,) = [item for item in renderer._drawn_bodies if item[0].identifier == jupiter.identifier]
    diameter_px = 2 * body[3]
    expected = renderer.body("Jupiter").angular_diameter_arcsec / 3600.0
    assert diameter_px == pytest.approx(expected * renderer.viewport(W, H).px_per_deg, rel=0.01)


@qt
def test_phase_path_area_equals_the_illuminated_fraction(qapp):
    from aio_astro.gui.atlas_symbols import phase_path

    radius = 100.0
    for fraction in (0.0, 0.1, 0.25, 0.5, 0.75, 0.93, 1.0):
        area = 0.0
        for polygon in phase_path(radius, fraction).toFillPolygons():
            xy = np.array([(p.x(), p.y()) for p in polygon]).reshape(-1, 2)
            x, y = xy[:, 0], xy[:, 1]
            area += 0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))
        # Half disc ± half the terminator ellipse: exactly k·πr² for illuminated fraction k.
        assert area / (np.pi * radius**2) == pytest.approx(fraction, abs=0.01), fraction


@qt
def test_set_scene_is_atomic_when_the_scene_is_broken(scene):
    renderer = make_renderer(scene)
    render(renderer)
    broken = SimpleNamespace(objects=scene.objects, bodies=(object(),))
    with pytest.raises(AttributeError):
        renderer.set_scene(broken)
    assert renderer.scene is scene
    assert {o.target.name for o in renderer.body_objects()} == {b.name for b in scene.bodies}
    render(renderer)


@qt
def test_solved_footprint_and_mount_marker_draw(scene):
    from aio_astro.sky.coordinates import Horizontal

    renderer = make_renderer(scene)
    m31 = find(scene, "M31")
    centre_view(renderer, m31, 4.0)
    before = pixels(render(renderer)).copy()
    ra, dec = m31.target.ra_hours * 15.0, m31.target.dec_degrees
    square = np.array([(ra - 1, dec - 1), (ra + 1, dec - 1), (ra + 1, dec + 1), (ra - 1, dec + 1)])
    renderer.solved_footprint = square
    renderer.mount_target = m31.target
    index = renderer.by_id[m31.identifier]
    renderer.mount_position = Horizontal(
        float(scene.altitudes[index]), float(scene.azimuths[index])
    )
    after = pixels(render(renderer))
    assert np.abs(after.astype(int) - before).sum() > 0


# --- Widget --------------------------------------------------------------------------------------


@pytest.fixture
def chart(scene):
    from aio_astro.gui.chart import SkyChart

    widget = SkyChart()
    widget.resize(900, 640)
    widget.set_scene(scene)
    widget.grab()  # paint once so hit testing has drawn positions
    yield widget
    widget.close()
    widget.deleteLater()


class Recorder:
    def __init__(self, signal) -> None:
        self.calls: list[tuple] = []
        signal.connect(lambda *args: self.calls.append(args))


@qt
def test_chart_keeps_the_public_api(chart, scene):
    from PySide6.QtCore import QPointF

    renderer = chart.renderer
    for name in (
        "scene",
        "by_id",
        "highlight",
        "show_milky_way",
        "show_constellations",
        "show_grid",
        "show_below",
        "star_limit",
        "dso_limit",
        "mount_position",
        "solved_footprint",
        "view",
        "fov_frames",
        "fov_rotation_deg",
        "fov_anchor",
        "mount_target",
    ):
        assert hasattr(renderer, name), name
    polaris = find(scene, "Polaris")
    chart.set_highlight(polaris)
    assert renderer.highlight == polaris.identifier
    point = chart.screen_position(polaris)
    assert renderer.hit(QPointF(point)) is not None
    assert chart.zoom == 1.0


@qt
def test_chart_view_changes_emit_signals(chart, scene):
    zooms, views = Recorder(chart.view_changed), Recorder(chart.view_state_changed)
    m31 = find(scene, "M31")
    chart.center_on(m31)
    assert chart.zoom == 3.0
    point = chart.screen_position(m31)
    assert point.x() == pytest.approx(chart.width() / 2, abs=0.01)
    assert point.y() == pytest.approx(chart.height() / 2, abs=0.01)
    chart.set_projection(Projection.STEREOGRAPHIC)
    chart.set_frame(ViewFrame.EQUATORIAL)
    # The frame switch keeps the chart's centre point; the object's exact Astropy horizon
    # position and the fitted frame rotation differ by under a minute of arc (< 1 px here).
    point = chart.screen_position(m31)
    assert point.x() == pytest.approx(chart.width() / 2, abs=1.0)
    assert point.y() == pytest.approx(chart.height() / 2, abs=1.0)
    chart.reset_view()
    assert chart.view.zoom == 1.0
    assert zooms.calls and views.calls
    assert views.calls[-1][0] == chart.view


@qt
def test_center_on_field_takes_icrs_radec(chart, scene):
    m31 = find(scene, "M31")
    ra, dec = m31.target.ra_hours * 15.0, m31.target.dec_degrees
    half = 0.4
    offsets = np.linspace(-half, half, 17)
    outline = np.concatenate(
        [
            np.column_stack((ra + offsets / cos(radians(dec)), np.full(17, dec - half))),
            np.column_stack((ra + offsets / cos(radians(dec)), np.full(17, dec + half))),
        ]
    )
    chart.center_on_field(outline)
    centre = chart.sky_position(_widget_centre(chart))
    assert centre.ra_deg == pytest.approx(ra, abs=0.05)
    assert centre.dec_deg == pytest.approx(dec, abs=0.05)
    assert chart.zoom >= 3.0


def _widget_centre(chart):
    from PySide6.QtCore import QPointF

    return QPointF(chart.width() / 2, chart.height() / 2)


@qt
def test_zoom_to_fov_fills_seventy_percent_of_the_short_side(chart, scene):
    from aio_astro.gui.chart_render import FOV_FILL
    from aio_astro.gui.fov_frame import FovFrame, frame_color

    m31 = find(scene, "M31")
    chart.set_highlight(m31)
    chart.set_frame(ViewFrame.EQUATORIAL)
    chart.renderer.fov_frames = [FovFrame(GT71, frame_color(0))]
    chart.zoom_to_fov(GT71)
    (outline,) = chart.renderer.fov_outlines(chart.width(), chart.height())
    span = np.ptp(np.concatenate(outline.pieces), axis=0)
    short = min(chart.width(), chart.height())
    assert max(span) == pytest.approx(FOV_FILL * short, rel=0.03)
    assert outline.anchor_px[0] == pytest.approx(chart.width() / 2, abs=0.5)
    chart.zoom_to_fov(PLANETARY)
    assert chart.zoom > 100


def _send_mouse(chart, kind, point, button, buttons, modifiers=None):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    event = QMouseEvent(
        kind,
        QPointF(point),
        chart.mapToGlobal(QPointF(point)),
        button,
        buttons,
        modifiers or Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(chart, event)


@qt
def test_drag_grabs_the_sky_under_the_cursor(chart):
    from PySide6.QtCore import QEvent, QPointF, Qt

    chart.set_view(ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC, 60.0, 30.0, 4.0))
    start, end = QPointF(400, 300), QPointF(520, 360)
    grabbed = chart.sky_position(start)
    left = Qt.MouseButton.LeftButton
    _send_mouse(chart, QEvent.Type.MouseButtonPress, start, left, left)
    _send_mouse(chart, QEvent.Type.MouseMove, QPointF(460, 330), Qt.MouseButton.NoButton, left)
    _send_mouse(chart, QEvent.Type.MouseMove, end, Qt.MouseButton.NoButton, left)
    _send_mouse(chart, QEvent.Type.MouseButtonRelease, end, left, Qt.MouseButton.NoButton)
    moved = chart.sky_position(end)
    assert moved.ra_deg == pytest.approx(grabbed.ra_deg, abs=1e-3)
    assert moved.dec_deg == pytest.approx(grabbed.dec_deg, abs=1e-3)


@qt
def test_double_click_centres_and_zooms(chart):
    from PySide6.QtCore import QEvent, QPointF, Qt

    chart.set_view(ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC, 60.0, 30.0, 4.0))
    chart.grab()
    point = QPointF(250, 200)
    target = chart.sky_position(point)
    obj = chart.renderer.hit(point)
    left = Qt.MouseButton.LeftButton
    _send_mouse(chart, QEvent.Type.MouseButtonDblClick, point, left, left)
    assert chart.zoom == pytest.approx(8.0)
    centre = chart.sky_position(_widget_centre(chart))
    if obj is None:
        assert centre.ra_deg == pytest.approx(target.ra_deg, abs=1e-3)
        assert centre.dec_deg == pytest.approx(target.dec_deg, abs=1e-3)
    _send_mouse(
        chart, QEvent.Type.MouseButtonDblClick, _widget_centre(chart), left, left,
        Qt.KeyboardModifier.ShiftModifier,
    )  # fmt: skip
    assert chart.zoom == pytest.approx(4.0)


@qt
def test_wheel_zooms_about_the_cursor(chart):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    chart.set_view(ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC, 60.0, 30.0, 4.0))
    cursor = QPointF(300, 220)
    before = chart.sky_position(cursor)
    event = QWheelEvent(
        cursor,
        chart.mapToGlobal(cursor),
        QPoint(),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(chart, event)
    assert chart.zoom == pytest.approx(4.0 * 1.2)
    after = chart.sky_position(cursor)
    assert after.ra_deg == pytest.approx(before.ra_deg, abs=1e-3)
    assert after.dec_deg == pytest.approx(before.dec_deg, abs=1e-3)


@qt
def test_keyboard_pans_zooms_resets_and_centres(chart, scene):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    def press(key):
        QApplication.sendEvent(
            chart, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        )

    chart.set_view(ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC, 60.0, 30.0, 4.0))
    press(Qt.Key.Key_Plus)
    assert chart.zoom == pytest.approx(5.0)
    press(Qt.Key.Key_Minus)
    assert chart.zoom == pytest.approx(4.0)
    centre = chart.view.center_lon_deg
    press(Qt.Key.Key_Left)
    assert chart.view.center_lon_deg != pytest.approx(centre)
    press(Qt.Key.Key_Up)
    m31 = find(scene, "M31")
    chart.set_highlight(m31)
    press(Qt.Key.Key_C)
    point = chart.screen_position(m31)
    assert point.x() == pytest.approx(chart.width() / 2, abs=0.01)
    press(Qt.Key.Key_0)
    assert chart.zoom == 1.0
    press(Qt.Key.Key_Home)
    assert chart.zoom == 1.0


@qt
def test_hover_and_cursor_signals(chart, scene):
    from PySide6.QtCore import QEvent, QPointF, Qt

    from aio_astro.gui.chart import ChartPosition

    hovered, cursor = Recorder(chart.hovered), Recorder(chart.cursor_moved)
    polaris = find(scene, "Polaris")
    point = chart.screen_position(polaris)
    nothing = Qt.MouseButton.NoButton
    _send_mouse(chart, QEvent.Type.MouseMove, point, nothing, nothing)
    assert hovered.calls[-1][0].identifier == polaris.identifier
    position = cursor.calls[-1][0]
    assert isinstance(position, ChartPosition)
    assert position.dec_deg == pytest.approx(polaris.target.dec_degrees, abs=0.5)
    assert position.alt_deg == pytest.approx(SITE.latitude, abs=1.5)
    image = chart.grab()  # paints the hover card
    assert not image.isNull()
    _send_mouse(chart, QEvent.Type.MouseMove, QPointF(4, 4), nothing, nothing)
    assert hovered.calls[-1][0] is None
    assert cursor.calls[-1][0].alt_deg < 0  # the default chart's corners lie below the horizon
    chart.set_view(ViewState(ViewFrame.HORIZON, Projection.EQUIDISTANT, 0.0, 90.0, 0.5))
    _send_mouse(chart, QEvent.Type.MouseMove, QPointF(4, 4), nothing, nothing)
    assert cursor.calls[-1][0] is None  # beyond the antipode: no sky under the cursor
    from PySide6.QtWidgets import QApplication

    QApplication.sendEvent(chart, QEvent(QEvent.Type.Leave))
    assert cursor.calls[-1][0] is None


@qt
def test_right_click_menus(chart, scene):
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtWidgets import QApplication

    objects, sky = Recorder(chart.context_requested), Recorder(chart.sky_context_requested)
    selected = Recorder(chart.selected)
    polaris = find(scene, "Polaris")
    point = chart.screen_position(polaris).toPoint()
    QApplication.sendEvent(
        chart,
        QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, chart.mapToGlobal(point)),
    )
    assert objects.calls[-1][0].identifier == polaris.identifier
    assert selected.calls[-1][0].identifier == polaris.identifier
    chart.set_view(ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC, 60.0, -60.0, 50.0))
    chart.grab()
    empty = QPoint(chart.width() // 2, chart.height() // 2)
    assert chart.renderer.hit(QPointF(empty)) is None
    QApplication.sendEvent(
        chart,
        QContextMenuEvent(QContextMenuEvent.Reason.Mouse, empty, chart.mapToGlobal(empty)),
    )
    target, global_pos = sky.calls[-1]
    assert isinstance(target, Target) and target.name == "Chart position"
    assert target.ra_hours * 15.0 == pytest.approx(60.0, abs=1e-3)
    assert target.dec_degrees == pytest.approx(-60.0, abs=1e-3)
    assert global_pos == chart.mapToGlobal(empty)


@qt
def test_paint_errors_are_contained_logged_once_and_shown(chart, caplog, monkeypatch):
    def broken(painter, rect):
        painter.save()
        painter.translate(40, 40)
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(chart.renderer, "paint", broken)
    with caplog.at_level(logging.ERROR, logger="aio_astro.gui.chart"):
        first = chart.grab()
        chart.repaint()
        second = chart.grab()
    assert not first.isNull() and not second.isNull()
    assert chart.paint_error is not None and "renderer exploded" in chart.paint_error
    records = [r for r in caplog.records if r.name == "aio_astro.gui.chart"]
    assert len(records) == 1 and records[0].exc_info is not None
    # The message replaces the half-drawn chart: the image is not a flat fill.
    data = pixels(second.toImage())
    assert data[..., :3].std() > 1.0
    monkeypatch.undo()
    chart.grab()
    assert chart.paint_error is None


@qt
def test_chart_paints_the_former_milky_way_seam_view(chart):
    chart.set_view(ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC, 180.0, 45.0, 50.0))
    chart.grab()
    assert chart.paint_error is None, chart.paint_error
    renderer = chart.renderer
    renderer.view = ViewState(ViewFrame.EQUATORIAL, Projection.STEREOGRAPHIC, 180.0, 45.0, 50.0)
    render(renderer)  # 1200 × 800 as well
    for size in ((640, 480), (1180, 820), (1440, 900)):
        render(renderer, *size)


@qt
def test_failed_paint_leaves_nothing_hittable_from_the_previous_view(chart, scene, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    polaris = find(scene, "Polaris")
    point = chart.screen_position(polaris)
    assert chart.renderer.hit(point).identifier == polaris.identifier
    objects, sky = Recorder(chart.context_requested), Recorder(chart.sky_context_requested)
    selected = Recorder(chart.selected)

    def broken(painter, rect):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(chart.renderer, "paint", broken)
    chart.grab()
    assert chart.paint_error is not None
    assert chart.renderer.hit(point) is None
    pos = point.toPoint()
    QApplication.sendEvent(
        chart, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, chart.mapToGlobal(pos))
    )
    QTest.mouseClick(chart, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pos)
    assert not objects.calls and not sky.calls and not selected.calls
    monkeypatch.undo()
    chart.grab()
    assert chart.paint_error is None
    assert chart.renderer.hit(point).identifier == polaris.identifier


@qt
def test_paint_error_log_rate_limits_distinct_errors(qapp, caplog):
    from aio_astro.gui.chart import PaintErrorLog

    log = PaintErrorLog(limit=2)
    with caplog.at_level(logging.ERROR, logger="aio_astro.gui.chart"):
        assert log.report(ValueError("a"))
        assert not log.report(ValueError("a"))
        assert log.report(KeyError("b"))
        assert not log.report(TypeError("c"))
    assert log.suppressed == 1
    assert len([r for r in caplog.records if r.name == "aio_astro.gui.chart"]) == 2
