"""Saved observing sites in ``sites.json`` (versioned, atomic, never overwriting damage).

File format, version 1::

    {"version": 1, "default": "Home" | null,
     "sites": [{"name": ..., "location": {"latitude": deg, "longitude": deg east,
                "elevation_m": m}, "timezone": "Europe/London", "source": "manual",
                "elevation_source": "manual", "mount_name": "", "captured_at": ISO-8601
                with offset | null, "horizon_altitude_deg": deg, "notes": ""}]}
"""

import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

from aio_astro.domain.models import Observatory
from aio_astro.domain.sites import ObservingSite, SiteSource, is_valid_timezone
from aio_astro.services.json_store import (
    atomic_write_json,
    config_dir,
    json_number,
    json_object,
    read_versioned_json,
)

FORMAT_VERSION = 1
_SITE_FIELDS = (
    "timezone",
    "source",
    "elevation_source",
    "mount_name",
    "captured_at",
    "horizon_altitude_deg",
    "notes",
)


@dataclass(frozen=True, slots=True)
class SiteBook:
    """Saved sites keyed by name, plus the optional default site's name."""

    sites: Mapping[str, ObservingSite] = field(default_factory=dict)
    default: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "sites", MappingProxyType(dict(self.sites)))
        for name, site in self.sites.items():
            if not isinstance(site, ObservingSite) or site.name != name:
                raise ValueError(f"Saved site entry {name!r} does not match its site")
        if self.default is not None and self.default not in self.sites:
            raise ValueError(f"The default site {self.default!r} is not saved")

    @property
    def default_site(self) -> ObservingSite | None:
        return None if self.default is None else self.sites[self.default]


def default_sites_path() -> Path:
    return config_dir() / "sites.json"


def site_to_json(site: ObservingSite) -> dict[str, Any]:
    return {
        "name": site.name,
        "location": asdict(site.location),
        "timezone": site.timezone,
        "source": site.source.value,
        "elevation_source": site.elevation_source,
        "mount_name": site.mount_name,
        "captured_at": None if site.captured_at is None else site.captured_at.isoformat(),
        "horizon_altitude_deg": site.horizon_altitude_deg,
        "notes": site.notes,
    }


def site_from_json(raw: object) -> ObservingSite:
    data = json_object(raw, "A saved site", required=("name", "location"), optional=_SITE_FIELDS)
    location = json_object(
        data["location"], "A site location", required=("latitude", "longitude", "elevation_m")
    )
    captured_at = data.get("captured_at")
    if captured_at is not None:
        if not isinstance(captured_at, str):
            raise ValueError("Site capture time must be an ISO 8601 string")
        captured_at = datetime.fromisoformat(captured_at)
        if captured_at.utcoffset() is None:
            raise ValueError("Site capture time must include a UTC offset")
    for key in ("name", "timezone", "source", "elevation_source", "mount_name", "notes"):
        if key in data and not isinstance(data[key], str):
            raise ValueError(f"Site field {key} must be text")
    return ObservingSite(
        data["name"],
        Observatory(
            json_number(location["latitude"], "Latitude"),
            json_number(location["longitude"], "Longitude"),
            json_number(location["elevation_m"], "Elevation"),
        ),
        data.get("timezone", ""),
        data.get("source", SiteSource.MANUAL.value),
        data.get("elevation_source", "manual"),
        data.get("mount_name", ""),
        captured_at,
        json_number(data.get("horizon_altitude_deg", 0.0), "Horizon limit"),
        data.get("notes", ""),
    )


class SiteStore:
    """Load and edit the saved-site file; every edit re-reads it first."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_sites_path()

    def load(self) -> SiteBook:
        """Return the saved sites; a missing file is an empty book."""
        try:
            data = read_versioned_json(self.path, version=FORMAT_VERSION, collection="sites")
            if data is None:
                return SiteBook({}, None)
            json_object(data, "The site file", required=("version", "sites", "default"))
            sites: dict[str, ObservingSite] = {}
            for raw in data["sites"]:
                site = site_from_json(raw)
                if site.name in sites:
                    raise ValueError(f"Duplicate site name {site.name!r}")
                sites[site.name] = site
            default = data["default"]
            if default is not None and not isinstance(default, str):
                raise ValueError("The default site must be a name or null")
            return SiteBook(sites, default)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Unable to read saved sites at {self.path}: {exc}") from exc

    def save(self, site: ObservingSite, *, previous_name: str | None = None) -> SiteBook:
        """Add or replace ``site``; ``previous_name`` renames an entry, keeping the default."""
        if not isinstance(site, ObservingSite):
            raise ValueError("Only observing sites can be saved")
        book = self.load()  # Raises, so a damaged file is never overwritten.
        sites = dict(book.sites)
        default = book.default
        if previous_name is not None and previous_name != site.name:
            if previous_name not in sites:
                raise ValueError(f"No saved site named {previous_name!r} in {self.path}")
            if site.name in sites:
                raise ValueError(f"A site named {site.name!r} is already saved in {self.path}")
            sites = {
                (site.name if name == previous_name else name): value
                for name, value in sites.items()
            }
            if default == previous_name:
                default = site.name
        sites[site.name] = site
        return self._write(SiteBook(sites, default))

    def delete(self, name: str) -> SiteBook:
        """Remove a saved site; deleting the default clears the default."""
        book = self.load()
        if name not in book.sites:
            raise ValueError(f"No saved site named {name!r} in {self.path}")
        sites = {key: value for key, value in book.sites.items() if key != name}
        return self._write(SiteBook(sites, None if book.default == name else book.default))

    def set_default(self, name: str | None) -> SiteBook:
        """Choose the site applied at start-up, or ``None`` for no default."""
        book = self.load()
        if name is not None and name not in book.sites:
            raise ValueError(f"No saved site named {name!r} in {self.path}")
        return self._write(SiteBook(book.sites, name))

    def _write(self, book: SiteBook) -> SiteBook:
        data = {
            "version": FORMAT_VERSION,
            "default": book.default,
            "sites": [site_to_json(site) for site in book.sites.values()],
        }
        try:
            atomic_write_json(self.path, data)
        except OSError as exc:
            raise ValueError(f"Unable to save sites to {self.path}: {exc}") from exc
        return book


def local_timezone_name(localtime: Path = Path("/etc/localtime")) -> str:
    """Return the system IANA zone name without Qt, falling back to ``"UTC"``.

    A valid ``TZ`` environment value wins (it overrides the system zone for this
    process); otherwise the ``/etc/localtime`` symlink target ``…/zoneinfo/Area/City``.
    """
    tz = os.environ.get("TZ", "").removeprefix(":")
    if is_valid_timezone(tz):
        return tz
    try:
        target = os.readlink(localtime)
    except OSError:
        return "UTC"
    _, marker, name = target.replace("\\", "/").rpartition("zoneinfo/")
    if not marker:
        return "UTC"
    for prefix in ("posix/", "right/"):
        name = name.removeprefix(prefix)
    return name if is_valid_timezone(name) else "UTC"
