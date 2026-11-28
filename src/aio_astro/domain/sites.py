"""Saved observing sites for planning and the chart, with explicit provenance.

A saved site never drives hardware: slews, syncs and centring always use the mount's
own reported site and the actual current UTC.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from math import isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aio_astro.domain.models import Observatory
from aio_astro.domain.mount import MountStatus

MAX_SITE_NAME_LENGTH = 80
MAX_SITE_NOTES_LENGTH = 2000
MAX_HORIZON_ALTITUDE_DEG = 60.0


class SiteSource(StrEnum):
    MANUAL = "manual"
    MOUNT = "mount"


class ElevationSource(StrEnum):
    """Where the elevation came from; CONFIGURED is the Seestar Alpaca-1024 fallback."""

    MANUAL = "manual"
    MOUNT = "mount"
    CONFIGURED = "configured"


ELEVATION_SOURCES = tuple(item.value for item in ElevationSource)


def is_valid_timezone(name: str) -> bool:
    """True for an IANA zone name known to this system's time-zone database."""
    if not isinstance(name, str) or not name or name != name.strip():
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


@dataclass(frozen=True, slots=True)
class ObservingSite:
    """A named location; ``timezone`` is an IANA name, empty meaning the system zone.

    MANUAL sites have a manually entered elevation. MOUNT sites record which mount
    reported the latitude/longitude and when (UTC); their elevation may be from the
    mount, the configured Seestar fallback, or later entered manually.
    ``horizon_altitude_deg`` is a simple obstruction limit used by planning.
    """

    name: str
    location: Observatory
    timezone: str = ""
    source: SiteSource = SiteSource.MANUAL
    elevation_source: str = ElevationSource.MANUAL.value
    mount_name: str = ""
    captured_at: datetime | None = None
    horizon_altitude_deg: float = 0.0
    notes: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Give the observing site a name")
        name = self.name.strip()
        if len(name) > MAX_SITE_NAME_LENGTH:
            raise ValueError(f"Site names must be at most {MAX_SITE_NAME_LENGTH} characters")
        object.__setattr__(self, "name", name)
        if not isinstance(self.location, Observatory):
            raise ValueError("An observing site needs a latitude, longitude and elevation")
        if not isinstance(self.timezone, str):
            raise ValueError("Time zone must be an IANA name such as Europe/London")
        timezone = self.timezone.strip()
        if timezone and not is_valid_timezone(timezone):
            raise ValueError(f"Unknown time zone {timezone!r}; use an IANA name like Europe/London")
        object.__setattr__(self, "timezone", timezone)
        try:
            source = SiteSource(self.source)
            elevation_source = ElevationSource(self.elevation_source)
        except ValueError as exc:
            raise ValueError(f"Unsupported site provenance: {exc}") from exc
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "elevation_source", elevation_source.value)
        if not isinstance(self.mount_name, str):
            raise ValueError("Mount name must be text")
        object.__setattr__(self, "mount_name", self.mount_name.strip())
        if self.captured_at is not None:
            if not isinstance(self.captured_at, datetime) or self.captured_at.utcoffset() is None:
                raise ValueError("The site capture time must be a timezone-aware datetime")
            object.__setattr__(self, "captured_at", self.captured_at.astimezone(UTC))
        if source is SiteSource.MOUNT:
            if not self.mount_name:
                raise ValueError("A site read from a mount must name the mount")
            if self.captured_at is None:
                raise ValueError("A site read from a mount must record when it was read")
        elif elevation_source is not ElevationSource.MANUAL:
            raise ValueError("A manually entered site must have a manually entered elevation")
        horizon = self.horizon_altitude_deg
        if (
            isinstance(horizon, bool)
            or not isinstance(horizon, int | float)
            or not isfinite(horizon)
            or not 0 <= horizon <= MAX_HORIZON_ALTITUDE_DEG
        ):
            raise ValueError(
                f"Horizon limit must be between 0 and {MAX_HORIZON_ALTITUDE_DEG:g} degrees"
            )
        object.__setattr__(self, "horizon_altitude_deg", float(horizon))
        if not isinstance(self.notes, str) or len(self.notes) > MAX_SITE_NOTES_LENGTH:
            raise ValueError(
                f"Site notes must be text of at most {MAX_SITE_NOTES_LENGTH} characters"
            )


def site_from_mount(
    name: str, status: MountStatus, mount_name: str, *, timezone: str = ""
) -> ObservingSite:
    """Capture the mount's reported site as an unsaved MOUNT-provenance site.

    Latitude and longitude are the driver's values. When the driver could not report
    elevation (Seestar Alpaca 1024) the configured fallback elevation is kept and
    labelled "configured". ``captured_at`` is the status observation time.
    """
    site = status.site
    return ObservingSite(
        name,
        Observatory(site.latitude, site.longitude, site.elevation_m),
        timezone,
        SiteSource.MOUNT,
        (
            ElevationSource.CONFIGURED if status.elevation_is_configured else ElevationSource.MOUNT
        ).value,
        mount_name,
        status.observed_at,
    )
