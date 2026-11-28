"""Disc orientation, moons and surface features against independent JPL Horizons values.

``data/horizons_disc_geometry.json`` was recorded on 2026-11-21 from the Horizons API from the
app's default Greenwich site (OBSERVER ephemerides: sub-observer and sub-solar points, the
north pole's position angle, astrometric RA/Dec). Those come from Horizons' own rotation models
and satellite ephemerides, independently of the bundled moon tables and the IAU formulae here.
"""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import TETE, SkyCoord, get_body_barycentric_posvel
from astropy.time import Time

from aio_astro.domain.models import Observatory
from aio_astro.sky import features, satellites
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.disc import (
    DiscGeometry,
    limb_outline,
    lit_outline,
    planetographic_deg,
    position_angle_deg,
    ring_outline,
    rotation_elements,
    satellite_view,
    solar_longitude_deg,
    visible_region,
)
from aio_astro.sky.ephemeris import (
    BODY_NAMES,
    available_satellites,
    body_directions,
    body_position,
    is_body_name,
    satellite_altitudes,
    solar_system,
)

FIXTURE = json.loads((Path(__file__).parent / "data" / "horizons_disc_geometry.json").read_text())
SITE = Observatory(
    FIXTURE["site"]["latitude_deg"],
    FIXTURE["site"]["east_longitude_deg"],
    FIXTURE["site"]["elevation_m"],
)
NOW = datetime(2026, 11, 21, 22, 0, tzinfo=UTC)
MOON_IDS = {
    "401": "Phobos", "402": "Deimos", "501": "Io", "502": "Europa", "503": "Ganymede",
    "504": "Callisto", "601": "Mimas", "602": "Enceladus", "603": "Tethys", "604": "Dione",
    "605": "Rhea", "606": "Titan", "607": "Hyperion", "608": "Iapetus", "701": "Ariel",
    "702": "Umbriel", "703": "Titania", "704": "Oberon", "705": "Miranda", "801": "Triton",
}  # fmt: skip


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _angle(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def _true_of_date(vector, when: datetime) -> np.ndarray:
    coord = SkyCoord(*np.asarray(vector), representation_type="cartesian", frame="icrs")
    with offline_astrometry():
        tete = coord.transform_to(TETE(obstime=Time(when)))
    return tete.cartesian.xyz.value


@pytest.mark.parametrize("case", FIXTURE["discs"], ids=lambda c: f"{c['name']}@{c['utc']}")
def test_disc_orientation_matches_horizons(case):
    when = _when(case["utc"])
    body = body_position(case["name"], SITE, when)
    g = body.disc
    assert g is not None
    # Horizons uses DE-based models for the Moon; the IAU series agree to a few hundredths.
    limit = 0.15 if case["name"] == "Moon" else 0.06
    assert _angle(g.central_meridian_deg, case["observer_sub_lon_deg"]) < limit
    latitude = planetographic_deg(case["name"], g.sub_observer_latitude_deg)
    assert latitude == pytest.approx(case["observer_sub_lat_deg"], abs=0.05)
    assert _angle(g.sub_solar_longitude_deg, case["sun_sub_lon_deg"]) < limit + 0.05
    sun_latitude = planetographic_deg(case["name"], g.sub_solar_latitude_deg)
    assert sun_latitude == pytest.approx(case["sun_sub_lat_deg"], abs=0.05)
    pole = position_angle_deg(_true_of_date(g.pole, when), _true_of_date(-g.to_observer, when))
    assert _angle(pole, case["pole_angle_deg"]) < 0.05


def test_moons_sit_where_horizons_puts_them_relative_to_their_planet():
    parents = {c["name"]: c for c in FIXTURE["discs"] if c["utc"].startswith("2026-11-21")}
    seen = {b.name: b for b in solar_system(SITE, NOW)}
    for case in FIXTURE["moons"]:
        name = MOON_IDS[case["horizons_id"]]
        parent = parents[case["parent"]]
        theirs = SkyCoord(parent["ra_deg"] * u.deg, parent["dec_deg"] * u.deg).spherical_offsets_to(
            SkyCoord(case["ra_deg"] * u.deg, case["dec_deg"] * u.deg)
        )
        ours_planet, ours_moon = seen[case["parent"]], seen[name]
        ours = SkyCoord(
            ours_planet.ra_deg * u.deg, ours_planet.dec_deg * u.deg
        ).spherical_offsets_to(SkyCoord(ours_moon.ra_deg * u.deg, ours_moon.dec_deg * u.deg))
        error = np.hypot(
            (ours[0] - theirs[0]).to_value(u.arcsec), (ours[1] - theirs[1]).to_value(u.arcsec)
        )
        assert error < 0.2, f"{name}: {error:.3f}″ from Horizons relative to {case['parent']}"
        assert ours_moon.kind == satellites.KIND and ours_moon.parent == case["parent"]
        assert ours_moon.view is not None


def test_bundled_moon_table_is_valid_and_attributed():
    data = satellites.satellite_data()
    assert {item.name for item in data.satellites} == set(MOON_IDS.values())
    assert data.tolerance_arcsec == 0.1
    for item in data.satellites:
        assert item.max_error_arcsec <= 0.15, item.name
        assert item.start <= NOW <= item.end
        assert item.source and item.radius_km > 0
    assert satellites.find("jupiter iii").name == "Ganymede"
    assert is_body_name("Titan") and is_body_name("Saturn VI") and not is_body_name("Vulcan")
    readme = (Path(satellites.__file__).parents[1] / "data" / "README.md").read_text()
    assert "satellites.json.gz" in readme and "lunar_features.json.gz" in readme


def test_solar_system_lists_planets_then_moons_then_spacecraft():
    names = [b.name for b in solar_system(SITE, NOW)]
    assert tuple(names[: len(BODY_NAMES)]) == BODY_NAMES
    moons = [item.name for item in available_satellites(NOW)]
    assert names[len(BODY_NAMES) : len(BODY_NAMES) + len(moons)] == moons
    geocentric = {d.name: d for d in body_directions(None, NOW)}
    assert geocentric["Titan"].kind == satellites.KIND and geocentric["Titan"].parent == "Saturn"


def test_moon_altitude_track_matches_single_positions():
    times = [NOW + timedelta(hours=h) for h in range(6)]
    track = satellite_altitudes("Io", SITE, times)
    single = [body_position("Io", SITE, when).altitude_deg for when in times]
    np.testing.assert_allclose(track, single, atol=1e-6)


def test_jupiter_systems_ii_and_iii_match_the_baa_conversion():
    # BAA Report no. 4 (2025 Dec 31) quotes Dec 10 positions in both systems: oval BA at
    # L3 214 / L2 332 and Spot Q at L3 185 / L2 303, i.e. L2 − L3 = 118°.
    g = body_position("Jupiter", SITE, datetime(2025, 12, 10, 0, 0, tzinfo=UTC)).disc
    assert _angle(g.system_ii_to_iii(332.0), 214.0) < 1.0
    assert _angle(g.jupiter_system(2) - g.jupiter_system(3), 118.0) < 1.0


def test_mars_solar_longitude():
    # Mars24 (Allison & McEwen 2000) worked example: 2000 Jan 6 0h TT, Ls = 277.18758°.
    when = Time("2000-01-06T00:00:00", scale="tt")
    with offline_astrometry():
        mars = get_body_barycentric_posvel("mars", when, ephemeris="builtin")
        sun = get_body_barycentric_posvel("sun", when, ephemeris="builtin")
    r = (mars[0] - sun[0]).xyz.to_value(u.km)
    v = (mars[1] - sun[1]).xyz.to_value(u.km / u.s)
    ra, dec, _ = (np.radians(x) for x in rotation_elements("Mars", 0.0 + (when.tdb.jd - 2451545)))
    pole = np.array([np.cos(ra) * np.cos(dec), np.sin(ra) * np.cos(dec), np.sin(dec)])
    assert solar_longitude_deg(pole, np.cross(r, v), -r) == pytest.approx(277.18758, abs=0.1)
    # Mars Year 38 began (Ls 0°) on 2024 Nov 12.
    season = features.mars_season_at(SITE, datetime(2024, 11, 12, 12, 0, tzinfo=UTC))
    assert _angle(season.solar_longitude_deg, 0.0) < 0.6


def test_saturn_ring_plane_crossing_of_2025():
    crossing = datetime(2025, 3, 23, 12, tzinfo=UTC)  # Earth crossed the ring plane that day
    tilt = features.ring_tilt(body_position("Saturn", SITE, crossing).disc)
    assert abs(tilt.earth_deg) < 0.1
    later = features.ring_tilt(body_position("Saturn", SITE, NOW).disc)
    assert later.earth_deg < -5 and later.sun_deg < -5 and later.lit_face_visible
    assert "south face, lit" in later.text()


def test_grs_transits_put_the_spot_on_the_central_meridian():
    spot = features.GreatRedSpot(90.0, date(2026, 11, 1), 1.0, "test")

    def at(when):
        return body_position("Jupiter", SITE, when).disc

    transits = features.grs_transits(at, spot, NOW, 30.0)
    assert len(transits) == 3
    for when in transits:
        assert _angle(at(when).jupiter_system(2), spot.longitude_at(when)) < 0.05
    gaps = [(b - a).total_seconds() / 3600 for a, b in zip(transits, transits[1:], strict=False)]
    assert all(9.8 < gap < 10.05 for gap in gaps)
    state = features.grs_state(at(transits[0]), spot, transits[0])
    assert state.visible and abs(state.from_central_meridian_deg) < 0.1
    assert "extrapolated" in features.DEFAULT_GRS.provenance(NOW)


def _synthetic(observer, sun, radius=1000.0, polar=900.0) -> DiscGeometry:
    observer = np.asarray(observer, float) / np.linalg.norm(observer)
    sun = np.asarray(sun, float) / np.linalg.norm(sun)
    east = np.cross([0.0, 0.0, 1.0], -observer)
    if np.linalg.norm(east) < 1e-9:  # looking along the pole
        east = np.array([0.0, 1.0, 0.0])
    east /= np.linalg.norm(east)
    return DiscGeometry(
        "Jupiter", radius, polar, 1e8, np.eye(3), observer, sun, east,
        np.cross(-observer, east), 0.0,
    )  # fmt: skip


def test_satellite_transit_occultation_eclipse_and_shadow():
    g = _synthetic([1, 0, 0], [1, 0.02, 0])
    front = satellite_view(g, [3000.0, 0, 0])
    assert front.transit and not front.occulted and not front.eclipsed
    assert front.shadow_east_arcsec is not None  # shadow falls on the visible disc
    behind = satellite_view(g, [-3000.0, 0, 0])
    assert behind.occulted and behind.eclipsed and behind.status == "occulted"
    aside = satellite_view(g, [0, 3000.0, 0])
    assert aside.status is None and aside.shadow_east_arcsec is None


def test_outlines_stay_on_the_disc_and_phase_area_matches_illumination():
    g = _synthetic([1, 0.3, 0.4], [0.2, 1, 0.1], radius=1000.0, polar=1000.0)
    limb = limb_outline(g)
    r_limb = np.hypot(limb[:, 0], limb[:, 1])
    assert np.ptp(r_limb) < 1e-6
    lit = lit_outline(g, 400)
    area = 0.5 * abs(np.sum(lit[:, 0] * np.roll(lit[:, 1], 1) - np.roll(lit[:, 0], 1) * lit[:, 1]))
    phase = np.arccos(np.dot(g.to_observer, g.to_sun))
    assert area / (np.pi * r_limb[0] ** 2) == pytest.approx((1 + np.cos(phase)) / 2, abs=0.01)
    lat = np.full(72, 70.0)
    lon = np.linspace(0, 360, 72, endpoint=False)
    cap = visible_region(g, lat, lon, planetographic=False)
    assert cap.size and np.all(np.hypot(cap[:, 0], cap[:, 1]) <= r_limb[0] * (1 + 1e-6))
    hidden = visible_region(_synthetic([0, 0, -1], [0, 0, -1]), lat, lon, planetographic=False)
    assert hidden.size == 0  # the north cap seen from far south
    ring = ring_outline(g, 2000.0, front=True)
    assert ring.shape[1] == 2 and len(ring) > 10


def test_lunar_features_and_terminator():
    moon = body_position("Moon", SITE, NOW)
    views = features.lunar_views(moon.disc, minimum_km=50.0)
    names = {v.feature.name for v in views}
    assert {"Mare Imbrium", "Copernicus", "Tycho"} <= names
    assert all(v.facing > 0 for v in views)
    data = features.lunar_features()
    assert "USGS" in data.source and len(data.features) > 500
    colongitude = moon.disc.colongitude_deg()
    assert 0 <= colongitude < 360
    lit = [v for v in views if v.sun_altitude_deg > 0]
    assert lit and len(lit) < len(views) or moon.illuminated_fraction > 0.98


def test_details_notes_for_planets_and_moons():
    from aio_astro.sky.body_notes import body_notes

    seen = {b.name: b for b in solar_system(SITE, NOW)}
    moons = [b for b in seen.values() if b.parent]
    jupiter = "\n".join(body_notes(seen["Jupiter"], NOW, SITE, moons=moons))
    assert "System II" in jupiter and "GRS transits:" in jupiter and "extrapolated" in jupiter
    assert "Moons: Io" in jupiter
    saturn = "\n".join(body_notes(seen["Saturn"], NOW, SITE, moons=moons))
    assert "Rings open" in saturn and "south pole tipped towards Earth" in saturn
    mars = "\n".join(body_notes(seen["Mars"], NOW, SITE))
    assert "northern spring" in mars and "seasonal cap size is not modelled" in mars
    moon = "\n".join(body_notes(seen["Moon"], NOW, SITE))
    assert "Libration" in moon and "colongitude" in moon
    titan = body_notes(seen["Titan"], NOW, SITE)
    assert titan[0].startswith("Saturn VI · about mag") and "of Saturn" in titan[0]
    assert any("JPL Horizons" in line for line in titan)


def test_grs_store_round_trip_and_refuses_damage(tmp_path):
    from aio_astro.services.grs_store import GrsStore

    store = GrsStore(tmp_path / "grs.json")
    assert store.load() == features.DEFAULT_GRS
    spot = features.GreatRedSpot(95.5, date(2026, 11, 1), 1.2, "JUPOS chart")
    store.save(spot)
    assert store.load() == spot
    (tmp_path / "grs.json").write_text("{broken")
    with pytest.raises(ValueError, match="Great Red Spot"):
        store.load()
    with pytest.raises(ValueError):
        store.save(spot)  # never overwrite a file that cannot be read
    with pytest.raises(ValueError):
        features.GreatRedSpot(400.0, date(2026, 1, 1), 0.0, "bad")
