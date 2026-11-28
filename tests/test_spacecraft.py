"""Bundled spacecraft trajectories against independent JPL Horizons observer ephemerides.

``data/horizons_spacecraft_observer.json`` was recorded on 2026-11-21 from the Horizons API
(EPHEM_TYPE=OBSERVER, CENTER=coord@399 at the app's default Greenwich site, QUANTITIES=1,20,
EXTRA_PREC=YES): Horizons' own light-time-corrected topocentric astrometric RA/Dec and range.
It is a separate Horizons product from the geocentric state vectors bundled with the app.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import SkyCoord

from aio_astro.domain.models import Observatory
from aio_astro.sky import spacecraft
from aio_astro.sky.ephemeris import (
    BODY_NAMES,
    available_satellites,
    available_spacecraft,
    body_directions,
    body_position,
    body_target,
    is_body_name,
    solar_system,
    spacecraft_altitudes,
)
from aio_astro.sky.spacecraft import SpacecraftCoverageError, hermite, parse

FIXTURE = json.loads(
    (Path(__file__).parent / "data" / "horizons_spacecraft_observer.json").read_text()
)
SITE = Observatory(
    FIXTURE["site"]["latitude_deg"],
    FIXTURE["site"]["east_longitude_deg"],
    FIXTURE["site"]["elevation_m"],
)
NOW = datetime(2026, 11, 21, 22, 0, tzinfo=UTC)
AU_KM = 149_597_870.7
EXPECTED = {
    "Voyager 1", "Voyager 2", "New Horizons", "Pioneer 10", "Pioneer 11", "JWST", "Euclid",
    "Gaia", "Europa Clipper", "JUICE", "Lucy", "Psyche", "Juno", "Parker Solar Probe",
    "Solar Orbiter", "BepiColombo", "OSIRIS-APEX", "Hera", "Hayabusa2",
}  # fmt: skip


def test_hermite_reproduces_cubic_motion_exactly():
    def state(t):
        s = t * 86400.0
        return np.array([1 + 2 * s + 3e-6 * s**2 - 4e-11 * s**3, -s, 7.0]), np.array(
            [2 + 6e-6 * s - 12e-11 * s**2, -1.0, 0.0]
        )

    nodes = np.array([0.0, 0.7, 2.0])
    positions, velocities = zip(*(state(t) for t in nodes), strict=True)
    query = np.linspace(0, 2, 41)
    expected = np.array([state(t)[0] for t in query])
    np.testing.assert_allclose(hermite(nodes, positions, velocities, query), expected, rtol=1e-12)
    with pytest.raises(ValueError):
        hermite(nodes, positions, velocities, [2.1])


def test_bundled_data_is_valid_and_attributed():
    data = spacecraft.spacecraft_data()
    names = {item.name for item in data.trajectories}
    assert names == EXPECTED
    assert data.fetched == "2026-11-21" and data.tolerance_arcsec == 0.1
    for item in data.trajectories:
        assert np.all(np.diff(item.days) > 0)
        assert item.max_error_arcsec <= 2.0, item.name  # build rejects anything worse
        assert item.source and item.horizons_id.startswith("-")
        assert item.start <= NOW <= item.end, item.name
    assert spacecraft.find("webb").name == "JWST"
    assert spacecraft.find("OSIRIS-REx").name == "OSIRIS-APEX"
    readme = (Path(spacecraft.__file__).parents[1] / "data" / "README.md").read_text()
    assert "JPL Horizons" in readme and "spacecraft.json.gz" in readme


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda c: f"{c['name']}@{c['utc']}")
def test_topocentric_position_matches_horizons(case):
    when = datetime.fromisoformat(case["utc"])
    position = body_position(case["name"], SITE, when)
    ours = SkyCoord(position.ra_deg * u.deg, position.dec_deg * u.deg)
    horizons = SkyCoord(case["ra_deg"] * u.deg, case["dec_deg"] * u.deg)
    error = ours.separation(horizons).arcsec
    range_km = case["range_au"] * AU_KM
    # Geocentric states keep even the Europa Clipper flyby (7,800 km) within 0.1″; the
    # limit leaves room for offline Earth orientation and the 0.1″ interpolation tolerance.
    limit = 0.5
    assert error < limit, f"{case['name']}: {error:.3f}″"
    assert position.distance_km == pytest.approx(range_km, rel=1e-6, abs=0.5)
    assert position.kind == "Spacecraft" and position.angular_diameter_arcsec == 0


def test_light_time_is_the_distance_over_c():
    voyager = body_position("Voyager 1", SITE, NOW)
    assert voyager.light_time_s == pytest.approx(voyager.distance_km / 299792.458, rel=1e-6)
    assert 23 * 3600 < voyager.light_time_s < 25 * 3600  # 173 AU in 2026


def test_solar_system_lists_planets_then_covered_spacecraft_only():
    names = [body.name for body in solar_system(SITE, NOW)]
    assert tuple(names[: len(BODY_NAMES)]) == BODY_NAMES
    probes = [body.name for body in solar_system(SITE, NOW) if body.kind == "Spacecraft"]
    assert set(probes) == EXPECTED and names[-len(probes) :] == probes
    hera = spacecraft.find("Hera")
    later = hera.end + timedelta(days=10)
    assert "Hera" not in {item.name for item in available_spacecraft(later)}
    assert "Hera" not in [body.name for body in solar_system(SITE, later)]
    with pytest.raises(SpacecraftCoverageError, match="Hera trajectory data covers"):
        body_target("Hera", SITE, later)


def test_trajectory_start_allows_for_light_time():
    voyager = spacecraft.find("Voyager 1")
    early = voyager.start + timedelta(hours=1)  # emission time would precede the data
    assert voyager not in available_spacecraft(early)
    with pytest.raises(SpacecraftCoverageError):
        body_position("Voyager 1", SITE, early)


def test_altitude_track_follows_a_fast_earth_flyby():
    start = datetime(2026, 12, 3, 19, 30, tzinfo=UTC)
    times = [start + timedelta(minutes=5 * i) for i in range(19)]
    track = spacecraft_altitudes("Europa Clipper", SITE, times)
    single = [body_position("Europa Clipper", SITE, when).altitude_deg for when in times]
    np.testing.assert_allclose(track, single, atol=1e-6)
    assert np.ptp(track) > 30  # moves tens of degrees across the sky in 90 minutes


def test_body_names_include_spacecraft_and_aliases():
    for name in ("voyager 1", "Webb", "OSIRIS-REx", "Jupiter", "Moon"):
        assert is_body_name(name)
    assert not is_body_name("M31") and not is_body_name("Pathfinder")


def test_geocentric_directions_state_their_parallax_bound():
    topocentric = {d.name: d for d in body_directions(SITE, NOW)}
    geocentric = {d.name: d for d in body_directions(None, NOW)}
    moons = {item.name for item in available_satellites(NOW)}
    assert set(geocentric) == set(BODY_NAMES) | EXPECTED | moons
    for name in ("JWST", "Voyager 1", "Moon", "Jupiter"):
        a, b = topocentric[name], geocentric[name]
        shift = SkyCoord(a.ra_deg * u.deg, a.dec_deg * u.deg).separation(
            SkyCoord(b.ra_deg * u.deg, b.dec_deg * u.deg)
        )
        assert a.parallax_bound_arcsec == 0 and not b.topocentric
        assert shift.arcsec <= b.parallax_bound_arcsec + 0.5, name
    assert geocentric["JWST"].parallax_bound_arcsec > 600  # 1.5 million km away
    assert geocentric["Voyager 1"].parallax_bound_arcsec < 0.1


def test_parse_rejects_unusable_documents():
    item = {
        "name": "Probe",
        "description": "",
        "horizons_id": "-1",
        "horizons_name": "Probe",
        "source": "test",
        "max_error_km": 0,
        "max_error_arcsec": 0,
        "t": [0.0, 1.0],
        "p": [1.0, 0, 0, 2.0, 0, 0],
        "v": [0.0] * 6,
    }
    good = {"format": 1, "centre": "geocentre", "fetched": "x", "tolerance_arcsec": 0.1}
    assert parse({**good, "spacecraft": [item]}).trajectories[0].name == "Probe"
    with pytest.raises(ValueError):
        parse({**good, "centre": "barycentre", "spacecraft": [item]})
    with pytest.raises(ValueError):
        parse({**good, "spacecraft": [{**item, "t": [1.0, 0.0]}]})
    with pytest.raises(ValueError):
        parse({**good, "spacecraft": [item, {**item, "name": "probe"}]})


def test_trajectory_is_read_only():
    item = spacecraft.find("Voyager 1")
    with pytest.raises(ValueError):
        item.position_km[0, 0] = 0.0
