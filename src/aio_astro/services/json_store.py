"""Shared persistence policy for small, versioned, user-owned JSON files.

All stores write atomically (temporary file, fsync, ``os.replace``) and refuse to
overwrite a file they cannot read, so a damaged or newer-format file is never lost.
Tests and portable installs may redirect every store with ``AIO_ASTRO_CONFIG_DIR``.
"""

import json
import os
import sys
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

CONFIG_DIR_ENV = "AIO_ASTRO_CONFIG_DIR"
APPLICATION_DIR_NAME = "AIO Astro"


def config_dir() -> Path:
    """Return the directory holding user configuration files.

    ``AIO_ASTRO_CONFIG_DIR`` wins when set to a non-empty value; otherwise macOS uses
    ``~/Library/Application Support/AIO Astro`` and other systems use
    ``$XDG_CONFIG_HOME/AIO Astro`` (default ``~/.config/AIO Astro``).
    """
    override = os.environ.get(CONFIG_DIR_ENV, "")
    if override.strip():
        return Path(override).expanduser()
    base = (
        Path.home() / "Library" / "Application Support"
        if sys.platform == "darwin"
        else Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    )
    return base / APPLICATION_DIR_NAME


def atomic_write_json(path: Path, data: Any) -> None:
    """Write ``data`` as indented JSON so readers see the old or the new file, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.stem}-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_versioned_json(path: Path, *, version: int, collection: str) -> dict[str, Any] | None:
    """Parse a ``{"version": n, collection: [...]}`` document; ``None`` when the file is absent.

    Raises ``OSError`` or ``ValueError`` (including JSON syntax errors) for unreadable,
    malformed or unsupported-version content; callers add the path to the message.
    """
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("The file does not contain a JSON object")
    if type(data.get("version")) is not int or data["version"] != version:
        raise ValueError(f"Unsupported format version {data.get('version')!r} (expected {version})")
    if not isinstance(data.get(collection), list):
        raise ValueError(f"Missing {collection!r} list")
    return data


def json_object(
    raw: object, what: str, *, required: Iterable[str], optional: Iterable[str] = ()
) -> Mapping[str, Any]:
    """Check that ``raw`` is an object with the required keys and no unknown keys.

    Unknown keys are rejected rather than dropped, because the next save would
    otherwise silently discard data written by a newer or edited file.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"{what} must be a JSON object")
    required = tuple(required)
    missing = [key for key in required if key not in raw]
    if missing:
        raise ValueError(f"{what} is missing {', '.join(missing)}")
    unknown = sorted(set(raw) - set(required) - set(optional))
    if unknown:
        raise ValueError(f"{what} has unknown fields {', '.join(unknown)}")
    return raw


def json_number(value: object, what: str) -> float:
    """Return a JSON number as ``float``; booleans and strings are rejected."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{what} must be a number")
    return float(value)
