from datetime import UTC, date, datetime, timedelta
from math import acos, cos, degrees, radians, sin, tan
from time import perf_counter
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord, get_body, get_sun
from astropy.time import Time

from aio_astro.domain.models import Observatory
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.ephemeris import (
    BODY_NAMES,
    EQUATORIAL_RADIUS_KM,
    MOONRISE_ALTITUDE_DEG,
    SUNRISE_ALTITUDE_DEG,
    Darkness,
    bodies,
    body_position,
    body_target,
    moon_altitudes,
    moon_illumination,
    night_for,
    sun_altitudes,
    tonight,
    zone_offset_mismatch_hours,
)

LONDON = Observatory(latitude=51.48, longitude=0.0, elevation_m=46.0)
LONDON_TZ = ZoneInfo("Europe/London")
EVENING = datetime(2026, 11, 17, 21, 0, tzinfo=UTC)


def location(site: Observatory) -> EarthLocation:
    return EarthLocation.from_geodetic(
        site.longitude * u.deg, site.latitude * u.deg, site.elevation_m * u.m
    )


def fine_crossing(
    body: str, site: Observatory, start: datetime, end: datetime, level: float
) -> datetime:
    """Independent check: 10-second Astropy grid search for the first crossing of ``level``."""
    seconds = np.arange(start.timestamp(), end.timestamp() + 1, 10.0)
    times = Time(seconds, format="unix", scale="utc")
    frame = AltAz(obstime=times, location=location(site), pressure=0 * u.hPa)
    with offline_astrometry():
        if body == "sun":
            coords = get_sun(times)
        else:
            coords = get_body(body, times, location(site), ephemeris="builtin")
        alt = coords.transform_to(frame).alt.deg - level
    index = int(np.flatnonzero(np.sign(alt[1:]) != np.sign(alt[:-1]))[0])
    fraction = alt[index] / (alt[index] - alt[index + 1])
    return datetime.fromtimestamp(seconds[index] + 10.0 * fraction, UTC)


def noaa_sunset_utc(day: date, latitude_deg: float, sun_altitude_deg: float) -> datetime:
    """Independent analytic check (NOAA general solar position formulas, longitude 0°)."""
    gamma = 2 * np.pi / 365 * (day.timetuple().tm_yday - 1 + 4 / 24)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * cos(gamma)
        - 0.032077 * sin(gamma)
        - 0.014615 * cos(2 * gamma)
        - 0.040849 * sin(2 * gamma)
    )
    decl = (
        0.006918
        - 0.399912 * cos(gamma)
        + 0.070257 * sin(gamma)
        - 0.006758 * cos(2 * gamma)
        + 0.000907 * sin(2 * gamma)
        - 0.002697 * cos(3 * gamma)
        + 0.00148 * sin(3 * gamma)
    )
    phi = radians(latitude_deg)
    zenith = radians(90 - sun_altitude_deg)
    hour_angle = degrees(acos(cos(zenith) / (cos(phi) * cos(decl)) - tan(phi) * tan(decl)))
    minutes = 720 + 4 * hour_angle - eqtime
    return datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(minutes=minutes)


@pytest.fixture(scope="module")
def london_night():
    return night_for(LONDON, date(2026, 11, 17), LONDON_TZ)


def minutes(a: datetime, b: datetime) -> float:
    return abs((a - b).total_seconds()) / 60


def test_london_sunset_and_twilight_match_independent_calculations(london_night):
    night = london_night
    day_start = datetime(2026, 11, 17, 15, 30, tzinfo=UTC)
    day_end = datetime(2026, 11, 17, 19, 0, tzinfo=UTC)
    for event, level in (
        (night.sunset, SUNRISE_ALTITUDE_DEG),
        (night.civil_dusk, -6.0),
        (night.nautical_dusk, -12.0),
        (night.astronomical_dusk, -18.0),
    ):
        expected = fine_crossing("sun", LONDON, day_start, day_end, level)
        assert minutes(event, expected) < 0.5  # spec bound is ±3 min
    assert minutes(night.sunset, noaa_sunset_utc(date(2026, 11, 17), 51.48, -0.8333)) < 3
    assert minutes(night.astronomical_dusk, noaa_sunset_utc(date(2026, 11, 17), 51.48, -18)) < 3
    # Almanac sanity: published London values are ~16:05–16:08 sunset and ~18:00–18:06 for the
    # end of astronomical twilight (Greenwich, 17 November).
    assert datetime(2026, 11, 17, 16, 0, tzinfo=UTC) < night.sunset
    assert night.sunset < datetime(2026, 11, 17, 16, 12, tzinfo=UTC)
    assert datetime(2026, 11, 17, 17, 55, tzinfo=UTC) < night.astronomical_dusk
    assert night.astronomical_dusk < datetime(2026, 11, 17, 18, 10, tzinfo=UTC)
    morning_start = datetime(2026, 11, 18, 4, 0, tzinfo=UTC)
    morning_end = datetime(2026, 11, 18, 8, 30, tzinfo=UTC)
    dawn = fine_crossing("sun", LONDON, morning_start, morning_end, -18.0)
    sunrise = fine_crossing("sun", LONDON, morning_start, morning_end, SUNRISE_ALTITUDE_DEG)
    assert minutes(night.astronomical_dawn, dawn) < 0.5
    assert minutes(night.sunrise, sunrise) < 0.5


