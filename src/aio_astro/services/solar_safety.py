"""Solar avoidance shared by every mount command path (slew, sync, centring corrections).

The Sun is refused by name, and any direction closer than ``SOLAR_AVOIDANCE_DEG`` to the
Sun's position at the actual current UTC, seen from the mount's own reported site, is
refused as well. Planning-time chart positions never relax this check.
"""

import asyncio
from collections.abc import Iterable
from datetime import datetime
from math import acos, cos, degrees, radians, sin

from aio_astro.domain.errors import DeviceError
from aio_astro.domain.models import Observatory, Target
from aio_astro.sky.ephemeris import body_target

SUN_REFUSAL = "AIO Astro never points the telescope at the Sun"
SOLAR_AVOIDANCE_DEG = 20.0
"""Minimum separation (degrees) from the current Sun for any mount command; never zero."""


def angular_separation_deg(first: Target, second: Target) -> float:
    """Great-circle separation of two ICRS directions in degrees."""
    ra1, dec1 = radians(first.ra_hours * 15.0), radians(first.dec_degrees)
    ra2, dec2 = radians(second.ra_hours * 15.0), radians(second.dec_degrees)
    cosine = sin(dec1) * sin(dec2) + cos(dec1) * cos(dec2) * cos(ra1 - ra2)
    return degrees(acos(max(-1.0, min(1.0, cosine))))


def solar_refusal(target: Target, sun: Target | None) -> str | None:
    """Why ``target`` must not be commanded given the current ``sun``; ``None`` when clear."""
    if target.name == "Sun":
        return SUN_REFUSAL
    if sun is None:
        return None
    separation = angular_separation_deg(target, sun)
    if separation < SOLAR_AVOIDANCE_DEG:
        return (
            f"{target.name} is {separation:.1f}° from the Sun at the current time; "
            f"AIO Astro never points the telescope within {SOLAR_AVOIDANCE_DEG:g}° of the Sun"
        )
    return None


def current_sun(site: Observatory, when: datetime) -> Target:
    """The Sun's topocentric ICRS-axes direction for ``site`` at ``when`` (aware UTC)."""
    return body_target("Sun", site, when)


async def require_clear_of_sun(
    targets: Iterable[Target], site: Observatory, when: datetime
) -> None:
    """Raise ``DeviceError`` when any target is the Sun or too close to its current position."""
    targets = tuple(targets)
    for target in targets:
        if target.name == "Sun":
            raise DeviceError(SUN_REFUSAL)
    sun = await asyncio.to_thread(current_sun, site, when)
    for target in targets:
        if (message := solar_refusal(target, sun)) is not None:
            raise DeviceError(message)
