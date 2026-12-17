import json
import os
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from aio_astro.domain.models import Observatory, Target
from aio_astro.domain.mount import EquatorialSystem, MountStatus
from aio_astro.domain.optics import (
    DEFAULT_TRAINS,
    MODIFIER_PRESETS,
    NO_MODIFIER,
    SENSOR_PRESETS,
    TELESCOPE_PRESETS,
    FocalModifier,
    Mounting,
    OpticalTrain,
    SensorSpec,
    TelescopeSpec,
    TrainPurpose,
)
from aio_astro.domain.sites import ObservingSite, SiteSource, site_from_mount
from aio_astro.services import json_store
from aio_astro.services.json_store import CONFIG_DIR_ENV, atomic_write_json, config_dir
from aio_astro.services.optics import OpticsStore, default_optics_path
from aio_astro.services.profiles import (
    DeviceConnection,
    ProfileStore,
    RigProfile,
    default_profile_path,
)
from aio_astro.services.sites import SiteBook, SiteStore, default_sites_path, local_timezone_name

TRAINS = {train.name: train for train in DEFAULT_TRAINS}
HOME = Observatory(51.4769, -0.0005, 46.0)


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """No test may read or write the real Application Support directory."""
    monkeypatch.setenv(CONFIG_DIR_ENV, str(tmp_path / "config"))
    return tmp_path / "config"


# --- json_store -------------------------------------------------------------------------


