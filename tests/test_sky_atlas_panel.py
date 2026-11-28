"""Sky atlas integration: text helpers, object nights, the panel and paint safety.

Widget tests need a QApplication, which must not share a process with tests that create a
QGuiApplication, so ``test_sky_atlas_panel_in_separate_qt_process`` re-runs this module in a
child pytest process; tests marked ``qt`` run only there.
"""

import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from aio_astro.domain.models import Observatory, Target
from aio_astro.sky.catalog import CatalogObject, load_catalog
from aio_astro.sky.ephemeris import body_target, night_for
from aio_astro.sky.planner import altitude_curve

_CHILD_ENV = "AIO_ASTRO_SKY_ATLAS_CHILD"
_CHILD = os.environ.get(_CHILD_ENV) == "1"
qt = pytest.mark.skipif(not _CHILD, reason="runs in the separate Qt process")
LONDON = Observatory(51.4769, 0.0, 46.0)
ZONE = ZoneInfo("Europe/London")


@pytest.fixture(scope="module")
def night():
    return night_for(LONDON, date(2026, 11, 17), ZONE)


def catalog_object(name: str) -> CatalogObject:
    return next(obj for obj in load_catalog() if name in obj.aliases or obj.target.name == name)


@pytest.mark.skipif(_CHILD, reason="this is the parent launcher")
def test_sky_atlas_panel_in_separate_qt_process(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", __file__],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            "AIO_ASTRO_CONFIG_DIR": str(tmp_path),
            _CHILD_ENV: "1",
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert " passed" in result.stdout and "failed" not in result.stdout
    assert not any(tmp_path.iterdir()), "the panel must not write configuration files"


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    from aio_astro.gui.theme import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


# --- Pure helpers -------------------------------------------------------------------------


def test_sexagesimal_formatting_rounds_and_signs():
    from aio_astro.gui.sky import format_dec, format_ra

    assert format_ra(10.6848) == "00h 42m 44.4s"
    assert format_ra(359.99999) == "00h 00m 00.0s"
    assert format_ra(-15.0) == "23h 00m 00.0s"
    assert format_dec(41.2691) == "+41° 16′ 09″"
    assert format_dec(-0.5) == "−00° 30′ 00″"
    assert format_dec(-89.99999) == "−90° 00′ 00″"


def test_chart_position_object_and_cursor_text():
    from aio_astro.gui.chart import ChartPosition
    from aio_astro.gui.sky import (
        CHART_POSITION_KIND,
        body_name,
        chart_position_object,
        cursor_text,
        is_sun,
    )

    obj = chart_position_object(Target("Chart position", 5.5, -5.25))
    assert obj.kind == CHART_POSITION_KIND and obj.identifier.startswith("CHART:")
    assert obj.pm_ra == 0 and obj.magnitude is None
    assert body_name(obj) is None and not is_sun(obj)
    assert "Move over" in cursor_text(None)
    text = cursor_text(ChartPosition(83.82, -5.39, 30.25, 181.0))
    assert text == "RA 05h 35m 16.8s · Dec −05° 23′ 24″ · Alt +30.2° · Az 181.0°"


def test_object_night_for_m31_matches_independent_curve(night):
    from aio_astro.gui.sky_controller import object_night

    m31 = catalog_object("M31")
    result = object_night(m31, LONDON, night)
    expected = altitude_curve(m31.target, LONDON, night.samples)
    keep = np.isin(np.array([t.timestamp() for t in night.samples]),
                   [t.timestamp() for t in result.times])  # fmt: skip
    assert np.allclose(result.altitude_deg, expected[keep])
    assert result.always_up and not result.never_up  # Circumpolar at 51.5° N.
    assert result.rise is None and result.setting is None
    assert result.culminates and 75 < result.highest_altitude_deg < 81
    local = result.highest.astimezone(ZONE)
    assert local.date() == date(2026, 11, 17) and 20 <= local.hour <= 21
    assert result.times[0] <= night.sunset and result.times[-1] >= night.sunrise
    assert len(result.sun_altitude_deg) == len(result.times) == len(result.altitude_deg)


def test_object_night_crossings_bracket_zero(night):
    from aio_astro.gui.sky_controller import object_night

    orion = catalog_object("M42")
    result = object_night(orion, LONDON, night)
    assert result.rise is not None and result.setting is not None
    for when in (result.rise, result.setting):
        altitude = altitude_curve(orion.target, LONDON, [when])[0]
        assert abs(altitude) < 0.1, (when, altitude)


def test_object_night_for_bodies_uses_ephemeris(night):
    from aio_astro.gui.atlas_symbols import BODY_PREFIX
    from aio_astro.gui.sky_controller import object_altitudes

    def body(name: str) -> CatalogObject:
        target = body_target(name, LONDON, night.samples[0])
        return CatalogObject(target, "Planet", None, identifier=f"{BODY_PREFIX}{name}")

    assert np.array_equal(object_altitudes(body("Moon"), LONDON, night), night.moon_altitude_deg)
    assert np.array_equal(object_altitudes(body("Sun"), LONDON, night), night.sun_altitude_deg)
    jupiter = object_altitudes(body("Jupiter"), LONDON, night)
    check = [night.samples[60], night.samples[200]]
    exact = [
        altitude_curve(body_target("Jupiter", LONDON, when), LONDON, [when])[0] for when in check
    ]
    assert np.allclose([jupiter[60], jupiter[200]], exact, atol=0.3)


def test_object_night_text_orders_events():
    from aio_astro.gui.sky import object_night_text
    from aio_astro.gui.sky_controller import ObjectNight

    start = datetime(2026, 11, 17, 12, tzinfo=UTC)
    common = dict(
        night=None,
        times=(start, start + timedelta(hours=1)),
        altitude_deg=np.zeros(2),
        sun_altitude_deg=np.zeros(2),
        moon_altitude_deg=np.zeros(2),
        highest=start + timedelta(hours=9),
        highest_altitude_deg=52.4,
        culminates=True,
    )
    text = object_night_text(
        ObjectNight(
            rise=start + timedelta(hours=10, minutes=56),
            setting=start + timedelta(hours=1, minutes=18),
            always_up=False,
            never_up=False,
            **common,
        ),
        ZONE,
    )
    assert text == "Sets 13:18 · Rises 22:56 · Transits 21:00 at 52°"
    never = ObjectNight(rise=None, setting=None, always_up=False, never_up=True, **common)
    assert object_night_text(never, ZONE) == "Below the horizon all night"


# --- Widgets -----------------------------------------------------------------------------------


@qt
@pytest.mark.parametrize(
    ("module", "name"),
    [
        ("aio_astro.gui.altitude_plot", "AltitudePlot"),
        ("aio_astro.gui.focusing", "FocusCurve"),
        ("aio_astro.gui.guiding", "GuideGraph"),
    ],
)
def test_plot_widgets_survive_paint_errors(qapp, module, name, caplog):
    import importlib

    widget = getattr(importlib.import_module(module), name)()
    widget.resize(320, 240)

    def broken(painter):
        painter.drawLine(0, 0, 10, 10)
        raise RuntimeError("forced paint failure")

    widget._paint = broken
    for _ in range(3):
        image = widget.grab()
        widget.repaint()
    assert not image.isNull()
    records = [r for r in caplog.records if "paint failed" in r.getMessage()]
    assert len(records) == 1, "each distinct error is logged once"
    assert widget.paint_errors.message(RuntimeError("forced paint failure")).startswith("The ")
    del widget._paint
    assert not widget.grab().isNull()


@qt
def test_panel_layers_time_bar_and_aliases(qapp):
    from aio_astro.gui.sky import LAYERS, SkyPanel

    panel = SkyPanel()
    renderer = panel.chart.renderer
    assert set(panel.layer_boxes) == {key for key, _ in LAYERS}
    for key, action in panel.layer_boxes.items():
        before = getattr(renderer, key)
        assert action.isChecked() == before
        action.setChecked(not before)
        assert getattr(renderer, key) is (not before)
    panel.magnitude.setValue(8.5)
    assert renderer.star_limit == 8.5
    assert panel.latitude is panel.site_panel.latitude
    panel.set_site(Observatory(40.0, -3.5, 650.0))
    site, when = panel.inputs()
    assert (site.latitude, site.longitude, site.elevation_m) == (40.0, -3.5, 650.0)
    assert panel.live.isChecked() and abs((when - datetime.now(UTC)).total_seconds()) < 5
    changes = []
    panel.time_changed.connect(lambda: changes.append(1))
    panel.time_steps[60].click()
    assert not panel.live.isChecked() and panel.date.isEnabled()
    stepped = panel.inputs()[1]
    assert abs((stepped - datetime.now(UTC)).total_seconds() - 3600) < 90
    panel.time_steps[-10].click()
    assert abs((panel.inputs()[1] - stepped).total_seconds() + 600) < 1
    panel.time_steps[0].click()
    assert panel.live.isChecked() and not panel.date.isEnabled()
    panel._time_timer.timeout.emit()
    assert changes
    assert "UTC" in panel.date.text() and panel.local_time.text()


@qt
def test_frame_projection_and_frames_reach_the_renderer(qapp):
    from aio_astro.gui.sky import SkyPanel
    from aio_astro.sky.projection import Projection, ViewFrame

    panel = SkyPanel()
    panel.frame.setCurrentIndex(panel.frame.findData(ViewFrame.EQUATORIAL.value))
    assert panel.chart.view.frame is ViewFrame.EQUATORIAL
    panel.projection.setCurrentIndex(panel.projection.findData(Projection.STEREOGRAPHIC.value))
    assert panel.chart.view.projection is Projection.STEREOGRAPHIC
    panel.chart.set_frame(ViewFrame.HORIZON)
    assert panel.frame.currentData() == ViewFrame.HORIZON.value
    from aio_astro.domain.optics import DEFAULT_TRAINS

    panel.set_trains(DEFAULT_TRAINS)
    assert panel.tonight.train.count() == len(DEFAULT_TRAINS) + 1
    assert not panel.zoom_frame.isEnabled()
    item = panel.fov_panel.trains.item(2)
    from PySide6.QtCore import Qt

    item.setCheckState(Qt.CheckState.Checked)
    assert [f.train.name for f in panel.chart.renderer.fov_frames] == [DEFAULT_TRAINS[2].name]
    assert panel.zoom_frame.isEnabled()
    panel.fov_panel.rotation.setValue(30)
    assert panel.chart.renderer.fov_rotation_deg == 30
    view = panel.fov_panel.anchor.findData("view")
    panel.fov_panel.anchor.setCurrentIndex(view)
    assert panel.chart.renderer.fov_follow_view
    mount = Target("Mount pointing", 1.0, 20.0)
    panel.show_mount(None, "Simulated mount", None, mount)
    panel.fov_panel.anchor.setCurrentIndex(panel.fov_panel.anchor.findData("mount"))
    assert panel.chart.renderer.fov_anchor == mount and not panel.chart.renderer.fov_follow_view
    panel.show_mount(None, "", None, None)
    assert panel.fov_panel.anchor_mode() == "selected"
    assert panel.chart.renderer.fov_anchor is None and panel.chart.renderer.mount_target is None


@qt
def test_sun_menu_is_disabled_and_bodies_are_listed(qapp):
    from aio_astro.gui.atlas_symbols import body_object
    from aio_astro.gui.sky import SUN_REASON, SkyPanel
    from aio_astro.sky.ephemeris import body_position

    panel = SkyPanel()
    panel.set_mount_actions(True, True, "")
    when = datetime(2026, 11, 17, 22, tzinfo=UTC)
    sun = body_object(body_position("Sun", LONDON, when))
    jupiter = body_object(body_position("Jupiter", LONDON, when))
    actions = {a.objectName(): a for a in panel.target_menu(sun).actions()}
    assert not actions["slew"].isEnabled() and not actions["sync"].isEnabled()
    assert not actions["use"].isEnabled() and actions["reason"].text() == SUN_REASON
    actions = {a.objectName(): a for a in panel.target_menu(jupiter).actions()}
    assert actions["slew"].isEnabled() and actions["sync"].isEnabled()
    assert actions["use"].isEnabled() and "reason" not in actions
    chosen = []
    panel.target_chosen.connect(chosen.append)
    panel.select_object(sun)
    assert not panel.use_target.isEnabled()
    panel.use_target.click()
    panel.select_object(jupiter)
    assert panel.use_target.isEnabled() and "Topocentric" in panel.details.text()
    panel.use_target.click()
    assert [target.name for target in chosen] == ["Jupiter"]


@qt
def test_catalog_model_lists_bodies_first(qapp):
    from aio_astro.gui.atlas_symbols import body_object
    from aio_astro.gui.catalog_model import CatalogModel
    from aio_astro.sky.scene import build_scene

    objects = tuple(load_catalog()[:50])
    scene = build_scene(objects, LONDON, datetime(2026, 11, 17, 22, tzinfo=UTC))
    bodies = [body_object(body) for body in scene.bodies if body.name == "Jupiter"]
    model = CatalogModel()
    model.replace(scene, [3, 7], bodies)
    assert model.rowCount() == 3
    from PySide6.QtCore import Qt

    first = model.index(0, 0)
    assert first.data(Qt.ItemDataRole.UserRole).identifier == "BODY:Jupiter"
    jupiter = next(body for body in scene.bodies if body.name == "Jupiter")
    assert first.data() == f"Jupiter   {jupiter.altitude_deg:+.1f}°"
    assert model.index(1, 0).data(Qt.ItemDataRole.UserRole) is objects[3]
    assert model.index(2, 0).data(Qt.ItemDataRole.ToolTipRole).startswith(objects[7].kind)


@qt
def test_menus_refuse_targets_near_the_current_sun_and_sync_to_chart_positions(qapp):
    from aio_astro.gui.sky import SYNC_CHART_POSITION_REASON, SkyPanel, chart_position_object
    from aio_astro.services.solar_safety import SOLAR_AVOIDANCE_DEG

    panel = SkyPanel()
    panel.set_mount_actions(True, True, "")
    day = datetime(2026, 11, 18, 12, tzinfo=UTC)
    sun = body_target("Sun", LONDON, day)
    panel.set_current_sun(sun)

    def actions(obj):
        return {a.objectName(): a for a in panel.target_menu(obj).actions()}

    on_sun = chart_position_object(Target("Chart position", sun.ra_hours, sun.dec_degrees + 0.05))
    menu = actions(on_sun)
    assert not menu["slew"].isEnabled() and not menu["sync"].isEnabled()
    assert not menu["use"].isEnabled()
    assert f"Within {SOLAR_AVOIDANCE_DEG:g}°" in menu["reason"].text()
    star = CatalogObject(Target("Near-Sun star", sun.ra_hours, sun.dec_degrees + 5), "Star", 3.0)
    assert not actions(star)["slew"].isEnabled() and not actions(star)["use"].isEnabled()
    panel.select_object(star)
    assert not panel.use_target.isEnabled() and "Sun" in panel.use_target.toolTip()

    far = Target("Chart position", (sun.ra_hours + 12) % 24, -sun.dec_degrees)
    menu = actions(chart_position_object(far))
    assert menu["slew"].isEnabled() and menu["use"].isEnabled()
    assert not menu["sync"].isEnabled(), "a mouse-picked point cannot have been centred"
    assert menu["sync_reason"].text() == SYNC_CHART_POSITION_REASON
    polaris = catalog_object("Polaris")
    menu = actions(polaris)
    assert menu["slew"].isEnabled() and menu["sync"].isEnabled() and "sync_reason" not in menu


@qt
def test_best_time_centre_waits_for_the_scene_at_that_time(qapp):
    from types import SimpleNamespace

    from aio_astro.gui.sky import SkyPanel
    from aio_astro.sky.scene import build_scene
    from aio_astro.sky.search import CatalogIndex

    m31 = catalog_object("M31")
    objects = (m31, *load_catalog()[:200])
    index = CatalogIndex(objects)
    panel = SkyPanel()
    panel.resize(1200, 800)
    panel.show()
    old = datetime(2026, 11, 17, 18, tzinfo=UTC)
    best = datetime(2026, 11, 17, 23, 41, 7, 400000, tzinfo=UTC)
    panel.show_scene(build_scene(objects, LONDON, old), index)
    panel.show_planned_at_best_time(SimpleNamespace(obj=m31, best_time=best))
    # A refresh that started before the time change finishes first, at the old time.
    panel.show_scene(build_scene(objects, LONDON, old), index)
    assert panel._centre_pending is not None
    qapp.processEvents()
    when = panel.inputs()[1]
    assert abs((when - best).total_seconds()) <= 1
    panel.show_scene(build_scene(objects, LONDON, when), index)
    assert panel._centre_pending is None
    point = panel.chart.screen_position(m31)
    assert point is not None
    assert point.x() == pytest.approx(panel.chart.width() / 2, abs=1.0)
    assert point.y() == pytest.approx(panel.chart.height() / 2, abs=1.0)


@qt
def test_horizon_limit_marks_the_plan_stale_without_a_new_scene(qapp):
    from aio_astro.gui.sky import SkyPanel

    panel = SkyPanel()
    sites, horizons = [], []
    panel.site_changed.connect(lambda: sites.append(1))
    panel.horizon_changed.connect(lambda: horizons.append(1))
    panel.tonight.set_busy(True)
    panel.site_panel.horizon.setValue(40)
    assert horizons == [1] and panel.tonight.stale
    assert not panel._site_timer.isActive() and not sites, "no new scene for a horizon limit"
    panel.site_panel.horizon.setValue(40)
    assert horizons == [1]


@qt
def test_frames_are_remembered_and_a_first_run_ticks_the_gt71(qapp, tmp_path):
    import asyncio

    from aio_astro.domain.optics import DEFAULT_FRAME_TRAIN
    from aio_astro.gui.sky import SkyPanel
    from aio_astro.gui.sky_controller import SkyController
    from aio_astro.services.frame_state import FrameState, FrameStateStore
    from aio_astro.services.optics import OpticsStore
    from aio_astro.services.sites import SiteStore

    def controller():
        panel = SkyPanel()
        sky = SkyController(panel, asyncio.ensure_future, lambda message: None, print)
        sky.site_store = SiteStore(tmp_path / "sites.json")
        sky.optics_store = OpticsStore(tmp_path / "optical_trains.json")
        sky.frame_store = FrameStateStore(tmp_path / "atlas_frames.json")
        return panel, sky

    panel, sky = controller()
    asyncio.run(sky.load_library())
    assert panel.fov_panel.ticked_names() == (DEFAULT_FRAME_TRAIN,)
    assert [frame.train.name for frame in panel.chart.renderer.fov_frames] == [DEFAULT_FRAME_TRAIN]
    assert panel.zoom_frame.isEnabled()
    assert not (tmp_path / "atlas_frames.json").exists(), "nothing is written by loading"
    panel.fov_panel.restore(("Seestar S30 Pro",), 75.0, "view")
    assert sky._frames_timer.isActive()
    asyncio.run(sky.save_frames())
    assert sky.frame_store.load() == FrameState(("Seestar S30 Pro",), 75.0, "view")

    panel, sky = controller()
    asyncio.run(sky.load_library())
    assert panel.fov_panel.ticked_names() == ("Seestar S30 Pro",)
    assert panel.fov_panel.rotation_deg() == 75.0 and panel.fov_panel.anchor_mode() == "view"
    assert panel.chart.renderer.fov_follow_view
