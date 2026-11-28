"""Solar-System bodies and spacecraft inside a solved field (generated FITS, synthetic WCS)."""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits
from astropy.wcs import WCS

from aio_astro.domain.models import Observatory
from aio_astro.domain.solving import SolveRequest, SolveResult
from aio_astro.services.field_bodies import field_bodies, observation_site, observation_time
from aio_astro.sky.ephemeris import body_directions, body_position
from aio_astro.sky.solution import validate_wcs

SITE = Observatory(51.4769, 0.0, 46.0)
START = datetime(2026, 11, 21, 22, 0, tzinfo=UTC)
EXPOSURE_S = 60.0
WIDTH, HEIGHT = 300, 200
SCALE_ARCSEC = 2.0


def solved_image(
    tmp_path: Path, ra_deg: float, dec_deg: float, *, site: bool = True, date: bool = True
) -> SolveResult:
    """A generated (blank) FITS frame and a solve result whose WCS is centred on RA/Dec."""
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wcs.wcs.crpix = [(WIDTH + 1) / 2, (HEIGHT + 1) / 2]
    wcs.wcs.crval = [ra_deg, dec_deg]
    wcs.wcs.cdelt = [-SCALE_ARCSEC / 3600, SCALE_ARCSEC / 3600]
    header = fits.Header()
    if date:
        header["DATE-OBS"] = START.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
        header["EXPTIME"] = EXPOSURE_S
    if site:
        header["SITELAT"], header["SITELONG"] = SITE.latitude, SITE.longitude
        header["SITEELEV"] = SITE.elevation_m
    header["SIMULATE"] = (True, "Generated test frame")
    path = tmp_path / "frame.fits"
    fits.PrimaryHDU(np.zeros((HEIGHT, WIDTH), dtype=np.uint16), header).writeto(path)
    solution = validate_wcs(wcs.to_header(), WIDTH, HEIGHT)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return SolveResult(
        path, digest, 0, WIDTH, HEIGHT, solution, "test", "", "d80", "", 0, "", 0.0,
        "generated", True, (), SolveRequest(path, 1.0), "",
    )  # fmt: skip


def mid_exposure() -> datetime:
    return START + timedelta(seconds=EXPOSURE_S / 2)


def test_probe_at_the_field_centre_is_reported_inside(tmp_path):
    voyager = body_position("Voyager 1", SITE, mid_exposure())
    report = field_bodies(solved_image(tmp_path, voyager.ra_deg, voyager.dec_deg))
    found = {body.name: body for body in report.bodies}
    assert found["Voyager 1"].inside and found["Voyager 1"].margin_arcsec == 0
    assert found["Voyager 1"].x_px == pytest.approx((WIDTH - 1) / 2, abs=0.05)
    assert found["Voyager 1"].y_px == pytest.approx((HEIGHT - 1) / 2, abs=0.05)
    assert report.when == mid_exposure() and "DATE-OBS + EXPTIME/2" in report.time_source
    assert report.site == SITE and report.spacecraft_checked == 19 and report.moons_checked == 20
    text = report.text()
    assert "Voyager 1 (Spacecraft) at pixel x 150, y 100" in text
    assert "FITS SITELAT/SITELONG" in text and "fetched 2026-11-21" in text


def test_moons_beside_their_planet_are_reported(tmp_path):
    jupiter = body_position("Jupiter", SITE, mid_exposure())
    report = field_bodies(solved_image(tmp_path, jupiter.ra_deg, jupiter.dec_deg))
    found = {body.name: body for body in report.bodies if body.inside}
    assert "Jupiter" in found
    galilean = {"Io", "Europa", "Ganymede", "Callisto"}
    near, far = set(), set()
    for name in galilean:
        moon = body_position(name, SITE, mid_exposure())
        east = (moon.ra_deg - jupiter.ra_deg) * np.cos(np.radians(jupiter.dec_deg)) * 3600
        north = (moon.dec_deg - jupiter.dec_deg) * 3600
        margin = max(abs(east) - WIDTH * SCALE_ARCSEC / 2, abs(north) - HEIGHT * SCALE_ARCSEC / 2)
        if margin < -5:
            near.add(name)
        elif margin > 5:
            far.add(name)
    assert not far & set(found)
    assert near and near <= set(found)  # those within the 10′ × 6.7′ frame
    assert found[next(iter(near))].parent == "Jupiter"
    assert "(moon of Jupiter" in report.text()


def test_field_without_bodies_names_the_nearest(tmp_path):
    report = field_bodies(solved_image(tmp_path, 10.0, 41.0))  # near M31
    assert report.bodies == ()
    assert report.nearest is not None and report.nearest[1] > 0.1
    assert "None of the Sun, Moon, planets, their moons or bundled spacecraft" in report.text()


def test_geocentric_check_without_a_recorded_site(tmp_path):
    voyager = next(d for d in body_directions(None, mid_exposure()) if d.name == "Voyager 1")
    report = field_bodies(solved_image(tmp_path, voyager.ra_deg, voyager.dec_deg, site=False))
    assert report.site is None and "no observing site" in report.site_source
    assert [body.name for body in report.bodies if body.inside] == ["Voyager 1"]  # 0.05″ bound
    assert "Geocentric" in report.text()


def test_nearby_probe_is_only_possibly_in_field_when_geocentric(tmp_path):
    jwst = next(d for d in body_directions(None, mid_exposure()) if d.name == "JWST")
    assert jwst.parallax_bound_arcsec > WIDTH * SCALE_ARCSEC  # can leave a 10′ frame
    report = field_bodies(solved_image(tmp_path, jwst.ra_deg, jwst.dec_deg, site=False))
    body = next(body for body in report.bodies if body.name == "JWST")
    assert not body.inside and body.margin_arcsec == pytest.approx(jwst.parallax_bound_arcsec)
    assert "Possibly JWST" in report.text()


def test_changed_source_is_refused(tmp_path):
    result = solved_image(tmp_path, 10.0, 41.0)
    with fits.open(result.source, mode="update") as hdus:
        hdus[0].header["DATE-OBS"] = "2026-11-22T00:00:00"
    with pytest.raises(ValueError, match="changed after solving"):
        field_bodies(result)


def test_missing_time_is_refused(tmp_path):
    with pytest.raises(ValueError, match="no DATE-OBS"):
        field_bodies(solved_image(tmp_path, 10.0, 41.0, date=False))


def test_header_time_and_site_parsing():
    header = fits.Header()
    header["DATE-AVG"] = "2026-09-15T20:39:12"
    header["TIMESYS"] = "TT"
    when, source = observation_time(header)
    assert source == "FITS DATE-AVG, TT"
    assert when == datetime(2026, 9, 15, 20, 38, 2, 816000, tzinfo=UTC)  # TT − 69.184 s
    header = fits.Header()
    header["DATE-OBS"] = "2026-09-15T20:38:41.998"  # Seestar style: no TIMESYS, EXPOSURE only
    header["EXPOSURE"] = 10.0
    assert observation_time(header)[1] == "FITS DATE-OBS + EXPOSURE/2"
    header["SITELAT"], header["SITELONG"] = "+51 28 37", "359.5"
    site, source = observation_site(header)
    assert site.latitude == pytest.approx(51.4769, abs=1e-4) and site.longitude == -0.5
    assert "elevation not recorded" in source
    header["TIMESYS"] = "LOCAL"
    with pytest.raises(ValueError, match="TIMESYS"):
        observation_time(header)