def test_config_dir_honours_override_and_platform_default(monkeypatch, tmp_path):
    monkeypatch.setenv(CONFIG_DIR_ENV, str(tmp_path / "override"))
    assert config_dir() == tmp_path / "override"
    assert default_profile_path() == tmp_path / "override" / "profiles.json"
    assert default_sites_path() == tmp_path / "override" / "sites.json"
    assert default_optics_path() == tmp_path / "override" / "optical_trains.json"
    assert ProfileStore().path == tmp_path / "override" / "profiles.json"

    monkeypatch.delenv(CONFIG_DIR_ENV)
    monkeypatch.setattr(json_store.sys, "platform", "darwin")
    expected = Path.home() / "Library" / "Application Support" / "AIO Astro"
    assert config_dir() == expected
    assert default_profile_path() == expected / "profiles.json"  # unchanged from 0.7.0

    monkeypatch.setattr(json_store.sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert config_dir() == tmp_path / "xdg" / "AIO Astro"
    monkeypatch.setenv(CONFIG_DIR_ENV, "  ")  # blank override is ignored
    assert config_dir() == tmp_path / "xdg" / "AIO Astro"


def test_atomic_write_json_replaces_and_cleans_up(tmp_path):
    path = tmp_path / "nested" / "thing.json"
    atomic_write_json(path, {"version": 1, "items": ["a"]})
    atomic_write_json(path, {"version": 1, "items": ["b"]})
    assert json.loads(path.read_text()) == {"version": 1, "items": ["b"]}
    assert path.read_text().endswith("\n")
    assert not list(path.parent.glob(".thing-*"))
    with pytest.raises(TypeError):
        atomic_write_json(path, {"bad": object()})
    assert json.loads(path.read_text())["items"] == ["b"]  # old file intact
    assert not list(path.parent.glob(".thing-*"))


def test_profiles_behaviour_and_format_unchanged(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    profile = RigProfile("Field", "GT71", DeviceConnection(), DeviceConnection(), HOME, 12)
    store.save(profile)
    data = json.loads(store.path.read_text())
    assert data == {
        "version": 1,
        "profiles": [
            {
                "name": "Field",
                "telescope": "GT71",
                "camera": {
                    "simulator": True,
                    "endpoint": "http://127.0.0.1:11111",
                    "number": 0,
                    "provider": "alpaca",
                    "sdk_path": "",
                    "camera_name": "",
                    "camera_serial": "",
                },
                "mount": {
                    "simulator": True,
                    "endpoint": "http://127.0.0.1:11111",
                    "number": 0,
                    "provider": "alpaca",
                    "sdk_path": "",
                    "camera_name": "",
                    "camera_serial": "",
                },
                "site": {"latitude": 51.4769, "longitude": -0.0005, "elevation_m": 46.0},
                "minimum_altitude": 12,
            }
        ],
    }
    assert store.load() == {"Field": profile}
    assert not list(tmp_path.glob(".profiles-*"))


# --- optics domain ----------------------------------------------------------------------


def test_presets_match_the_equipment_list():
    assert [(t.name, t.aperture_mm, t.focal_length_mm) for t in TELESCOPE_PRESETS] == [
        ("ZWO Seestar S30 Pro (integrated optics)", 30, 160),
        ('Meade LX200 10" f/6.3', 254, 1600),
        ("William Optics GT71", 71, 420),
    ]
    assert [(s.name, s.width_px, s.height_px, s.pixel_um) for s in SENSOR_PRESETS] == [
        ("ZWO ASI2600MC Pro (IMX571)", 6248, 4176, 3.76),
        ("ZWO ASI662MC (IMX662)", 1920, 1080, 2.9),
        ("Seestar S30 Pro telephoto (IMX585)", 2160, 3840, 2.9),
    ]
    assert all(sensor.colour for sensor in SENSOR_PRESETS)
    assert [(m.name, m.factor, m.nominal) for m in MODIFIER_PRESETS] == [
        ("None", 1.0, False),
        ("William Optics 0.8× flattener/reducer (Flat 2A)", 0.8, False),
        ("Tele Vue Powermate 2.5×", 2.5, True),
    ]
    assert MODIFIER_PRESETS[0] == NO_MODIFIER


# name, efl mm, f-ratio, arcsec/px, FOV width deg, FOV height deg, purpose, mounting, nominal
DS, PL, GEN, EQ, AZ = "deep-sky", "planetary", "general", "equatorial", "alt-az"
EXPECTED_TRAINS = [
    ("Seestar S30 Pro", 160, 5.33, 3.74, 2.24, 3.99, DS, AZ, False),
    ("Seestar S30 Pro · EQ mode (wedge)", 160, 5.33, 3.74, 2.24, 3.99, DS, EQ, False),
    ("GT71 + 0.8× reducer + ASI2600MC Pro", 336, 4.73, 2.31, 4.00, 2.68, DS, EQ, False),
    ('LX200 10" + ASI2600MC Pro', 1600, 6.30, 0.485, 0.841, 0.562, DS, EQ, False),
    ('LX200 10" + 0.8× reducer + ASI2600MC Pro', 1280, 5.04, 0.606, 1.052, 0.703, DS, EQ, True),
    ('LX200 10" + ASI662MC', 1600, 6.30, 0.374, 11.96 / 60, 6.73 / 60, PL, EQ, False),
    ('LX200 10" + Powermate 2.5× + ASI662MC', 4000, 15.75, 0.150, 0.0798, 0.0449, PL, EQ, True),
    ('LX200 10" + 0.8× reducer + ASI662MC', 1280, 5.04, 0.467, 0.249, 0.140, GEN, EQ, True),
]  # fmt: skip


def test_default_trains_order_and_computed_values():
    assert [row[0] for row in EXPECTED_TRAINS] == [train.name for train in DEFAULT_TRAINS]
    for name, efl, ratio, scale, width, height, purpose, mounting, nominal in EXPECTED_TRAINS:
        train = TRAINS[name]
        assert train.effective_focal_length_mm == pytest.approx(efl), name
        assert train.focal_ratio == pytest.approx(ratio, abs=0.005), name
        assert train.pixel_scale_arcsec == pytest.approx(scale, abs=0.005), name
        assert train.fov_width_deg == pytest.approx(width, rel=0.003), name
        assert train.fov_height_deg == pytest.approx(height, rel=0.003), name
        assert train.purpose == purpose and train.mounting == mounting, name
        assert train.nominal is nominal, name
        assert train.fov_diagonal_deg > max(train.fov_width_deg, train.fov_height_deg)


def test_default_train_notes_describe_mounts_and_nominal_factors():
    for train in DEFAULT_TRAINS:
        if train.telescope.name.startswith("Meade LX200"):
            assert "EQ6 Pro" in train.notes, train.name
            assert train.mounting is Mounting.EQUATORIAL
        if "reducer" in train.name and train.telescope.name.startswith("Meade"):
            assert "Home-made adapter" in train.notes
            assert "confirm with a plate solve" in train.notes
            assert train.modifier.factor == 0.8 and train.nominal
    assert TRAINS["GT71 + 0.8× reducer + ASI2600MC Pro"].modifier == MODIFIER_PRESETS[1]
    assert "EQ mode" in TRAINS["Seestar S30 Pro"].notes


def test_exact_fov_and_sensor_geometry():
    train = TRAINS["GT71 + 0.8× reducer + ASI2600MC Pro"]
    assert train.sensor_width_mm == pytest.approx(6248 * 3.76e-3)
    assert train.sensor_height_mm == pytest.approx(4176 * 3.76e-3)
    # 2·atan(w/2f), not the small-angle approximation.
    from math import atan, degrees

    assert train.fov_width_deg == pytest.approx(degrees(2 * atan(23.49248 / 672)))
    binned = replace(train, binning=3)
    assert (binned.width_px_binned, binned.height_px_binned) == (2082, 1392)
    assert binned.pixel_scale_arcsec == pytest.approx(3 * train.pixel_scale_arcsec)
    assert binned.fov_width_deg == train.fov_width_deg  # physical sensor, unbinned


@pytest.mark.parametrize(
    "build, message",
    [
        (lambda: TelescopeSpec("", 80, 400), "name"),
        (lambda: TelescopeSpec("Scope", 0, 400), "aperture"),
        (lambda: TelescopeSpec("Scope", 80, float("nan")), "focal length"),
        (lambda: TelescopeSpec("Scope", True, 400), "number"),
        (lambda: SensorSpec("Cam", 0, 100, 3.76), "width"),
        (lambda: SensorSpec("Cam", 100, 10.5, 3.76), "height"),
        (lambda: SensorSpec("Cam", 100, 100, -1), "Pixel"),
        (lambda: SensorSpec("Cam", 100, 100, 3.76, colour="yes"), "colour"),
        (lambda: FocalModifier("Odd", 0.1), "factor"),
        (lambda: FocalModifier("Odd", 10.5), "factor"),
        (lambda: FocalModifier("Odd", 0.8, nominal=1), "nominal"),
        (lambda: replace(DEFAULT_TRAINS[0], binning=0), "Binning"),
        (lambda: replace(DEFAULT_TRAINS[0], binning=9), "Binning"),
        (lambda: replace(DEFAULT_TRAINS[0], binning=2.0), "Binning"),
        (lambda: replace(DEFAULT_TRAINS[0], purpose="lunar"), "Unsupported"),
        (lambda: replace(DEFAULT_TRAINS[0], mounting="dobsonian"), "Unsupported"),
        (lambda: replace(DEFAULT_TRAINS[0], name="   "), "name"),
        (lambda: replace(DEFAULT_TRAINS[0], telescope=None), "telescope"),
        (lambda: replace(DEFAULT_TRAINS[0], notes="x" * 2001), "Notes"),
    ],
)
def test_optics_validation_rejects_bad_values(build, message):
    with pytest.raises(ValueError, match=message):
        build()


def test_optics_values_are_normalised():
    assert FocalModifier("Max", 10).factor == 10.0
    train = OpticalTrain(
        "  My train ",
        TelescopeSpec("Scope", 80, 480),
        SensorSpec("Cam", 100, 50, 4),
        purpose="planetary",
        mounting="alt-az",
    )
    assert train.name == "My train"
    assert train.purpose is TrainPurpose.PLANETARY and train.mounting is Mounting.ALT_AZ
    assert isinstance(train.telescope.aperture_mm, float)
    assert train.modifier is NO_MODIFIER and not train.nominal


# --- optics store -----------------------------------------------------------------------


def test_optics_store_defaults_without_writing(isolated_config):
    store = OpticsStore()
    assert store.path == isolated_config / "optical_trains.json"
    assert store.load() == DEFAULT_TRAINS
    assert not store.path.exists()


def test_optics_store_round_trip_and_empty_list(tmp_path):
    store = OpticsStore(tmp_path / "optical_trains.json")
    custom = replace(DEFAULT_TRAINS[2], name="GT71 binned", binning=2, notes="")
    trains = (*DEFAULT_TRAINS, custom)
    assert store.save_all(list(trains)) == trains
    assert store.load() == trains
    data = json.loads(store.path.read_text())
    assert data["version"] == 1 and len(data["trains"]) == len(trains)
    assert data["trains"][0]["mounting"] == "alt-az"
    assert data["trains"][4]["modifier"]["nominal"] is True
    assert not list(tmp_path.glob(".optical_trains-*"))
    store.save_all(())
    assert store.load() == ()


def test_optics_store_rejects_duplicates(tmp_path):
    store = OpticsStore(tmp_path / "optical_trains.json")
    with pytest.raises(ValueError, match="Duplicate"):
        store.save_all((DEFAULT_TRAINS[0], DEFAULT_TRAINS[0]))
    assert not store.path.exists()
    document = {"version": 1, "trains": [store_json(DEFAULT_TRAINS[0])] * 2}
    store.path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="Duplicate"):
        store.load()


def store_json(train):
    from aio_astro.services.optics import train_to_json

    return train_to_json(train)


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[]",
        '{"version": 2, "trains": []}',
        '{"version": "1", "trains": []}',
        '{"version": 1}',
        '{"version": 1, "trains": [{"name": "x"}]}',
    ],
)
def test_corrupt_optics_file_is_refused_and_preserved(tmp_path, content):
    store = OpticsStore(tmp_path / "optical_trains.json")
    store.path.write_text(content)
    with pytest.raises(ValueError, match=re.escape(str(store.path))):
        store.load()
    with pytest.raises(ValueError, match="optical trains"):
        store.save_all(DEFAULT_TRAINS)
    assert store.path.read_text() == content


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw.update(colour_mode="rgb"),  # unknown field would be lost on save
        lambda raw: raw["sensor"].update(width_px=100.0),
        lambda raw: raw["sensor"].update(colour=1),
        lambda raw: raw["telescope"].update(aperture_mm="254"),
        lambda raw: raw.update(binning=True),
        lambda raw: raw.update(mounting=3),
        lambda raw: raw["modifier"].pop("factor"),
    ],
)
def test_optics_file_fields_are_strict(tmp_path, mutate):
    raw = store_json(DEFAULT_TRAINS[3])
    mutate(raw)
    path = tmp_path / "optical_trains.json"
    path.write_text(json.dumps({"version": 1, "trains": [raw]}))
    with pytest.raises(ValueError, match="Unable to read optical trains"):
        OpticsStore(path).load()


