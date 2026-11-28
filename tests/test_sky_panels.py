"""Sky sidebar panels: observing sites, FOV frames and the optical-train editor.

Widget tests need a QApplication, which must not share a process with tests that
create a QGuiApplication. ``test_sky_panels_in_separate_qt_process`` therefore re-runs
this module in a child pytest process (offscreen Qt, temporary config directory);
tests marked ``qt`` run only there and take the ``qapp`` fixture.
"""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aio_astro.domain.models import Observatory, Target
from aio_astro.domain.mount import EquatorialSystem, MountStatus
from aio_astro.domain.optics import (
    DEFAULT_TRAINS,
    GT71,
    LX200_10,
    Mounting,
    OpticalTrain,
)
from aio_astro.domain.sites import ObservingSite, SiteSource

_CHILD_ENV = "AIO_ASTRO_SKY_PANELS_CHILD"
_CHILD = os.environ.get(_CHILD_ENV) == "1"
qt = pytest.mark.skipif(not _CHILD, reason="runs in the separate Qt process")

TRAINS = {train.name: train for train in DEFAULT_TRAINS}
GT71_TRAIN = TRAINS["GT71 + 0.8× reducer + ASI2600MC Pro"]
LX200_662 = TRAINS['LX200 10" + ASI662MC']
LX200_2600 = TRAINS['LX200 10" + ASI2600MC Pro']
POWERMATE = TRAINS['LX200 10" + Powermate 2.5× + ASI662MC']
REDUCED_SCT = TRAINS['LX200 10" + 0.8× reducer + ASI2600MC Pro']
SEESTAR_ALT_AZ = TRAINS["Seestar S30 Pro"]
CAPTURED = datetime(2026, 11, 17, 20, 31, 12, tzinfo=UTC)


@pytest.mark.skipif(_CHILD, reason="this is the parent launcher")
def test_sky_panels_in_separate_qt_process(tmp_path):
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
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert " passed" in result.stdout and "failed" not in result.stdout
    assert not any(tmp_path.iterdir()), "panels must not write configuration files"


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    yield app
    # Destroy leftover top-level widgets while Qt is fully alive; leaving them to PySide's
    # interpreter-shutdown cleanup can crash the child process after every test passed.
    for widget in app.topLevelWidgets():
        widget.close()
        widget.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def index_of(combo, value) -> int:
    return next(row for row in range(combo.count()) if combo.itemData(row) == value)


class Recorder:
    """Collects signal emissions as argument tuples."""

    def __init__(self, signal) -> None:
        self.calls: list[tuple] = []
        signal.connect(lambda *args: self.calls.append(args))

    @property
    def last(self):
        return self.calls[-1]


def mount_status(latitude=51.123456789, longitude=-1.987654321, configured=True) -> MountStatus:
    return MountStatus(
        Target("Mount", 1.0, 20.0),
        EquatorialSystem.TOPOCENTRIC,
        Observatory(latitude, longitude, 120.0),
        parked=False,
        slewing=False,
        tracking=True,
        observed_at=CAPTURED,
        elevation_is_configured=configured,
    )


# Pure helpers (no Qt application needed) ------------------------------------------------


def test_dms_rounds_with_carry_and_hemispheres():
    from aio_astro.gui.site_panel import format_dms

    assert format_dms(51.4769, 0.0) == "51°28′37″N 0°00′00″E"
    assert format_dms(-33.8568, 151.2153) == "33°51′24″S 151°12′55″E"
    assert format_dms(10.999999, -0.5) == "11°00′00″N 0°30′00″W"
    assert format_dms(-0.00001, -0.00001) == "0°00′00″N 0°00′00″E"


def test_provenance_text_names_mount_time_and_elevation_source():
    from aio_astro.gui.site_panel import provenance_text

    site = ObservingSite(
        "Field",
        Observatory(51.0, -1.0, 80.0),
        source=SiteSource.MOUNT,
        elevation_source="configured",
        mount_name="Seestar S30 Pro",
        captured_at=CAPTURED,
    )
    assert provenance_text(site) == (
        "Read from Seestar S30 Pro at 2026-11-17 20:31 UTC · "
        "elevation configured (mount did not report)"
    )
    assert provenance_text(site, saved=False).endswith("(unsaved)")
    manual = ObservingSite("Home", Observatory())
    assert provenance_text(manual) == "Manual entry"
    assert provenance_text(manual, saved=False) == "Manual entry (unsaved)"


def test_fov_text_uses_matching_units():
    from aio_astro.gui.fov_frame import format_angle, format_fov, frame_label

    assert format_fov(GT71_TRAIN) == "4.00° × 2.68°"
    assert format_fov(LX200_662) == "12.0′ × 6.7′"  # 11.96′ × 6.73′
    assert format_angle(30 / 3600) == "30″"
    assert format_fov(REDUCED_SCT) == "1.05° × 0.70°"  # One unit for both sides.
    assert (
        frame_label(GT71_TRAIN) == "GT71 + 0.8× reducer + ASI2600MC Pro · 4.00° × 2.68° · 2.31″/px"
    )
    assert frame_label(REDUCED_SCT).endswith("(nominal)")


def test_sampling_hints_follow_purpose_and_suggest_binning():
    from aio_astro.gui.fov_panel import sampling_hint

    lx200 = sampling_hint(LX200_2600)
    assert lx200.startswith("0.48″/px is oversampled") and "try 2×2 binning" in lx200
    assert "undersampled" in sampling_hint(SEESTAR_ALT_AZ)
    binned = OpticalTrain(LX200_2600.name, LX200_10, LX200_2600.sensor, binning=2)
    assert sampling_hint(binned) == "0.97″/px is well sampled for 2–4″ seeing"
    planetary = sampling_hint(LX200_662)
    assert planetary.startswith("Planetary: f/6.3 vs about f/8.7–f/14.5 for 2.9 µm pixels")
    assert "undersampled" in planetary
    assert "oversampled" in sampling_hint(POWERMATE)


