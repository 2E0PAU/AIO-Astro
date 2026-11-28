"""Observing notes for the details card: disc orientation, rings, GRS, Mars season, the Moon.

Pure text from :class:`~aio_astro.sky.ephemeris.BodyPosition` values (no Qt). Everything is for
the chart instant; transits of the Great Red Spot are predicted for the following 24 hours.
"""

from collections.abc import Callable, Sequence
from datetime import datetime
from math import atan2, degrees

from aio_astro.domain.models import Observatory
from aio_astro.sky import features, satellites
from aio_astro.sky.disc import DiscGeometry
from aio_astro.sky.ephemeris import BodyPosition, body_position

_DIRECTIONS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def _offset_text(east: float, north: float) -> str:
    distance = (east * east + north * north) ** 0.5
    if distance < 0.05:
        return "at the centre"
    angle = degrees(atan2(east, north)) % 360.0
    unit = f"{distance / 60:.1f}′" if distance >= 60 else f"{distance:.1f}″"
    return f"{unit} {_DIRECTIONS[int((angle + 22.5) // 45) % 8]}"


def _central_meridian(g: DiscGeometry) -> str:
    convention = "W" if g.west_longitudes else "E"
    if g.name == "Jupiter":
        return (
            f"Central meridian: System I {g.jupiter_system(1):.1f}°, System II "
            f"{g.jupiter_system(2):.1f}°, System III {g.jupiter_system(3):.1f}°"
        )
    if g.name == "Moon":
        lon = (g.central_meridian_deg + 180.0) % 360.0 - 180.0
        return (
            f"Libration: longitude {lon:+.1f}°, latitude {g.sub_observer_latitude_deg:+.1f}°; "
            f"Sun's colongitude {g.colongitude_deg():.1f}°"
        )
    return f"Central meridian {g.central_meridian_deg:.1f}° {convention}"


def _visibility(site: Observatory, when: datetime) -> str:
    jupiter = body_position("Jupiter", site, when)
    sun = body_position("Sun", site, when)
    if jupiter.altitude_deg < 0:
        return "below the horizon"
    note = f"Jupiter at {jupiter.altitude_deg:.0f}°"
    if sun.altitude_deg > -6:
        note += ", daylight"
    return note


def body_notes(
    body: BodyPosition,
    when: datetime,
    site: Observatory,
    *,
    grs: features.GreatRedSpot = features.DEFAULT_GRS,
    moons: Sequence[BodyPosition] = (),
    local: Callable[[datetime], str] | None = None,
) -> list[str]:
    """Extra details-card lines for the Moon, a planet or a planetary moon."""
    if body.view is not None:
        return _satellite_notes(body)
    g = body.disc
    if g is None:
        return []
    clock = local or (lambda moment: f"{moment:%H:%M} UTC")
    major, minor = g.apparent_radii_arcsec
    lines = []
    if abs(major - minor) > 0.05 * major and g.name != "Moon":
        lines.append(f"Disc {2 * major:.1f}″ × {2 * minor:.1f}″")
    lines.append(f"North pole at position angle {g.pole_position_angle_deg:.1f}°")
    lines.append(_central_meridian(g))
    if g.name not in ("Moon", "Venus", "Mercury"):
        tilt = g.sub_observer_latitude_deg
        pole = "north" if tilt >= 0 else "south"
        lines.append(f"Sub-Earth latitude {tilt:+.1f}° ({pole} pole tipped towards Earth)")
    if g.name == "Saturn":
        lines.append(features.ring_tilt(g).text())
    elif g.name in features.RINGS:
        ring = features.RINGS[g.name][0]
        lines.append(
            f"{ring.name} tilt {features.ring_tilt(g).earth_deg:+.1f}° "
            "(too faint for amateur telescopes)"
        )
    if g.name == "Jupiter":
        state = features.grs_state(g, grs, when)
        lines.append(f"{state.text()} (System II {state.longitude_ii_deg:.0f}°)")
        transits = features.grs_transits(
            lambda moment: g.rotated((moment - when).total_seconds()), grs, when, 24.0
        )
        if transits:
            times = ", ".join(f"{clock(t)} ({_visibility(site, t)})" for t in transits)
            lines.append(f"GRS transits: {times}")
        lines.append(f"GRS position: {grs.provenance(when)}")
        lines.append("Belts are drawn schematically at typical latitudes")
    if g.name == "Mars":
        lines.extend(features.mars_season(g).text())
        lines.append("Only the perennial caps are drawn; seasonal cap size is not modelled")
    if g.name == "Moon":
        views = features.lunar_views(g, minimum_km=30.0)
        best = features.near_terminator(views)
        if best:
            lines.append("Near the terminator: " + ", ".join(v.feature.name for v in best))
    own = [m for m in moons if m.parent == body.name]
    if own:
        parts = []
        for moon in own:
            assert moon.view is not None
            status = {"transit": "in transit", "occulted": "hidden", "eclipsed": "eclipsed"}
            tag = status.get(moon.view.status or "", "")
            if moon.view.shadow_east_arcsec is not None:
                tag = f"{tag}, shadow on disc" if tag else "shadow on disc"
            parts.append(f"{moon.name} ({tag})" if tag else moon.name)
        lines.append("Moons: " + ", ".join(parts))
    return lines


def _satellite_notes(body: BodyPosition) -> list[str]:
    view = body.view
    assert view is not None and body.parent is not None
    item = satellites.find(body.name)
    lines = []
    head = [item.designation if item else body.parent]
    if body.magnitude is not None:
        head.append(f"about mag {body.magnitude:.1f}")
    head.append(f"{_offset_text(view.east_arcsec, view.north_arcsec)} of {body.parent}")
    lines.append(" · ".join(head))
    if view.status == "transit":
        lines.append(f"In transit across {body.parent}'s disc")
    elif view.status == "occulted":
        lines.append(f"Hidden behind {body.parent}")
    elif view.status == "eclipsed":
        lines.append(f"In {body.parent}'s shadow (eclipsed)")
    if view.shadow_east_arcsec is not None:
        assert view.shadow_north_arcsec is not None
        where = _offset_text(view.shadow_east_arcsec, view.shadow_north_arcsec)
        lines.append(f"Its shadow is on {body.parent}'s disc, {where} of centre")
    if item is not None:
        lines.append(item.description)
        lines.append(
            f"JPL Horizons {item.horizons_name} ({item.source}), fetched "
            f"{satellites.satellite_data().fetched}; fit within {item.max_error_arcsec:.2f}″; "
            f"data {item.coverage_text()}"
        )
    return lines