# --- sites domain -----------------------------------------------------------------------


def mount_status(*, configured=False, observed_at=None):
    return MountStatus(
        Target("Mount", 2.5, 89),
        EquatorialSystem.TOPOCENTRIC,
        Observatory(52.2053, 0.1218, 15.0),
        False,
        False,
        True,
        observed_at or datetime(2026, 11, 17, 20, 31, 5, tzinfo=UTC),
        configured,
    )


def test_site_from_mount_records_provenance():
    site = site_from_mount("Seestar site", mount_status(configured=True), "Seestar S30 Pro")
    assert site.source is SiteSource.MOUNT
    assert site.location == Observatory(52.2053, 0.1218, 15.0)
    assert site.elevation_source == "configured"
    assert site.mount_name == "Seestar S30 Pro"
    assert site.captured_at == datetime(2026, 11, 17, 20, 31, 5, tzinfo=UTC)
    assert site.timezone == ""
    plus_one = timezone(timedelta(hours=1))
    reported = site_from_mount(
        "EQ6",
        mount_status(observed_at=datetime(2026, 11, 17, 21, 0, tzinfo=plus_one)),
        "EQ6 Pro",
        timezone="Europe/London",
    )
    assert reported.elevation_source == "mount"
    assert reported.captured_at == datetime(2026, 11, 17, 20, 0, tzinfo=UTC)
    assert reported.captured_at.tzinfo is UTC
    assert reported.timezone == "Europe/London"


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"name": " "}, "name"),
        ({"name": "x" * 81}, "80"),
        ({"location": (51, 0, 0)}, "latitude"),
        ({"timezone": "Mars/Olympus_Mons"}, "time zone"),
        ({"timezone": "../etc/passwd"}, "time zone"),
        ({"elevation_source": "guessed"}, "provenance"),
        ({"source": "gps"}, "provenance"),
        ({"elevation_source": "mount"}, "manually entered"),
        ({"source": SiteSource.MOUNT, "captured_at": datetime.now(UTC)}, "name the mount"),
        ({"source": SiteSource.MOUNT, "mount_name": "EQ6"}, "when"),
        ({"captured_at": datetime(2026, 11, 17, 20, 0)}, "timezone-aware"),
        ({"horizon_altitude_deg": 61}, "Horizon"),
        ({"horizon_altitude_deg": -1}, "Horizon"),
        ({"horizon_altitude_deg": float("nan")}, "Horizon"),
        ({"notes": None}, "notes"),
    ],
)
def test_site_validation(kwargs, message):
    values = {"name": "Home", "location": HOME} | kwargs
    with pytest.raises(ValueError, match=message):
        ObservingSite(**values)


