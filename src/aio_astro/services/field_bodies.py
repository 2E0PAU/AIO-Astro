"""Which Solar-System bodies and bundled spacecraft fall inside a plate-solved image.

This is image measurement plus ephemeris, never mount motion. The observation instant comes
from the source FITS (``DATE-AVG``, else ``DATE-OBS`` plus half of ``EXPTIME``/``EXPOSURE``);
the site from ``SITELAT``/``SITELONG`` (or ``OBSGEO-B``/``OBSGEO-L``, ``LAT-OBS``/``LONG-OBS``)
when the file records one. Without a site the check is geocentric, and each body near the
field edge is reported as "possibly in field" when its omitted topocentric parallax could
move it across the edge. Nothing about the source file is changed; it must still match the
SHA-256 recorded by the solve.
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.coordinates import Angle, SkyCoord
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS

from aio_astro.domain.models import Observatory
from aio_astro.domain.solving import SolveResult
from aio_astro.sky import satellites, spacecraft
from aio_astro.sky.ephemeris import available_satellites, available_spacecraft, body_directions

_LATITUDE_KEYS = ("SITELAT", "OBSGEO-B", "LAT-OBS")
_LONGITUDE_KEYS = ("SITELONG", "OBSGEO-L", "LONG-OBS")
_ELEVATION_KEYS = ("SITEELEV", "OBSGEO-H", "ALT-OBS")
_TIME_SCALES = {"UTC": "utc", "TT": "tt", "TAI": "tai", "TDB": "tdb"}


@dataclass(frozen=True, slots=True)
class FieldBody:
    name: str
    kind: str
    ra_deg: float
    dec_deg: float
    x_px: float  # 0-based source pixel coordinates (FITS pixel = value + 1)
    y_px: float
    distance_km: float
    inside: bool  # True: in the image; False: only possibly (geocentric margin)
    margin_arcsec: float  # topocentric parallax not applied (0 with a recorded site)
    parent: str | None = None  # planetary moons
    status: str | None = None  # planetary moons: "transit", "occulted" or "eclipsed"

    def label(self) -> str:
        if self.parent is None:
            return f"{self.name} ({self.kind})"
        note = {"transit": ", in front of the disc", "occulted": ", hidden behind it",
                "eclipsed": ", in its shadow"}.get(self.status or "", "")  # fmt: skip
        return f"{self.name} (moon of {self.parent}{note})"


@dataclass(frozen=True, slots=True)
class FieldReport:
    when: datetime  # UTC instant checked
    time_source: str
    site: Observatory | None
    site_source: str
    bodies: tuple[FieldBody, ...]  # in-field first, then possibly in field
    nearest: tuple[str, float] | None  # (name, degrees from field centre) when none inside
    spacecraft_checked: int
    spacecraft_unavailable: tuple[str, ...]  # bundled probes without data for this instant
    moons_checked: int = 0

    def text(self) -> str:
        lines = ["SOLAR-SYSTEM BODIES IN THIS FIELD"]
        inside = [body for body in self.bodies if body.inside]
        maybe = [body for body in self.bodies if not body.inside]
        for body in inside:
            lines.append(f"  {body.label()} at pixel {_pixel(body)}")
        for body in maybe:
            lines.append(
                f"  Possibly {body.label()} near pixel {_pixel(body)}: "
                f"geocentric, parallax up to {body.margin_arcsec:,.0f}″ not applied"
            )
        if not self.bodies:
            lines.append("  None of the Sun, Moon, planets, their moons or bundled spacecraft")
            if self.nearest is not None:
                lines.append(f"  Nearest: {self.nearest[0]}, {self.nearest[1]:.1f}° from centre")
        lines.append(f"Checked at {self.when:%Y-%m-%d %H:%M:%S} UTC ({self.time_source})")
        if self.site is None:
            lines.append(f"Geocentric: {self.site_source}")
        else:
            lines.append(
                f"From {self.site.latitude:+.4f}°, {self.site.longitude:+.4f}° ({self.site_source})"
            )
        lines.append(
            f"{self.moons_checked} planetary moons and {self.spacecraft_checked} spacecraft "
            "checked against bundled JPL Horizons data (fetched "
            f"{satellites.satellite_data().fetched} and {spacecraft.spacecraft_data().fetched})"
        )
        if self.spacecraft_unavailable:
            lines.append(
                "No trajectory data for this date: " + ", ".join(self.spacecraft_unavailable)
            )
        return "\n".join(lines)


def _pixel(body: FieldBody) -> str:
    return f"x {body.x_px + 1:,.0f}, y {body.y_px + 1:,.0f}"


def _number(header: fits.Header, keys: tuple[str, ...], unit) -> tuple[float, str] | None:
    for key in keys:
        if key not in header:
            continue
        value = header[key]
        if isinstance(value, str):
            value = Angle(value, unit=unit).deg if unit is not None else float(value)
        value = float(value)
        if not isfinite(value):
            raise ValueError(f"FITS {key} is not a finite number")
        return value, key
    return None


def observation_site(header: fits.Header) -> tuple[Observatory | None, str]:
    """Recorded observing site and where it came from, or ``(None, reason)``."""
    latitude = _number(header, _LATITUDE_KEYS, u.deg)
    longitude = _number(header, _LONGITUDE_KEYS, u.deg)
    if latitude is None or longitude is None:
        return None, "the FITS header records no observing site (SITELAT/SITELONG)"
    elevation = _number(header, _ELEVATION_KEYS, None)
    east = (longitude[0] + 180.0) % 360.0 - 180.0
    site = Observatory(latitude[0], east, 0.0 if elevation is None else elevation[0])
    source = f"FITS {latitude[1]}/{longitude[1]}"
    if elevation is None:
        source += "; elevation not recorded, 0 m used"
    return site, source


def observation_time(header: fits.Header) -> tuple[datetime, str]:
    """Mid-exposure UTC instant and its provenance; raises when the header has no time."""
    scale_name = str(header.get("TIMESYS", "UTC")).strip().upper()
    scale = _TIME_SCALES.get(scale_name)
    if scale is None:
        raise ValueError(f"FITS TIMESYS {scale_name!r} is not supported for this check")
    if "DATE-AVG" in header:
        when, source = Time(header["DATE-AVG"], scale=scale), "FITS DATE-AVG"
    elif "DATE-OBS" in header:
        when, source = Time(header["DATE-OBS"], scale=scale), "FITS DATE-OBS"
        exposure = _number(header, ("EXPTIME", "EXPOSURE"), None)
        if exposure is not None and exposure[0] > 0:
            when = when + exposure[0] / 2 * u.s
            source += f" + {exposure[1]}/2"
        else:
            source += " (exposure length not recorded)"
    else:
        raise ValueError("The FITS header has no DATE-OBS, so the image time is unknown")
    if scale_name != "UTC":
        source += f", {scale_name}"
    moment = when.utc.to_datetime(timezone=UTC)
    return moment, source


def _wcs(result: SolveResult) -> WCS:
    header = fits.Header.fromstring(result.solution.wcs_header)
    header["NAXIS"] = 2
    header["NAXIS1"], header["NAXIS2"] = result.width, result.height
    return WCS(header, relax=True, fix=False)


def _unchanged(result: SolveResult) -> None:
    with Path(result.source).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != result.source_sha256:
        raise ValueError("The source FITS changed after solving; solve it again")


def field_bodies(result: SolveResult) -> FieldReport:
    """Bodies whose position at the image's mid-exposure falls inside the solved field."""
    _unchanged(result)
    header = fits.getheader(result.source, result.hdu)
    when, time_source = observation_time(header)
    site, site_source = observation_site(header)
    if site is None:
        site_source = f"{site_source}; positions are as seen from Earth's centre"
    directions = body_directions(site, when)
    covered = {item.name for item in available_spacecraft(when)}
    unavailable = tuple(
        item.name for item in spacecraft.spacecraft_data().trajectories if item.name not in covered
    )
    solution = result.solution
    wcs = _wcs(result)
    centre = SkyCoord(solution.ra_deg * u.deg, solution.dec_deg * u.deg, frame="icrs")
    coords = SkyCoord(
        [d.ra_deg for d in directions] * u.deg, [d.dec_deg for d in directions] * u.deg
    )
    separation = centre.separation(coords).deg
    half_diagonal = float(np.hypot(solution.width_deg, solution.height_deg)) / 2
    scale_arcsec = min(solution.scale_x_arcsec, solution.scale_y_arcsec)
    found: list[FieldBody] = []
    for row, direction in enumerate(directions):
        margin = direction.parallax_bound_arcsec
        if separation[row] > half_diagonal + margin / 3600 + 1.0:
            continue  # far outside: never project through the WCS
        x, y = (float(value) for value in wcs.world_to_pixel(coords[row]))
        if not (isfinite(x) and isfinite(y)):
            continue
        pad = margin / scale_arcsec
        inside = -0.5 <= x <= result.width - 0.5 and -0.5 <= y <= result.height - 0.5
        near = -0.5 - pad <= x <= result.width - 0.5 + pad and (
            -0.5 - pad <= y <= result.height - 0.5 + pad
        )
        # Geocentric: certain only when the parallax margin cannot carry it out of the frame.
        certain = inside and (
            margin == 0
            or (pad <= x + 0.5 <= result.width - pad and pad <= y + 0.5 <= result.height - pad)
        )
        if certain or near:
            found.append(
                FieldBody(
                    direction.name,
                    direction.kind,
                    direction.ra_deg,
                    direction.dec_deg,
                    x,
                    y,
                    direction.distance_km,
                    certain,
                    margin,
                    direction.parent,
                    direction.status,
                )
            )
    found.sort(key=lambda body: (not body.inside, body.name))
    nearest = None
    if not found and directions:
        row = int(np.argmin(separation))
        nearest = (directions[row].name, float(separation[row]))
    return FieldReport(
        when=when,
        time_source=time_source,
        site=site,
        site_source=site_source,
        bodies=tuple(found),
        nearest=nearest,
        spacecraft_checked=len(covered),
        spacecraft_unavailable=unavailable,
        moons_checked=len(available_satellites(when)),
    )