def test_train_summary_states_nominal_scale_and_mounting():
    from aio_astro.gui.fov_panel import train_summary

    text = train_summary(REDUCED_SCT)
    assert "Effective focal length 1280 mm (nominal) · f/5.04" in text
    assert "confirm the scale with a plate solve" in text
    assert "EQ6 Pro" in text and "Equatorial" in text
    assert "Alt-az: the field rotates" in train_summary(SEESTAR_ALT_AZ)


# Site panel -----------------------------------------------------------------------------


@qt
def test_site_panel_defaults_and_manual_save(qapp):
    from aio_astro.gui.site_panel import SitePanel

    panel = SitePanel()
    assert panel.title() == "Observing site"
    assert panel.latitude.minimum() == -90 and panel.latitude.decimals() == 4
    assert panel.longitude.maximum() == 180 and panel.longitude.decimals() == 4
    assert (panel.elevation.minimum(), panel.elevation.maximum()) == (-500, 9000)
    assert (panel.horizon.minimum(), panel.horizon.maximum()) == (0, 60)
    assert panel.observatory() == Observatory(51.4769, 0.0, 46.0)
    assert panel.dms.text() == "51°28′37″N 0°00′00″E"
    assert panel.provenance.text() == "Manual entry (unsaved)"
    assert not panel.from_mount.isEnabled()
    assert not panel.delete.isEnabled() and not panel.make_default.isEnabled()
    assert panel.timezone.completer() is not None
    assert panel.timezone.findText("Europe/London") >= 0
    with pytest.raises(ValueError, match="site name"):
        panel.site()

    saves, edits = Recorder(panel.save_requested), Recorder(panel.edited)
    panel.save.click()
    assert not saves.calls and "site name" in panel.message.text()
    assert not panel.message.isHidden()
    panel.name.setText("  Back garden ")
    panel.timezone.setEditText("Europe/London")
    panel.horizon.setValue(15)
    assert edits.calls and panel.message.isHidden()
    panel.save.click()
    site = saves.last[0]
    assert site == ObservingSite(
        "Back garden", Observatory(51.4769, 0.0, 46.0), "Europe/London", horizon_altitude_deg=15
    )
    assert panel.timezone_name() == "Europe/London"


@qt
def test_site_panel_saved_sites_default_and_delete(qapp):
    from aio_astro.gui.site_panel import SitePanel
    from aio_astro.services.sites import SiteBook

    home = ObservingSite("Home", Observatory(52.123456789, -1.5, 80.0), "Europe/London")
    field = ObservingSite("Field", Observatory(50.5, 0.25, 10.0), "", horizon_altitude_deg=12.25)
    panel = SitePanel()
    edits, selected = Recorder(panel.edited), Recorder(panel.site_selected)
    panel.set_book(SiteBook({"Home": home, "Field": field}, "Home"))
    assert [panel.sites.itemText(i) for i in range(panel.sites.count())] == ["★ Home", "Field"]
    assert panel.sites.currentIndex() == -1

    panel.sites.setCurrentIndex(0)
    panel.sites.activated.emit(0)
    assert selected.last == (home,) and not edits.calls
    assert panel.name.text() == "Home" and panel.latitude.value() == 52.1235
    assert panel.site() == home  # Exact saved values survive the 4-decimal spin box.
    assert panel.provenance.text() == "Manual entry"
    assert panel.make_default.text() == "Clear default" and panel.delete.isEnabled()
    defaults = Recorder(panel.default_requested)
    panel.make_default.click()
    assert defaults.last == ("",)

    panel.show_site(field)
    assert panel.sites.currentText() == "Field" and not edits.calls
    assert panel.site() == field  # The system-zone "" and 12.25° horizon are preserved.
    assert panel.timezone_name() == panel.timezone.currentText()
    panel.make_default.click()
    assert defaults.last == ("Field",)

    deletes = Recorder(panel.delete_requested)
    panel._confirm = lambda title, text: False
    panel.delete.click()
    assert not deletes.calls
    panel._confirm = lambda title, text: True
    panel.delete.click()
    assert deletes.last == ("Field",)

    panel.latitude.setValue(50.6)
    assert edits.calls and panel.provenance.text() == "Manual entry (unsaved)"
    assert panel.site().location == Observatory(50.6, 0.25, 10.0)
    panel.name.setText("Somewhere new")
    assert panel.sites.currentIndex() == -1 and not panel.delete.isEnabled()

    panel.set_observatory(Observatory(-33.8568, 151.2153, 58.0))
    assert panel.provenance.text() == "Manual entry (unsaved)"
    assert panel.dms.text() == "33°51′24″S 151°12′55″E"
    panel.name.setText("Sydney")
    assert panel.site().location == Observatory(-33.8568, 151.2153, 58.0)


@qt
def test_profile_location_never_silently_replaces_the_saved_default_site(qapp):
    from aio_astro.gui.site_panel import SitePanel, system_timezone_name
    from aio_astro.services.sites import SiteBook

    home = ObservingSite(
        "Home", Observatory(51.48, 0.0, 46.0), "Europe/London", horizon_altitude_deg=15.0
    )
    panel = SitePanel()
    panel.set_book(SiteBook({"Home": home}, "Home"))
    panel.show_site(home)
    assert panel.sites.currentText() == "★ Home"
    saves = Recorder(panel.save_requested)
    # A profile (e.g. La Palma) arrives without a name, zone or horizon.
    panel.set_observatory(Observatory(28.7, -17.9, 2400.0))
    assert panel.name.text() == "" and panel.sites.currentIndex() == -1
    assert not panel.delete.isEnabled() and not panel.make_default.isEnabled()
    assert panel.timezone_name() == system_timezone_name() and panel.horizon.value() == 0
    panel.save.click()
    assert not saves.calls and "site name" in panel.message.text()
    # Typing the saved name back still asks before replacing that site.
    panel.name.setText("Home")
    asked = []
    panel._confirm = lambda title, text: asked.append(title) or False
    panel.save.click()
    assert asked == ["Replace saved site"] and not saves.calls
    panel._confirm = lambda title, text: True
    panel.save.click()
    assert saves.last[0].location == Observatory(28.7, -17.9, 2400.0)
    # An unchanged saved site is saved without a prompt.
    panel.show_site(home)
    panel._confirm = lambda title, text: pytest.fail("no prompt for an unchanged site")
    panel.save.click()
    assert saves.last == (home,)