def test_london_night_window_ordering_and_samples(london_night):
    night = london_night
    events = [
        night.sunset,
        night.civil_dusk,
        night.nautical_dusk,
        night.astronomical_dusk,
        night.astronomical_dawn,
        night.nautical_dawn,
        night.civil_dawn,
        night.sunrise,
    ]
    assert all(event is not None and event.tzinfo is not None for event in events)
    assert events == sorted(events)
    assert night.requested is Darkness.ASTRONOMICAL
    assert night.achieved is Darkness.ASTRONOMICAL
    assert night.dark_level is Darkness.ASTRONOMICAL
    assert (night.dark_start, night.dark_end) == (night.astronomical_dusk, night.astronomical_dawn)
    assert 11.0 < night.dark_hours < 11.6
    assert night.timezone == "Europe/London"
    assert len(night.samples) == 289
    assert night.samples[0] == datetime(2026, 11, 17, 12, tzinfo=UTC)
    assert night.samples[-1] == datetime(2026, 11, 18, 12, tzinfo=UTC)
    assert {b - a for a, b in zip(night.samples, night.samples[1:], strict=False)} == {
        timedelta(minutes=5)
    }
    assert night.sun_altitude_deg.shape == night.moon_altitude_deg.shape == (289,)
    np.testing.assert_allclose(
        night.sun_altitude_deg[::48], sun_altitudes(LONDON, night.samples[::48]), atol=1e-9
    )


def test_requested_lighter_level_uses_its_own_window():
    night = night_for(LONDON, date(2026, 11, 17), LONDON_TZ, Darkness.NAUTICAL)
    assert night.achieved is Darkness.ASTRONOMICAL
    assert night.dark_level is Darkness.NAUTICAL
    assert (night.dark_start, night.dark_end) == (night.nautical_dusk, night.nautical_dawn)


def test_moon_events_and_illumination(london_night):
    night = london_night
    # First quarter evening: the Moon is up at sunset and sets before midnight.
    assert night.moonrise is None
    assert night.moonset is not None and night.sunset < night.moonset < night.sunrise
    expected = fine_crossing(
        "moon",
        LONDON,
        night.moonset - timedelta(minutes=20),
        night.moonset + timedelta(minutes=20),
        MOONRISE_ALTITUDE_DEG,
    )
    assert minutes(night.moonset, expected) < 0.5
    assert 0.45 < night.moon_illumination < 0.65
    np.testing.assert_allclose(
        night.moon_altitude_deg[::36], moon_altitudes(LONDON, night.samples[::36]), atol=1e-9
    )


@pytest.mark.parametrize(
    "evening,low,high",
    [(date(2026, 11, 24), 0.97, 1.0), (date(2026, 11, 9), 0.0, 0.03)],
)
def test_moon_illumination_near_full_and_new_moon(evening, low, high):
    assert low <= night_for(LONDON, evening, LONDON_TZ).moon_illumination <= high


def test_summer_night_at_52_north_has_no_astronomical_darkness():
    night = night_for(Observatory(52.0, -1.0, 100.0), date(2026, 6, 21), LONDON_TZ)
    assert night.achieved is Darkness.NAUTICAL
    assert night.dark_level is Darkness.NAUTICAL
    assert night.astronomical_dusk is None and night.astronomical_dawn is None
    assert night.nautical_dusk is not None and night.nautical_dawn is not None
    assert (night.dark_start, night.dark_end) == (night.nautical_dusk, night.nautical_dawn)
    assert 1.5 < night.dark_hours < 4.5
    assert night.sun_altitude_deg.min() > -18.0


