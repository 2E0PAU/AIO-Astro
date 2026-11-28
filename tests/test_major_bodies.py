"""Bundled Moon and planet positions against independent JPL Horizons observer ephemerides.

``data/horizons_major_bodies_observer.json`` was recorded on 2026-11-28 from the Horizons API
(EPHEM_TYPE=OBSERVER from the app's default Greenwich site, QUANTITIES=1,20): Horizons' own
light-time-corrected topocentric astrometric RA/Dec and range at five dates across the bundled
2000–2050 span. It is a separate Horizons product from the state vectors fitted into the app.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.time import Time

from aio_astro.domain.models import Observatory
from aio_astro.sky import major_bodies
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.ephemeris import BODY_NAMES, body_position, moon_altitudes
from aio_astro.sky.spacecraft import tdb_days

FIXTURE = json.loads(
    (Path(__file__).parent / "data" / "horizons_major_bodies_observer.json").read_text()
)
SITE = Observatory(
    FIXTURE["site"]["latitude_deg"],
    FIXTURE["site"]["east_longitude_deg"],
    FIXTURE["site"]["elevation_m"],
)
AU_KM = 149_597_870.7
BUNDLED = (set(BODY_NAMES) - {"Sun"}) | {"Earth"}  # Earth only corrects Astropy's Earth


def test_bundled_table_is_valid_and_attributed():
    data = major_bodies.major_body_data()
    assert set(data.tables) == BUNDLED and data.tolerance_arcsec == 0.1
    assert data.tables["Moon"].centre == "geocentre"
    for item in data.tables.values():
        assert item.max_error_arcsec <= 0.15, item.name
        assert item.start_days <= -0.5 and item.end_days >= 18262.5  # 2000-01-01 .. 2050-01-01
        assert item.source and item.horizons_name.startswith(item.name)
    assert "2000-01-01" in data.span_text
    readme = (Path(major_bodies.__file__).parents[1] / "data" / "README.md").read_text()
    assert "major_bodies.json.gz" in readme


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda c: f"{c['name']}@{c['utc'][:10]}")
def test_topocentric_position_matches_horizons(case):
    position = body_position(case["name"], SITE, datetime.fromisoformat(case["utc"]))
    ours = SkyCoord(position.ra_deg * u.deg, position.dec_deg * u.deg)
    error = ours.separation(SkyCoord(case["ra_deg"] * u.deg, case["dec_deg"] * u.deg)).arcsec
    # The fit is within 0.15″; the margin covers offline Earth orientation (UT1 − UTC is not
    # known for future dates), which moves the Moon's topocentric parallax slightly.
    limit = 0.3 if case["name"] == "Moon" else 0.2
    assert error < limit, f"{case['name']}: {error:.3f}″"
    # Saturn's centre moves ~290 km with Titan; the fit keeps that within 0.05″.
    assert position.distance_km == pytest.approx(case["range_au"] * AU_KM, rel=5e-7, abs=50.0)
    assert "JPL Horizons" in position.source


def test_outside_the_span_falls_back_to_astropy_and_says_so():
    old = body_position("Jupiter", SITE, datetime(1990, 1, 1, tzinfo=UTC))
    assert "Astropy" in old.source and "outside the bundled" in old.source
    assert "Astropy" in body_position("Sun", SITE, datetime(2026, 11, 28, tzinfo=UTC)).source


def test_a_track_across_the_span_edge_mixes_sources_smoothly():
    item = major_bodies.table("Moon")
    assert item is not None
    edge = item.end_days
    days = edge + np.linspace(-0.5, 0.5, 11)
    with offline_astrometry():
        position, bundled = major_bodies.barycentric_km("Moon", days)
    assert bundled[:5].all() and not bundled[-5:].any()
    step = np.linalg.norm(np.diff(position, axis=0), axis=1)
    assert np.ptp(step) < 2000.0  # no jump where the source changes (km per 0.1 d)


def test_lunar_altitude_track_matches_single_positions():
    start = datetime(2026, 11, 28, 18, tzinfo=UTC)
    times = [start + timedelta(minutes=30 * i) for i in range(8)]
    track = moon_altitudes(SITE, times)
    single = [body_position("Moon", SITE, when).altitude_deg for when in times]
    np.testing.assert_allclose(track, single, atol=1e-6)


def test_parse_rejects_unusable_documents():
    data = major_bodies.major_body_data()
    with pytest.raises(ValueError):
        major_bodies.parse({"format": 2, "bodies": []})
    item = data.tables["Neptune"]
    raw = {
        "name": "Neptune", "horizons_id": "899", "horizons_name": "Neptune (899)",
        "source": "test", "centre": "elsewhere", "start_days": 0.0, "segment_days": 10.0,
        "frame": list(np.eye(3).ravel()), "circle_km": 1.0, "phase_rad": 0.0,
        "rate_rad_per_day": 0.0, "quantum_km": 1.0, "degrees": [0], "c": [0, 0, 0],
        "max_error_km": 0, "max_error_arcsec": 0,
    }  # fmt: skip
    document = {"format": 1, "fetched": "x", "tolerance_arcsec": 0.1, "bodies": [raw]}
    with pytest.raises(ValueError, match="centre"):
        major_bodies.parse(document)
    assert item.covered(tdb_days(Time("2030-01-01")))[0]