@qt
def test_site_panel_reads_mount_site_with_provenance(qapp):
    from aio_astro.gui.site_panel import SitePanel

    panel = SitePanel()
    panel.timezone.setEditText("Europe/London")
    requested, edits = Recorder(panel.from_mount_requested), Recorder(panel.edited)
    panel.set_mount_status(mount_status(), "Seestar S30 Pro")
    assert panel.from_mount.isEnabled()
    panel.from_mount.click()
    assert requested.calls and edits.calls
    assert panel.name.text() == "Seestar S30 Pro site"
    assert panel.provenance.text() == (
        "Read from Seestar S30 Pro at 2026-11-17 20:31 UTC · "
        "elevation configured (mount did not report) (unsaved)"
    )
    site = panel.site()
    assert site.source is SiteSource.MOUNT and site.elevation_source == "configured"
    assert site.location == Observatory(51.123456789, -1.987654321, 120.0)
    assert site.captured_at == CAPTURED and site.mount_name == "Seestar S30 Pro"
    assert site.timezone == "Europe/London"

    panel.elevation.setValue(95)
    site = panel.site()
    assert site.source is SiteSource.MOUNT and site.elevation_source == "manual"
    assert site.location.latitude == 51.123456789
    assert "elevation entered manually" in panel.provenance.text()
    panel.longitude.setValue(-2.0)
    site = panel.site()
    assert site.source is SiteSource.MANUAL and site.mount_name == "" and site.captured_at is None
    assert site.location == Observatory(51.123456789, -2.0, 95.0)

    panel.name.setText("Hill top")
    panel.set_mount_status(mount_status(configured=False), "INDIGO NEQ6")
    panel.read_from_mount()
    assert panel.name.text() == "Hill top"  # A name the user typed is kept.
    assert panel.site().elevation_source == "mount"

    panel.set_mount_status(None, "")
    assert not panel.from_mount.isEnabled()
    edits.calls.clear()
    panel.read_from_mount()
    assert not edits.calls


@qt
def test_site_panel_reports_unknown_timezone(qapp):
    from aio_astro.gui.site_panel import SitePanel, system_timezone_name

    panel = SitePanel()
    panel.name.setText("Home")
    panel.timezone.setEditText("Mars/Olympus_Mons")
    assert panel.timezone_name() == system_timezone_name()
    assert "Unknown time zone 'Mars/Olympus_Mons'" in panel.message.text()
    assert not panel.message.isHidden()
    with pytest.raises(ValueError, match="IANA"):
        panel.site()
    panel.timezone.setEditText("America/New_York")
    assert panel.message.isHidden() and panel.site().timezone == "America/New_York"


# FOV panel ------------------------------------------------------------------------------