def test_polar_day_and_polar_night():
    svalbard = Observatory(78.22, 15.65, 10.0)
    zone = ZoneInfo("Arctic/Longyearbyen")
    day = night_for(svalbard, date(2026, 6, 21), zone)
    assert day.achieved is None and day.dark_level is None
    assert day.sunset is None and day.sunrise is None and day.civil_dusk is None
    assert day.dark_start is None and day.dark_end is None and day.dark_hours == 0.0
    assert 0.0 <= day.moon_illumination <= 1.0
    polar = night_for(svalbard, date(2026, 12, 21), zone)
    assert polar.sunset is None and polar.sunrise is None
    assert polar.civil_dusk is None and polar.civil_dawn is None  # below −6° all day
    assert polar.achieved is Darkness.ASTRONOMICAL
    assert polar.astronomical_dusk is not None and polar.astronomical_dawn is not None
    assert polar.dark_start == polar.astronomical_dusk
    civil = night_for(svalbard, date(2026, 12, 21), zone, Darkness.CIVIL)
    assert (civil.dark_start, civil.dark_end) == (civil.samples[0], civil.samples[-1])
    assert civil.dark_hours == pytest.approx(24.0)


@pytest.mark.parametrize("evening", [date(2026, 10, 24), date(2026, 3, 28)])
def test_daylight_saving_nights_span_24_hours_from_solar_noon(evening):
    night = night_for(LONDON, evening, LONDON_TZ)
    assert len(night.samples) == 24 * 12 + 1
    assert night.samples[0] == datetime.combine(evening, datetime.min.time(), tzinfo=UTC) + (
        timedelta(hours=12)
    )
    assert night.samples[-1] - night.samples[0] == timedelta(days=1)
    assert night.sunset is not None and night.sunrise is not None


def test_night_span_follows_the_site_not_the_display_zone():
    sydney = Observatory(-33.9, 151.2, 10.0)
    evening = date(2026, 11, 18)
    home = night_for(sydney, evening, LONDON_TZ)
    local = night_for(sydney, evening, ZoneInfo("Australia/Sydney"))
    assert home.timezone == "Europe/London" and local.timezone == "Australia/Sydney"
    # The UK zone used to cut Sydney's night at London noon: no sunset and 5.1 h of dark.
    assert home.sunset is not None and home.sunrise is not None
    assert home.sunset == local.sunset and home.dark_start == local.dark_start
    assert home.dark_hours == pytest.approx(local.dark_hours) and home.dark_hours > 6.5
    assert home.sunset.astimezone(UTC).hour == 8  # About 19:40 AEDT.
    assert home.dark_start < datetime(2026, 11, 18, 12, tzinfo=UTC) < home.dark_end
    assert zone_offset_mismatch_hours(sydney, LONDON_TZ, home.samples[0]) == pytest.approx(
        -10.08, abs=0.01
    )
    assert abs(zone_offset_mismatch_hours(LONDON, LONDON_TZ, home.samples[0])) < 1e-9


def test_tonight_uses_local_noon_boundary():
    assert tonight(datetime(2026, 11, 18, 1, 0, tzinfo=UTC), LONDON_TZ) == date(2026, 11, 17)
    assert tonight(datetime(2026, 11, 17, 15, 0, tzinfo=UTC), LONDON_TZ) == date(2026, 11, 17)
    # 11:30 UTC is 12:30 BST in summer: already this evening's night.
    assert tonight(datetime(2026, 7, 1, 11, 30, tzinfo=UTC), LONDON_TZ) == date(2026, 7, 1)
    assert tonight(datetime(2026, 1, 1, 11, 30, tzinfo=UTC), LONDON_TZ) == date(2025, 12, 31)
    with pytest.raises(ValueError, match="timezone"):
        tonight(datetime(2026, 11, 17, 15, 0), LONDON_TZ)


@pytest.mark.parametrize("when", [EVENING, datetime(1995, 11, 17, 21, 0, tzinfo=UTC)])
def test_bodies_follow_astropy_where_it_is_the_source(when):
    """The Sun always, and every body outside the bundled Horizons span, use Astropy's own
    builtin ephemeris and must reproduce its topocentric Alt/Az; bundled bodies are checked
    against Horizons itself in test_major_bodies."""
    result = bodies(LONDON, when)
    assert tuple(body.name for body in result) == BODY_NAMES
    assert [body.kind for body in result[:3]] == ["Sun", "Moon", "Planet"]
    times = Time(when)
    frame = AltAz(obstime=times, location=location(LONDON), pressure=0 * u.hPa)
    for body in result:
        with offline_astrometry():
            star_like = SkyCoord(ra=body.ra_deg * u.deg, dec=body.dec_deg * u.deg).transform_to(
                frame
            )
        # The ICRS-axes direction behaves like a star: it maps back to the same Alt/Az.
        assert star_like.alt.deg == pytest.approx(body.altitude_deg, abs=0.05 / 3600)
        assert star_like.az.deg == pytest.approx(body.azimuth_deg, abs=0.05 / 3600)
        radius = EQUATORIAL_RADIUS_KM[body.name]
        diameter = 2 * np.degrees(np.arcsin(radius / body.distance_km)) * 3600
        assert body.angular_diameter_arcsec == pytest.approx(diameter)
        if body.name != "Sun" and "Astropy" not in body.source:
            assert "JPL Horizons" in body.source
            continue
        assert "Astropy" in body.source
        with offline_astrometry():
            coords = get_body(body.name.lower(), times, location(LONDON), ephemeris="builtin")
            expected = coords.transform_to(frame)
        assert body.altitude_deg == pytest.approx(expected.alt.deg, abs=0.05 / 3600)
        assert body.azimuth_deg == pytest.approx(expected.az.deg, abs=0.05 / 3600)
        assert body.distance_km == pytest.approx(expected.distance.to_value(u.km), rel=1e-7)
    if when.year == 1995:
        assert all("outside the bundled" in b.source for b in result if b.name != "Sun")


