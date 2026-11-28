"""Alt-az field rotation against an independent astropy parallactic-angle derivative."""

from datetime import UTC, datetime, timedelta
from math import radians

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import TETE, AltAz, EarthLocation, SkyCoord
from astropy.time import Time

from aio_astro.domain.models import Observatory, Target
from aio_astro.domain.optics import DEFAULT_TRAINS, Mounting
from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.field_rotation import (
    NEAR_ZENITH_DEG,
    SIDEREAL_RATE_RAD_PER_S,
    corner_radius_arcsec,
    field_rotation_limit,
    field_rotation_rate_rad_per_s,
    limit_from_horizontal,
    max_altaz_exposure_s,
)

SEESTAR = next(t for t in DEFAULT_TRAINS if t.mounting == Mounting.ALT_AZ)
SITE = Observatory(51.5, -1.0, 50)
M31 = Target("M31", 0.7123, 41.2692)
M42 = Target("M42", 5.5881, -5.3911)


def astropy_parallactic_rate(site, target, when, step_s=20.0):
    """dq/dt by central difference of q = atan2(sin H, tan φ cos δ − sin δ cos H)."""
    location = EarthLocation.from_geodetic(
        site.longitude * u.deg, site.latitude * u.deg, site.elevation_m * u.m
    )
    coord = SkyCoord(ra=target.ra_hours * 15 * u.deg, dec=target.dec_degrees * u.deg)

    def q(moment):
        t = Time(moment)
        apparent = coord.transform_to(TETE(obstime=t, location=location))
        lst = t.sidereal_time("apparent", longitude=site.longitude * u.deg).rad
        h, d, p = lst - apparent.ra.rad, apparent.dec.rad, np.radians(site.latitude)
        return np.arctan2(np.sin(h), np.tan(p) * np.cos(d) - np.sin(d) * np.cos(h))

    with offline_astrometry():
        before, after = q(when - timedelta(seconds=step_s)), q(when + timedelta(seconds=step_s))
        horizontal = coord.transform_to(
            AltAz(obstime=Time(when), location=location, pressure=0 * u.hPa)
        )
    difference = (after - before + np.pi) % (2 * np.pi) - np.pi
    return difference / (2 * step_s), float(horizontal.alt.deg), float(horizontal.az.deg)


@pytest.mark.parametrize(
    "target,hour",
    [(M31, 18), (M31, 21), (M31, 3), (M42, 23), (M42, 2), (M42, 5)],
)
def test_rate_matches_minus_parallactic_angle_derivative(target, hour):
    when = datetime(2026, 11, 18, hour, tzinfo=UTC) + (
        timedelta(days=1) if hour < 12 else timedelta()
    )
    expected, altitude, azimuth = astropy_parallactic_rate(SITE, target, when)
    limit = field_rotation_limit(SITE, target, when, SEESTAR)
    assert limit.altitude_deg == pytest.approx(altitude, abs=0.01)
    assert limit.azimuth_deg == pytest.approx(azimuth, abs=0.05)
    assert altitude > 0
    # Documented convention: ω⊕ cos φ cos A / cos h equals −dq/dt.
    assert limit.rate_rad_per_s == pytest.approx(-expected, rel=0.005, abs=2e-9)