def test_site_normalisation():
    site = ObservingSite("  Back garden ", HOME, " Europe/London ", horizon_altitude_deg=15)
    assert site.name == "Back garden" and site.timezone == "Europe/London"
    assert site.horizon_altitude_deg == 15.0 and site.source is SiteSource.MANUAL
    edited = ObservingSite(
        "Edited", HOME, source="mount", elevation_source="manual", mount_name="EQ6",
        captured_at=datetime.now(UTC),
    )  # fmt: skip
    assert edited.source is SiteSource.MOUNT  # mount lat/lon, elevation typed by the user


# --- sites store ------------------------------------------------------------------------


def test_site_store_round_trip_default_rename_and_delete(isolated_config):
    store = SiteStore()
    assert store.path == isolated_config / "sites.json"
    assert store.load() == SiteBook({}, None)
    assert not store.path.exists()

    home = ObservingSite("Home", HOME, "Europe/London", horizon_altitude_deg=10, notes="Patio")
    dark = site_from_mount("Dark site", mount_status(configured=True), "Seestar S30 Pro")
    store.save(home)
    book = store.save(dark)
    assert list(book.sites) == ["Home", "Dark site"] and book.default is None
    assert store.set_default("Home").default_site == home

    loaded = store.load()
    assert loaded.sites == {"Home": home, "Dark site": dark}
    assert loaded.default == "Home"
    raw = json.loads(store.path.read_text())
    assert raw["version"] == 1 and raw["default"] == "Home"
    assert raw["sites"][1]["captured_at"] == "2026-11-17T20:31:05+00:00"
    assert raw["sites"][1]["elevation_source"] == "configured"

    updated = replace(home, horizon_altitude_deg=20)
    assert store.save(updated).sites["Home"].horizon_altitude_deg == 20
    renamed = store.save(replace(updated, name="Garden"), previous_name="Home")
    assert list(renamed.sites) == ["Garden", "Dark site"] and renamed.default == "Garden"
    with pytest.raises(ValueError, match="already saved"):
        store.save(replace(updated, name="Dark site"), previous_name="Garden")
    with pytest.raises(ValueError, match="No saved site"):
        store.save(home, previous_name="Nowhere")

    assert store.delete("Garden").default is None
    assert list(store.load().sites) == ["Dark site"]
    with pytest.raises(ValueError, match=re.escape(str(store.path))):
        store.delete("Garden")
    with pytest.raises(ValueError, match="No saved site"):
        store.set_default("Garden")
    assert store.set_default(None).default is None
    assert not list(isolated_config.glob(".sites-*"))