@qt
def test_fov_panel_ticks_frames_with_palette_colours(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor

    from aio_astro.gui.fov_frame import FRAME_COLORS, FovFrame
    from aio_astro.gui.fov_panel import ANCHOR_MOUNT, ANCHOR_SELECTED, ANCHOR_VIEW, FovPanel

    panel = FovPanel()
    assert panel.title() == "Field-of-view frames"
    changes = Recorder(panel.frames_changed)
    panel.set_trains(DEFAULT_TRAINS)
    assert panel.optical_trains() == DEFAULT_TRAINS and panel.frames() == []
    assert panel.trains.count() == 8 and not panel.trains.item(0).icon().isNull()
    colours = {panel.trains.item(row).data(Qt.ItemDataRole.UserRole + 1) for row in range(8)}
    assert len(colours) == 8  # Every default train has its own frame colour.
    assert "1280 mm (nominal)" in panel.trains.item(4).toolTip()
    assert panel.current_train() is None
    assert not any(b.isEnabled() for b in (panel.zoom, panel.edit, panel.remove))

    changes.calls.clear()
    panel.trains.item(2).setCheckState(Qt.CheckState.Checked)
    assert changes.calls

    assert panel.frames() == [FovFrame(GT71_TRAIN, QColor(FRAME_COLORS[2]))]

    panel.trains.setCurrentRow(0)
    assert panel.current_train() == SEESTAR_ALT_AZ
    assert "Alt-az" in panel.details.text() and panel.zoom.isEnabled()
    zooms = Recorder(panel.zoom_requested)
    panel.zoom.click()
    assert zooms.last == (SEESTAR_ALT_AZ,)
    assert [frame.train for frame in panel.frames()] == [SEESTAR_ALT_AZ, GT71_TRAIN]

    changes.calls.clear()
    panel.rotation.setValue(45)
    assert changes.calls and panel.rotation_deg() == 45
    panel.rotation.setValue(360)
    assert panel.rotation_deg() == 0
    assert panel.anchor_mode() == ANCHOR_SELECTED
    panel.anchor.setCurrentIndex(panel.anchor.findData(ANCHOR_VIEW))
    assert panel.anchor_mode() == ANCHOR_VIEW
    panel.anchor.setCurrentIndex(panel.anchor.findData(ANCHOR_MOUNT))
    panel.set_mount_available(False)
    assert panel.anchor_mode() == ANCHOR_SELECTED
    assert not panel.anchor.model().item(panel.anchor.findData(ANCHOR_MOUNT)).isEnabled()

    panel.set_trains(DEFAULT_TRAINS[:3])  # Ticks follow the names that survive.
    assert [frame.train for frame in panel.frames()] == [SEESTAR_ALT_AZ, GT71_TRAIN]
    assert panel.current_train() == SEESTAR_ALT_AZ


@qt
def test_fov_panel_add_edit_remove_and_restore(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor

    from aio_astro.gui.fov_frame import FRAME_COLORS, FovFrame
    from aio_astro.gui.fov_panel import FovPanel

    panel = FovPanel()
    panel.set_trains(DEFAULT_TRAINS)
    edited = Recorder(panel.trains_edited)
    offered = []

    def editor(result):
        def run(train, taken, *, new):
            offered.append((train, taken, new))
            return result

        return run

    panel._run_editor = editor(None)
    panel.add.click()
    assert offered[-1] == (None, set(TRAINS), True) and not edited.calls

    custom = OpticalTrain("GT71 native + ASI662MC", GT71, DEFAULT_TRAINS[5].sensor)
    panel._run_editor = editor(custom)
    panel.add.click()
    assert edited.last == (DEFAULT_TRAINS + (custom,),)
    assert panel.current_train() == custom
    assert panel.trains.item(8).checkState() == Qt.CheckState.Checked

    panel.trains.setCurrentRow(3)
    renamed = OpticalTrain('LX200 10" native', LX200_10, LX200_2600.sensor, binning=2)
    panel._run_editor = editor(renamed)
    colour = panel.trains.item(3).data(Qt.ItemDataRole.UserRole + 1)
    panel.edit.click()
    assert offered[-1] == (LX200_2600, set(TRAINS) - {LX200_2600.name} | {custom.name}, False)
    assert panel.optical_trains()[3] == renamed and panel.trains.item(3).text() == renamed.name
    assert edited.last[0][3] == renamed
    assert panel.trains.item(3).data(Qt.ItemDataRole.UserRole + 1) == colour

    panel._confirm = lambda title, text: False
    panel.remove.click()
    assert len(panel.optical_trains()) == 9
    panel._confirm = lambda title, text: True
    panel.remove.click()
    assert renamed not in panel.optical_trains() and len(edited.last[0]) == 8

    panel.reset.click()
    assert panel.optical_trains() == DEFAULT_TRAINS and edited.last == (DEFAULT_TRAINS,)

    panel.set_trains(DEFAULT_TRAINS[:3])
    panel.trains.setCurrentRow(1)
    panel.remove.click()
    panel.add.click()  # The editor double still returns ``renamed``.
    assert panel.frames()[-1] == FovFrame(renamed, QColor(FRAME_COLORS[1]))  # Freed colour.


# Train editor ---------------------------------------------------------------------------


@qt
def test_train_editor_round_trips_every_default_train(qapp):
    from aio_astro.gui.fov_panel import TrainEditor

    for train in DEFAULT_TRAINS:
        editor = TrainEditor(train, set(TRAINS) - {train.name}, new=False)
        assert editor.train() == train, train.name
        assert editor.buttons.button(editor.buttons.StandardButton.Ok).isEnabled()


@qt
def test_train_editor_presets_readout_and_validation(qapp):
    from aio_astro.domain.optics import ASI2600MC_PRO, WO_FLAT_2A
    from aio_astro.gui.fov_panel import CUSTOM, TrainEditor

    editor = TrainEditor(None, set(TRAINS))
    assert editor.windowTitle() == "New optical train" and editor.name.text() == ""
    editor.telescope_preset.setCurrentIndex(index_of(editor.telescope_preset, GT71))
    editor.modifier_preset.setCurrentIndex(index_of(editor.modifier_preset, WO_FLAT_2A))
    editor.sensor_preset.setCurrentIndex(index_of(editor.sensor_preset, ASI2600MC_PRO))
    train = editor.train()
    assert train.name == (
        "William Optics GT71 + William Optics 0.8× flattener/reducer (Flat 2A) + "
        "ZWO ASI2600MC Pro (IMX571)"
    )
    assert train.effective_focal_length_mm == pytest.approx(336)
    text = editor.readout.text()
    for expected in ("336 mm", "f/4.73", "2.31″/px", "4.00° × 2.68°", "undersampled"):
        assert expected in text

    editor.aperture.setValue(72)
    assert editor.telescope_preset.currentText() == CUSTOM
    editor.aperture.setValue(71)
    assert editor.telescope_preset.currentData() == GT71

    ok = editor.buttons.button(editor.buttons.StandardButton.Ok)
    editor.name.setText(GT71_TRAIN.name)
    assert not ok.isEnabled() and "already exists" in editor.error.text()
    editor.accept()
    assert editor.result() == 0 and editor.result_train is None
    editor.factor.setValue(0.1)
    editor.name.setText("Reducer test")
    assert not ok.isEnabled() and "Focal modifier factor" in editor.error.text()
    editor.factor.setValue(0.8)
    editor.nominal.setChecked(True)
    editor.mounting.setCurrentIndex(index_of(editor.mounting, Mounting.ALT_AZ))
    assert "Alt-az" in editor.mounting_hint.text()
    editor.binning.setValue(2)
    editor.notes.setPlainText("  Test spacing 55 mm  ")
    assert ok.isEnabled()
    editor.accept()
    result = editor.result_train
    assert result.name == "Reducer test" and result.nominal and result.binning == 2
    assert result.mounting is Mounting.ALT_AZ and result.notes == "Test spacing 55 mm"
    assert result.pixel_scale_arcsec == pytest.approx(2 * GT71_TRAIN.pixel_scale_arcsec)

    copy = TrainEditor(REDUCED_SCT, set(TRAINS), new=True)
    assert copy.name.text() == "" and copy.factor.value() == 0.8 and copy.nominal.isChecked()
    assert copy.train().telescope == LX200_10


# Tonight panel and altitude plot ---------------------------------------------------------

LONDON = Observatory(51.4769, 0.0, 46.0)
LONDON_TZ = "Europe/London"


@pytest.fixture(scope="module")
def london_plan():
    """The real 2026-11-17 London plan for the GT71 train (computed once per process)."""
    from datetime import date

    from aio_astro.sky.catalog import load_catalog
    from aio_astro.sky.planner import PlanRequest, plan_night

    request = PlanRequest(LONDON, LONDON_TZ, date(2026, 11, 17), train=GT71_TRAIN)
    return plan_night(request, load_catalog())


def planned(plan, prefix: str):
    return next(target for target in plan.targets if target.name.startswith(prefix))


def test_twilight_bands_split_exactly_at_sun_altitude_limits():
    from datetime import timedelta

    from aio_astro.gui.altitude_plot import TwilightPhase, twilight_bands

    start = datetime(2026, 11, 17, 16, tzinfo=UTC)
    times = [start, start + timedelta(minutes=100)]
    bands = twilight_bands(times, [0.0, -20.0])
    assert [band.phase for band in bands] == list(TwilightPhase)
    minutes = [round((band.end - start).total_seconds() / 60, 6) for band in bands]
    assert minutes == pytest.approx([100 * 50 / 60 / 20, 30.0, 60.0, 90.0, 100.0])  # Linear.
    assert bands[0].start == start and bands[-1].end == times[-1]

    touching = twilight_bands([start, start + timedelta(minutes=10), times[1]], [-5, -6, -7])
    assert [(band.phase, band.end - start) for band in touching] == [
        (TwilightPhase.CIVIL, timedelta(minutes=10)),
        (TwilightPhase.NAUTICAL, timedelta(minutes=100)),
    ]
    assert twilight_bands(times[:1], [3.0]) == ()
    with pytest.raises(ValueError, match="one solar altitude"):
        twilight_bands(times, [1.0])
    with pytest.raises(ValueError, match="timezone-aware"):
        twilight_bands([start.replace(tzinfo=None)], [1.0])


def test_twilight_bands_follow_the_planned_night(london_plan):
    from aio_astro.gui.altitude_plot import TwilightPhase, twilight_bands

    night = london_plan.night
    bands = twilight_bands(london_plan.times, london_plan.sun_altitude_deg)
    phases = [band.phase for band in bands]
    assert phases == [
        TwilightPhase.DAY,
        TwilightPhase.CIVIL,
        TwilightPhase.NAUTICAL,
        TwilightPhase.ASTRONOMICAL,
        TwilightPhase.NIGHT,
        TwilightPhase.ASTRONOMICAL,
        TwilightPhase.NAUTICAL,
        TwilightPhase.CIVIL,
        TwilightPhase.DAY,
    ]
    assert all(a.end == b.start for a, b in zip(bands, bands[1:], strict=False))
    dark = bands[4]
    # 10-minute samples, linearly interpolated: within a minute of the refined events.
    assert abs((dark.start - night.astronomical_dusk).total_seconds()) < 60
    assert abs((dark.end - night.astronomical_dawn).total_seconds()) < 60
    assert abs((bands[0].end - night.sunset).total_seconds()) < 60


def test_hour_ticks_are_whole_local_hours_across_offsets_and_dst():
    from zoneinfo import ZoneInfo

    from aio_astro.gui.altitude_plot import hour_ticks, zone_abbreviation

    london = ZoneInfo(LONDON_TZ)
    start = datetime(2026, 11, 17, 15, 38, tzinfo=UTC)
    end = datetime(2026, 11, 18, 7, 53, tzinfo=UTC)
    ticks = hour_ticks(start, end, london)
    assert [tick.hour for tick in ticks][:3] == [16, 17, 18] and ticks[-1].hour == 7
    assert [tick.hour for tick in hour_ticks(start, end, london, 2)][:3] == [16, 18, 20]
    assert zone_abbreviation(london, start) == "GMT"

    kolkata = hour_ticks(start, end, ZoneInfo("Asia/Kolkata"))
    assert all(tick.minute == 0 for tick in kolkata)
    assert kolkata[0].astimezone(UTC).minute == 30  # UTC+05:30

    spring = hour_ticks(
        datetime(2026, 3, 28, 23, 30, tzinfo=UTC), datetime(2026, 3, 29, 3, 0, tzinfo=UTC), london
    )
    assert [f"{tick:%H %Z}" for tick in spring] == ["00 GMT", "02 BST", "03 BST", "04 BST"]
    with pytest.raises(ValueError, match="timezone-aware"):
        hour_ticks(start.replace(tzinfo=None), end, london)


def test_value_at_interpolates_inside_the_samples_only():
    import numpy as np

    from aio_astro.gui.altitude_plot import value_at

    start = datetime(2026, 11, 17, 18, tzinfo=UTC)
    times = [start, start.replace(hour=19), start.replace(hour=20)]
    values = np.array([10.0, 30.0, np.nan])
    assert value_at(times, values, start.replace(minute=15)) == pytest.approx(15.0)
    assert value_at(times, values, start.replace(hour=19)) == pytest.approx(30.0)
    assert value_at(times, values, start.replace(hour=19, minute=30)) is None  # Gap.
    assert value_at(times, values, start.replace(hour=17)) is None
    assert value_at([], values[:0], start) is None


def test_tonight_text_helpers(london_plan):
    from zoneinfo import ZoneInfo

    from aio_astro.gui.tonight_panel import (
        format_duration,
        format_size,
        framing_text,
        plan_status,
        short_name,
        summary_text,
        target_tooltip,
    )

    tz = ZoneInfo(LONDON_TZ)
    assert summary_text(london_plan.night, tz) == (
        "Tue 17 Nov · Sunset 16:08 · Astronomical dark 18:06–05:25 (11 h 19 m) · "
        "Moon 54 % · sets 23:29 · times Europe/London"
    )
    m31, moon = planned(london_plan, "M31 "), planned(london_plan, "Moon")
    jupiter = planned(london_plan, "Jupiter")
    assert short_name(m31.name) == "M31" and short_name("Jupiter") == "Jupiter"
    assert format_size(m31) == "2.96° × 1.16°"
    assert format_size(moon) == f"{moon.major_arcmin:.1f}′"
    assert format_size(jupiter).endswith("″")
    assert framing_text(m31) == "111 %" and framing_text(moon).endswith(" px")
    assert format_duration(11.3243) == "11 h 19 m" and format_duration(0.999) == "1 h 00 m"
    tooltip = target_tooltip(m31, tz, 25)
    assert all(reason in tooltip for reason in m31.reasons)
    assert "Above 25° in darkness" in tooltip and "highest at 20:56" in tooltip
    assert "actual time" in target_tooltip(jupiter, tz, 25)
    assert plan_status(london_plan).startswith(f"{len(london_plan.targets)} targets in 9 ")


def test_summary_reports_lighter_darkness_and_moon_all_night(london_plan):
    from dataclasses import replace
    from datetime import date
    from zoneinfo import ZoneInfo

    import numpy as np

    from aio_astro.gui.tonight_panel import summary_text
    from aio_astro.sky.ephemeris import night_for

    tz = ZoneInfo(LONDON_TZ)
    summer = summary_text(night_for(LONDON, date(2026, 6, 21), tz), tz)
    assert "· Nautical dark " in summer and ", no astronomical darkness ·" in summer
    night = london_plan.night
    up = replace(
        night,
        moonrise=None,
        moonset=None,
        moon_altitude_deg=np.full_like(night.moon_altitude_deg, 20),
    )
    assert "Moon 54 % · up all night" in summary_text(up, tz)
    down = replace(up, moon_altitude_deg=np.full_like(night.moon_altitude_deg, -20))
    assert "below the horizon all night" in summary_text(down, tz)


@qt
def test_tonight_panel_controls_build_requests(qapp):
    from PySide6.QtCore import QDate

    from aio_astro.gui.tonight_panel import ANY_EQUIPMENT, TonightPanel
    from aio_astro.sky.ephemeris import Darkness
    from aio_astro.sky.planner import (
        ALL_CATEGORIES,
        DEEP_SKY_CATEGORIES,
        PlanRequest,
        TargetCategory,
        TargetGroup,
    )

    clock = [datetime(2026, 11, 18, 2, 0, tzinfo=UTC)]  # Before local noon in London.
    panel = TonightPanel(clock=lambda: clock[0])
    panel.set_timezone(LONDON_TZ)
    assert panel.evening.date() == QDate(2026, 11, 17)
    assert panel.selected_darkness() is Darkness.ASTRONOMICAL
    assert panel.minimum_altitude.value() == 25 and panel.magnitude_limit.value() == 11
    assert panel.count.value() == 10 and panel.calculate.objectName() == "primary"
    assert panel.train.currentText() == ANY_EQUIPMENT and panel.selected_train() is None
    assert set(panel.categories) == set(TargetCategory)
    assert all(box.isChecked() for box in panel.categories.values())

    panel.evening.setDate(QDate(2026, 12, 24))
    panel.today.click()
    assert panel.evening.date() == QDate(2026, 11, 17)
    panel.set_timezone("Pacific/Auckland")  # 15:00 on 18 Nov there, so tonight moves on.
    assert panel.evening.date() == QDate(2026, 11, 18)
    panel.set_timezone("Not/A_Zone")
    assert panel.timezone_name() == "Pacific/Auckland"

    requested = Recorder(panel.calculate_requested)
    panel.calculate.click()
    assert requested.calls == [()]
    panel.set_trains(DEFAULT_TRAINS)
    assert panel.train.count() == len(DEFAULT_TRAINS) + 1
    panel.train.setCurrentIndex(panel.train.findData(GT71_TRAIN))
    assert "4.00° × 2.68°" in panel.train.toolTip()
    assert "(nominal)" in panel.train.itemText(panel.train.findData(REDUCED_SCT))
    panel.darkness.setCurrentIndex(panel.darkness.findData(Darkness.NAUTICAL))
    panel.minimum_altitude.setValue(30)
    panel.magnitude_limit.setValue(9.5)
    panel.count.setValue(5)
    panel.set_group_checked(TargetGroup.SOLAR_SYSTEM, False)
    request = panel.request(LONDON, LONDON_TZ)
    assert request == PlanRequest(
        LONDON,
        LONDON_TZ,
        panel.evening.date().toPython(),
        Darkness.NAUTICAL,
        30.0,
        GT71_TRAIN,
        DEEP_SKY_CATEGORIES,
        9.5,
        5,
    )
    assert panel.timezone_name() == LONDON_TZ

    every, none = panel.category_toggles[TargetGroup.DEEP_SKY]
    none.click()
    assert not panel.calculate.isEnabled() and "at least one" in panel.status.text()
    with pytest.raises(ValueError, match="at least one target category"):
        panel.request(LONDON, LONDON_TZ)
    panel.category_toggles[TargetGroup.SOLAR_SYSTEM][0].click()
    every.click()
    assert panel.calculate.isEnabled() and panel.selected_categories() == ALL_CATEGORIES
    with pytest.raises(ValueError, match="IANA"):
        panel.request(LONDON, "Mars/Olympus_Mons")

    renamed = OpticalTrain("GT71 changed", GT71, GT71_TRAIN.sensor)
    panel.set_trains(DEFAULT_TRAINS[:3])
    assert panel.selected_train() == GT71_TRAIN  # Kept by name.
    assert panel.request(LONDON, LONDON_TZ, (renamed,)).train is None
    assert panel.train.currentText() == ANY_EQUIPMENT


@qt
def test_tonight_panel_shows_grouped_plan_and_emits_targets(qapp, london_plan):
    from PySide6.QtCore import QModelIndex, Qt

    from aio_astro.gui.tonight_panel import (
        COL_MAG,
        COL_MAX_ALT,
        COL_TARGET,
        TARGET_ROLE,
        TonightPanel,
    )

    now = datetime(2026, 11, 17, 21, 10, tzinfo=UTC)
    panel = TonightPanel(clock=lambda: now)
    panel.resize(900, 900)
    panel.show()
    assert "Find best targets" in panel.plot.message
    panel.set_busy(True)
    assert not panel.calculate.isEnabled() and panel.calculate.text() == "Finding targets…"
    panel.show_plan(london_plan)
    assert panel.plan is london_plan and panel.calculate.isEnabled()
    assert panel.summary.text().startswith("Tue 17 Nov · Sunset 16:08")
    assert panel.notes.isHidden()
    assert panel.status.text().startswith(f"{len(london_plan.targets)} targets")

    proxy, tree = panel.proxy, panel.tree

    def labels(parent=None):
        parent = parent or QModelIndex()
        return [proxy.index(row, 0, parent).data() for row in range(proxy.rowCount(parent))]

    grouped = london_plan.grouped()
    assert labels() == [
        f"{target_group} · {sum(len(m) for _, m in categories)}"
        for target_group, categories in grouped
    ]
    assert labels()[0].startswith("Solar system") and labels()[1].startswith("Deep sky")
    deep = proxy.index(1, 0)
    deep_categories = dict(grouped[1][1])
    assert labels(deep) == [
        f"{target_category} · {len(members)}"
        for target_category, members in deep_categories.items()
    ]
    assert labels(deep)[0].startswith("Galaxies · ")
    assert tree.isFirstColumnSpanned(0, QModelIndex()) and tree.isFirstColumnSpanned(0, deep)
    assert tree.isExpanded(deep) and tree.isExpanded(proxy.index(0, 0, deep))
    leaves = panel._leaf_indexes()
    assert len(leaves) == len(london_plan.targets)
    galaxies = proxy.index(0, 0, deep)
    assert labels(galaxies)[:2] == ["1", "2"]  # Rank within the category.
    names = [
        proxy.index(row, COL_TARGET, galaxies).data() for row in range(proxy.rowCount(galaxies))
    ]
    assert any(name.startswith("M31 ") for name in names)
    assert panel.plot.message == "" and panel.plot.curve_names == ()

    selected = Recorder(panel.target_selected)
    m31 = planned(london_plan, "M31 ")
    assert panel.select_target(m31)
    assert selected.last == (m31,) and panel.selected_target() is m31
    assert panel.plot.curve_names == ("M31",)
    row = next(index for index in leaves if index.data(TARGET_ROLE) is m31)
    tooltip = row.siblingAtColumn(COL_MAX_ALT).data(Qt.ItemDataRole.ToolTipRole)
    assert all(reason in tooltip for reason in m31.reasons)

    selected.calls.clear()
    tree.setCurrentIndex(galaxies)
    assert not selected.calls and panel.selected_target() is None
    assert len(panel.plot.curve_names) == proxy.rowCount(galaxies)
    tree.setCurrentIndex(deep)
    assert not selected.calls and panel.plot.curve_names == ()

    activated = Recorder(panel.target_activated)
    tree.activated.emit(row)
    tree.activated.emit(galaxies)
    assert activated.calls == [(m31,)]

    context = Recorder(panel.context_requested)
    tree.scrollTo(row)
    tree.customContextMenuRequested.emit(tree.visualRect(row).center())
    tree.customContextMenuRequested.emit(tree.visualRect(deep).center())
    assert len(context.calls) == 1 and context.last[0] is m31

    proxy.sort(COL_MAX_ALT, Qt.SortOrder.DescendingOrder)
    assert labels()[0].startswith("Solar system")  # Headings keep display order.
    altitudes = [
        proxy.index(r, COL_MAX_ALT, galaxies).data(TARGET_ROLE).max_altitude_deg
        for r in range(proxy.rowCount(galaxies))
    ]
    assert altitudes == sorted(altitudes, reverse=True)
    proxy.sort(COL_MAG, Qt.SortOrder.AscendingOrder)
    magnitudes = [
        proxy.index(r, 0, galaxies).data(TARGET_ROLE).magnitude
        for r in range(proxy.rowCount(galaxies))
    ]
    assert magnitudes == sorted(magnitudes)

    panel.minimum_altitude.setValue(30)
    assert "press Find best targets" in panel.status.text()
    panel.show_error("Planning failed: boom")
    assert panel.status.objectName() == "error" and panel.calculate.isEnabled()
    assert panel.status.text() == "Planning failed: boom"


@qt
def test_altitude_plot_paints_bands_now_marker_and_hover(qapp, london_plan):
    from zoneinfo import ZoneInfo

    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QColor, QMouseEvent

    from aio_astro.gui.altitude_plot import (
        PHASE_COLORS,
        AltitudePlot,
        TwilightPhase,
        value_at,
    )

    plan, tz = london_plan, ZoneInfo(LONDON_TZ)
    m31 = planned(plan, "M31 ")
    now = datetime(2026, 11, 17, 21, 10, tzinfo=UTC)
    plot = AltitudePlot()
    plot.resize(640, 280)
    plot.clear("Nothing yet")
    assert plot.message == "Nothing yet" and plot.hover_text() == ""
    assert not plot.grab().isNull()

    curves = [("M31", m31.altitude_deg, QColor("#f2c14e"))]
    args = (plan.times, plan.sun_altitude_deg, plan.moon_altitude_deg)
    plot.set_plot(*args, curves, plan.night, 25, tz, now)
    plot.show()
    image = plot.grab().toImage()
    night_x = plot.time_to_x(datetime(2026, 11, 18, 1, 10, tzinfo=UTC))
    assert (
        image.pixelColor(round(night_x), round(plot.altitude_to_y(82)))
        == PHASE_COLORS[TwilightPhase.NIGHT]
    )
    day_x = plot.time_to_x(plan.times[0])
    assert (
        image.pixelColor(round(day_x) + 2, round(plot.altitude_to_y(82)))
        == PHASE_COLORS[TwilightPhase.DAY]
    )
    now_x = round(plot.time_to_x(now))
    reds = [image.pixelColor(x, round(plot.altitude_to_y(40))) for x in range(now_x - 1, now_x + 2)]
    assert any(c.red() > 180 and c.green() < 140 for c in reds)

    when = datetime(2026, 11, 17, 22, 40, tzinfo=UTC)
    point = QPointF(plot.time_to_x(when), plot.altitude_to_y(50))
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        point,
        plot.mapToGlobal(point),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(plot, move)
    lines = plot.hover_text().splitlines()
    assert lines[0] == "22:40 GMT · 50° · Night"
    expected = value_at(plan.times, m31.altitude_deg, plot.x_to_time(point.x()))
    assert lines[1] == f"M31: {expected:.0f}°" and lines[2].startswith("Moon: ")
    assert not plot.grab().isNull()
    qapp.sendEvent(plot, QEvent(QEvent.Type.Leave))
    assert plot.hover_text() == ""

    with pytest.raises(ValueError, match="M31 needs one altitude"):
        plot.set_plot(*args, [("M31", m31.altitude_deg[:-1], QColor("red"))], plan.night, 25, tz)
    with pytest.raises(ValueError, match="timezone-aware"):
        plot.set_plot(*args, curves, plan.night, 25, tz, now.replace(tzinfo=None))
    with pytest.raises(ValueError, match="at least two"):
        plot.set_plot(
            plan.times[:1],
            plan.sun_altitude_deg[:1],
            plan.moon_altitude_deg[:1],
            [],
            plan.night,
            25,
            tz,
        )


@qt
def test_fov_panel_restores_remembered_ticks_angle_and_anchor(qapp):
    from aio_astro.gui.fov_panel import (
        ANCHOR_MOUNT,
        ANCHOR_SELECTED,
        ANCHOR_VIEW,
        FRAMES_HINT,
        FovPanel,
    )
    from aio_astro.services.frame_state import ANCHORS

    assert {ANCHOR_SELECTED, ANCHOR_VIEW, ANCHOR_MOUNT} == set(ANCHORS)
    panel = FovPanel()
    assert panel.hint.text() == FRAMES_HINT and "Zoom to frame" in FRAMES_HINT
    panel.set_trains(DEFAULT_TRAINS)
    changes = Recorder(panel.frames_changed)
    panel.restore((GT71_TRAIN.name, "Removed train"), 30.0, ANCHOR_VIEW)
    assert changes.calls and panel.ticked_names() == (GT71_TRAIN.name,)
    assert panel.current_train() == GT71_TRAIN, "the restored frame is highlighted"
    assert panel.rotation_deg() == 30.0 and panel.anchor_mode() == ANCHOR_VIEW
    panel.set_mount_available(False)
    panel.restore((), 0.0, ANCHOR_MOUNT)  # No mount yet: fall back to the selected target.
    assert panel.ticked_names() == () and panel.anchor_mode() == ANCHOR_SELECTED


@qt
def test_ticked_and_highlighted_frame_shows_a_distinct_tick(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor

    from aio_astro.gui.fov_panel import CHECK_TICK, CHECKED_FILL, FovPanel

    panel = FovPanel()
    panel.resize(360, 420)
    panel.set_trains(DEFAULT_TRAINS)
    panel.show()
    item = panel.trains.item(2)
    item.setCheckState(Qt.CheckState.Checked)
    panel.trains.setCurrentItem(item)
    panel.trains.setFocus()
    image = panel.trains.viewport().grab().toImage()
    fill, tick = QColor(CHECKED_FILL), QColor(CHECK_TICK)

    def near(colour, reference, tolerance=40):
        return all(
            abs(a - b) <= tolerance
            for a, b in zip(colour.getRgb()[:3], reference.getRgb()[:3], strict=True)
        )

    def amber_box(row_item):
        rect = panel.trains.visualItemRect(row_item)
        points = [
            (x, y)
            for x in range(rect.left(), rect.left() + 40)
            for y in range(rect.top(), rect.bottom())
            if near(QColor(image.pixel(x, y)), fill)
        ]
        if not points:
            return None
        xs, ys = [x for x, _ in points], [y for _, y in points]
        return min(xs), min(ys), max(xs), max(ys)

    box = amber_box(item)
    assert box is not None, "the ticked box is filled amber"
    left, top, right, bottom = box
    assert right - left >= 6 and bottom - top >= 6
    interior = [
        QColor(image.pixel(x, y))
        for x in range(left + 2, right - 1)
        for y in range(top + 2, bottom - 1)
    ]
    assert sum(near(c, tick, 60) for c in interior) >= 4, "a dark tick is drawn inside it"
    assert amber_box(panel.trains.item(3)) is None, "unticked rows stay unfilled"


@qt
def test_tonight_ranking_columns_fit_a_narrow_sidebar(qapp, london_plan):
    from aio_astro.gui.tonight_panel import (
        COL_FRAMING,
        COL_MOON,
        COL_SCORE,
        COL_SIZE,
        HIDDEN_BY_DEFAULT,
        VISIBLE_ORDER,
        TonightPanel,
    )

    panel = TonightPanel(clock=lambda: datetime(2026, 11, 17, 21, 10, tzinfo=UTC))
    panel.resize(400, 900)
    panel.show()
    panel.show_plan(london_plan)
    qapp.processEvents()
    header = panel.tree.header()
    shown = [header.logicalIndex(v) for v in range(header.count())]
    shown = [column for column in shown if not header.isSectionHidden(column)]
    assert tuple(shown) == VISIBLE_ORDER and COL_SCORE in shown
    assert all(header.isSectionHidden(c) for c in (COL_SIZE, COL_MOON, COL_FRAMING))
    assert set(HIDDEN_BY_DEFAULT).isdisjoint(VISIBLE_ORDER)
    viewport = panel.tree.viewport().width()
    assert viewport < 400
    right = max(header.sectionViewportPosition(c) + header.sectionSize(c) for c in shown)
    assert right <= viewport + 1, "every ranking column is visible without scrolling"
    # The night summary sits with the results, directly above the tree.
    assert panel.summary.parent() is panel.results
    assert panel.summary.y() < panel.tree.parent().y() + panel.tree.y()


@qt
def test_tonight_inputs_changed_while_planning_keep_the_plan_stale(qapp, london_plan):
    from aio_astro.gui.tonight_panel import TonightPanel

    panel = TonightPanel(clock=lambda: datetime(2026, 11, 17, 21, 10, tzinfo=UTC))
    panel.set_busy(True)
    assert not panel.stale
    panel.mark_stale("Site changed")
    panel.show_plan(london_plan)
    assert panel.stale and panel.status.text().startswith("Site changed — press Find")
    panel.set_busy(True)  # A new calculation starts from the current inputs.
    assert not panel.stale
    panel.show_plan(london_plan)
    assert not panel.stale and "select a row" in panel.status.text()
    panel.mark_stale("Horizon limit changed")
    assert panel.stale and panel.status.text().startswith("Horizon limit changed")