def test_body_phase_geometry():
    by_name = {body.name: body for body in bodies(LONDON, EVENING)}
    sun = by_name["Sun"]
    assert sun.illuminated_fraction is None and sun.phase_angle_deg is None
    assert sun.elongation_deg is None and sun.bright_limb_angle_deg is None
    assert 1900 < sun.angular_diameter_arcsec < 1980
    moon = by_name["Moon"]
    assert 29 * 60 < moon.angular_diameter_arcsec < 34 * 60
    assert moon.phase_angle_deg == pytest.approx(180 - moon.elongation_deg, abs=0.2)
    assert moon.illuminated_fraction == pytest.approx(
        (1 + np.cos(np.radians(moon.phase_angle_deg))) / 2
    )
    sun_coord = SkyCoord(ra=sun.ra_deg * u.deg, dec=sun.dec_deg * u.deg)
    for name in BODY_NAMES[1:]:
        body = by_name[name]
        assert 0.0 <= body.illuminated_fraction <= 1.0
        towards_sun = SkyCoord(ra=body.ra_deg * u.deg, dec=body.dec_deg * u.deg).position_angle(
            sun_coord
        )
        assert body.bright_limb_angle_deg == pytest.approx(towards_sun.deg % 360, abs=1e-6)
    assert by_name["Saturn"].illuminated_fraction > 0.99
    assert 30 < by_name["Jupiter"].angular_diameter_arcsec < 50
    assert body_position("jupiter", LONDON, EVENING) == by_name["Jupiter"]


def test_body_target_tracks_the_requested_instant():
    planning = body_target("Jupiter", LONDON, EVENING)
    actual = body_target("Jupiter", LONDON, EVENING + timedelta(days=30))
    assert planning.name == actual.name == "Jupiter"
    first = SkyCoord(ra=planning.ra_hours * u.hourangle, dec=planning.dec_degrees * u.deg)
    later = SkyCoord(ra=actual.ra_hours * u.hourangle, dec=actual.dec_degrees * u.deg)
    assert first.separation(later).deg > 0.5
    jupiter = body_position("Jupiter", LONDON, EVENING)
    assert planning.ra_hours == pytest.approx(jupiter.ra_deg / 15)
    assert planning.dec_degrees == pytest.approx(jupiter.dec_deg)
    assert jupiter.target() == planning


def test_moon_target_is_topocentric():
    topocentric = body_target("Moon", LONDON, EVENING)
    with offline_astrometry():
        geocentric = get_body("moon", Time(EVENING), ephemeris="builtin")  # GCRS, ICRS axes
    separation = SkyCoord(
        ra=topocentric.ra_hours * u.hourangle, dec=topocentric.dec_degrees * u.deg
    ).separation(SkyCoord(ra=geocentric.ra, dec=geocentric.dec))
    assert 0.3 < separation.deg < 1.1  # lunar parallax at 17° altitude


def test_ephemeris_input_validation():
    with pytest.raises(ValueError, match="timezone"):
        bodies(LONDON, datetime(2026, 11, 17, 21))
    with pytest.raises(ValueError, match="timezone"):
        sun_altitudes(LONDON, [datetime(2026, 11, 17, 21)])
    with pytest.raises(ValueError, match="Pluto"):
        body_target("Pluto", LONDON, EVENING)
    assert sun_altitudes(LONDON, []).shape == (0,)
    assert 0.45 < moon_illumination(LONDON, EVENING) < 0.6


def test_ephemeris_performance():
    bodies(LONDON, EVENING)  # warm up IERS tables and ERFA caches
    started = perf_counter()
    bodies(LONDON, EVENING + timedelta(minutes=1))
    bodies_s = perf_counter() - started
    started = perf_counter()
    night_for(LONDON, date(2026, 11, 20), LONDON_TZ)
    night_s = perf_counter() - started
    assert bodies_s < 0.5
    assert night_s < 3.0