def test_site_book_is_read_only_and_consistent():
    home = ObservingSite("Home", HOME)
    book = SiteBook({"Home": home}, "Home")
    with pytest.raises(TypeError):
        book.sites["Other"] = home
    with pytest.raises(ValueError, match="default"):
        SiteBook({"Home": home}, "Away")
    with pytest.raises(ValueError, match="match"):
        SiteBook({"Away": home}, None)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{broken",
        '{"version": 2, "default": null, "sites": []}',
        '{"version": 1, "sites": []}',
        '{"version": 1, "default": "Home", "sites": []}',
        '{"version": 1, "default": 3, "sites": []}',
        '{"version": 1, "default": null, "sites": [{"name": "Home"}]}',
    ],
)
def test_damaged_site_file_is_refused_and_never_overwritten(tmp_path, content):
    store = SiteStore(tmp_path / "sites.json")
    store.path.write_text(content)
    with pytest.raises(ValueError, match=re.escape(str(store.path))):
        store.load()
    for edit in (
        lambda: store.save(ObservingSite("Home", HOME)),
        lambda: store.delete("Home"),
        lambda: store.set_default(None),
    ):
        with pytest.raises(ValueError, match="Unable to read saved sites"):
            edit()
    assert store.path.read_text() == content


def site_document(*sites, default=None):
    return {"version": 1, "default": default, "sites": list(sites)}


def raw_site(**changes):
    return {
        "name": "Home",
        "location": {"latitude": 51.4769, "longitude": 0.0, "elevation_m": 46.0},
    } | changes