def test_exposure_limit_keeps_corner_smear_at_the_allowed_pixels():
    when = datetime(2026, 11, 18, 21, tzinfo=UTC)
    limit = field_rotation_limit(SITE, M42, when, SEESTAR, smear_px=1.0)
    # Independent arithmetic: half-diagonal arcsec, pixel scale and |rate|.
    diagonal = SEESTAR.fov_diagonal_deg * 3600 / 2
    rate = abs(
        SIDEREAL_RATE_RAD_PER_S
        * np.cos(radians(SITE.latitude))
        * np.cos(radians(limit.azimuth_deg))
        / np.cos(radians(limit.altitude_deg))
    )
    assert limit.corner_radius_arcsec == pytest.approx(diagonal)
    assert limit.max_exposure_s == pytest.approx(SEESTAR.pixel_scale_arcsec / (rate * diagonal))
    assert limit.corner_smear_px(limit.max_exposure_s) == pytest.approx(1.0)
    assert limit.corner_smear_px(2 * limit.max_exposure_s) == pytest.approx(2.0)
    twice = field_rotation_limit(SITE, M42, when, SEESTAR, smear_px=2.0)
    assert twice.max_exposure_s == pytest.approx(2 * limit.max_exposure_s)
    assert max_altaz_exposure_s(SITE, M42, when, SEESTAR) == pytest.approx(limit.max_exposure_s)
    # Seestar alt-az subs: tens of seconds, the order the Seestar app uses.
    assert 5 < limit.max_exposure_s < 200


def test_due_east_or_west_has_no_rotation_limit():
    east = limit_from_horizontal(SITE.latitude, 40.0, 90.0, SEESTAR)
    assert east.max_exposure_s is None
    assert abs(east.rate_rad_per_s) < 1e-12
    assert east.corner_smear_px(1e6) == pytest.approx(0, abs=1e-3)


def test_zenith_and_horizon_are_flagged_and_safe():
    zenith = limit_from_horizontal(SITE.latitude, 90.0, 180.0, SEESTAR)
    assert zenith.near_zenith and zenith.max_exposure_s is not None
    assert 0 <= zenith.max_exposure_s < 1e-3
    high = limit_from_horizontal(SITE.latitude, NEAR_ZENITH_DEG + 1, 0.0, SEESTAR)
    low = limit_from_horizontal(SITE.latitude, NEAR_ZENITH_DEG - 30, 0.0, SEESTAR)
    assert high.near_zenith and not low.near_zenith
    assert high.max_exposure_s < low.max_exposure_s
    below = limit_from_horizontal(SITE.latitude, -5.0, 180.0, SEESTAR)
    assert below.below_horizon and not low.below_horizon
    # The rate formula is symmetric: north and south of the zenith differ only in sign.
    north = field_rotation_rate_rad_per_s(SITE.latitude, 0.0, 40.0)
    south = field_rotation_rate_rad_per_s(SITE.latitude, 180.0, 40.0)
    assert north == pytest.approx(-south)


def test_corner_radius_is_half_the_frame_diagonal():
    assert corner_radius_arcsec(SEESTAR) == pytest.approx(SEESTAR.fov_diagonal_deg * 1800)
    with pytest.raises(ValueError):
        limit_from_horizontal(SITE.latitude, 40.0, 0.0, SEESTAR, smear_px=0)


def test_advisory_text_states_the_limit_conservatively():
    from aio_astro.gui.rotation_advisory import limit_text, seconds_text

    assert seconds_text(41.97) == "41 s" and seconds_text(6.38) == "6.3 s"
    normal = limit_from_horizontal(SITE.latitude, 40.0, 30.0, SEESTAR)
    text = limit_text("M31", normal, SEESTAR)
    assert text.startswith(
        f"Alt-az field rotation at M31 now: ≤ {seconds_text(normal.max_exposure_s)}"
    )
    assert "corner smear ≤ 1 px" in text and text.endswith("Advisory only.")
    zenith = limit_text("M31", limit_from_horizontal(SITE.latitude, 89.99, 0.0, SEESTAR), SEESTAR)
    assert "extreme" in zenith and "Above 70°" in zenith and "≤ 0 s" not in zenith
    east = limit_text("M31", limit_from_horizontal(SITE.latitude, 40.0, 90.0, SEESTAR), SEESTAR)
    assert "negligible" in east
    below = limit_text("M31", limit_from_horizontal(SITE.latitude, -3.0, 0.0, SEESTAR), SEESTAR)
    assert "below the horizon" in below
