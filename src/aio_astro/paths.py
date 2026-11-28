"""Locate prepared third-party runtime assets without assuming a source checkout.

Prepared native SDKs and the ASTAP solver are never fetched by the application. They
are looked up, in priority order, in:

1. ``$AIO_ASTRO_VENDOR_DIR/<component>/runtime`` — explicit override;
2. ``<bundle>/vendor/<component>/runtime`` — a frozen (packaged) application;
3. ``<checkout>/vendor/<component>/downloads/runtime`` — where the ``scripts/prepare_*``
   tools write in a source checkout;
4. ``<config dir>/vendor/<component>/runtime`` — user-supplied copies for installed builds
   (``~/Library/Application Support/AIO Astro/vendor`` on macOS).

Only existing paths are returned; callers fall back to asking the user to select one.
"""

import os
import sys
from pathlib import Path

from aio_astro.services.json_store import config_dir

VENDOR_ENV = "AIO_ASTRO_VENDOR_DIR"
COMPONENTS = ("astap", "eaf", "zwo")


def source_checkout() -> Path | None:
    """Return the repository root when running from a source tree, else None."""
    root = Path(__file__).resolve().parents[2]
    if (root / "pyproject.toml").is_file() and (root / "vendor").is_dir():
        return root
    return None


def bundle_root() -> Path | None:
    """Return the packaged application's resource root when frozen, else None."""
    if not getattr(sys, "frozen", False):
        return None
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else Path(sys.executable).resolve().parent


def runtime_roots(component: str) -> tuple[Path, ...]:
    """Candidate runtime directories for one vendor component, highest priority first."""
    if component not in COMPONENTS:
        raise ValueError(f"Unknown vendor component {component!r}")
    roots = []
    if override := os.environ.get(VENDOR_ENV, "").strip():
        roots.append(Path(override).expanduser() / component / "runtime")
    if bundle := bundle_root():
        roots.append(bundle / "vendor" / component / "runtime")
    if checkout := source_checkout():
        roots.append(checkout / "vendor" / component / "downloads" / "runtime")
    roots.append(config_dir() / "vendor" / component / "runtime")
    return tuple(roots)


def find_runtime_file(component: str, *relative: str) -> Path | None:
    """First existing file at ``<root>/<relative…>`` across :func:`runtime_roots`."""
    for root in runtime_roots(component):
        candidate = root.joinpath(*relative)
        if candidate.is_file():
            return candidate
    return None


def find_runtime_directory(component: str, *relative: str) -> Path | None:
    """First existing directory at ``<root>/<relative…>`` across :func:`runtime_roots`."""
    for root in runtime_roots(component):
        candidate = root.joinpath(*relative)
        if candidate.is_dir():
            return candidate
    return None