@pytest.mark.parametrize(
    "document, message",
    [
        (site_document(raw_site(), raw_site()), "Duplicate"),
        (site_document(raw_site(colour="red")), "unknown fields"),
        (site_document(raw_site(captured_at="2026-11-17T20:31:05")), "UTC offset"),
        (site_document(raw_site(captured_at=12)), "ISO 8601"),
        (site_document(raw_site(timezone=5)), "text"),
        (site_document(raw_site(location={"latitude": "51", "longitude": 0, "elevation_m": 0})),
         "number"),
        (site_document(raw_site(location={"latitude": True, "longitude": 0, "elevation_m": 0})),
         "number"),
        (site_document(raw_site(location={"latitude": 91, "longitude": 0, "elevation_m": 0})),
         "Latitude"),
        (site_document(raw_site(source="mount")), "name the mount"),
    ],
)  # fmt: skip
def test_site_file_contents_are_validated(tmp_path, document, message):
    path = tmp_path / "sites.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match=message):
        SiteStore(path).load()


def test_minimal_site_entry_uses_documented_defaults(tmp_path):
    path = tmp_path / "sites.json"
    path.write_text(json.dumps(site_document(raw_site())))
    site = SiteStore(path).load().sites["Home"]
    assert site == ObservingSite("Home", Observatory(51.4769, 0.0, 46.0))


def test_local_timezone_name(tmp_path, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    link = tmp_path / "localtime"
    try:
        os.symlink("/var/db/timezone/zoneinfo/Europe/London", link)
    except OSError as exc:  # Windows needs Developer Mode or admin rights for symlinks.
        pytest.skip(f"Cannot create symlinks here: {exc}")
    assert local_timezone_name(link) == "Europe/London"
    relative = tmp_path / "relative"
    os.symlink("../usr/share/zoneinfo/posix/America/New_York", relative)
    assert local_timezone_name(relative) == "America/New_York"
    bogus = tmp_path / "bogus"
    os.symlink("/usr/share/zoneinfo/Not/AZone", bogus)
    assert local_timezone_name(bogus) == "UTC"
    regular = tmp_path / "regular"
    regular.write_text("TZif")
    assert local_timezone_name(regular) == "UTC"
    assert local_timezone_name(tmp_path / "missing") == "UTC"
    monkeypatch.setenv("TZ", ":Asia/Tokyo")
    assert local_timezone_name(link) == "Asia/Tokyo"
    monkeypatch.setenv("TZ", "not a zone")
    assert local_timezone_name(link) == "Europe/London"
    assert local_timezone_name() in __import__("zoneinfo").available_timezones() | {"UTC"}


# --- Remembered frame selection ---------------------------------------------------------


def test_frame_state_first_run_ticks_the_gt71_and_round_trips(isolated_config):
    from aio_astro.domain.optics import DEFAULT_FRAME_TRAIN
    from aio_astro.services.frame_state import FrameState, FrameStateStore, first_run_state

    store = FrameStateStore()
    assert store.path == isolated_config / "atlas_frames.json"
    assert store.load() is None and not store.path.exists()
    assert first_run_state(DEFAULT_TRAINS) == FrameState((DEFAULT_FRAME_TRAIN,))
    assert TRAINS[DEFAULT_FRAME_TRAIN].purpose is TrainPurpose.DEEP_SKY
    assert TRAINS[DEFAULT_FRAME_TRAIN].mounting is Mounting.EQUATORIAL
    others = [train for train in DEFAULT_TRAINS if train.name != DEFAULT_FRAME_TRAIN]
    assert first_run_state(others).ticked == (others[0].name,)
    assert first_run_state(()) == FrameState()
    state = FrameState(("A", "B", "A"), 395.0, "view")
    assert state.ticked == ("A", "B") and state.angle_deg == 35.0
    store.save(state)
    assert store.load() == state
    assert json.loads(store.path.read_text())["version"] == 1
    store.save(FrameState())
    assert store.load() == FrameState()


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        '{"version": 2, "ticked": [], "angle_deg": 0, "anchor": "selected"}',
        '{"version": 1, "ticked": [], "angle_deg": "0", "anchor": "selected"}',
        '{"version": 1, "ticked": [], "angle_deg": 0, "anchor": "elsewhere"}',
        '{"version": 1, "ticked": [3], "angle_deg": 0, "anchor": "selected"}',
        '{"version": 1, "ticked": [], "angle_deg": 0, "anchor": "view", "extra": 1}',
    ],
)
def test_damaged_frame_state_is_refused_and_never_overwritten(tmp_path, content):
    from aio_astro.services.frame_state import FrameState, FrameStateStore

    store = FrameStateStore(tmp_path / "atlas_frames.json")
    store.path.write_text(content)
    with pytest.raises(ValueError, match=re.escape(str(store.path))):
        store.load()
    with pytest.raises(ValueError):
        store.save(FrameState(("GT71",)))
    assert store.path.read_text() == content
