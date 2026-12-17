"""Shared test helpers."""

import os
import sys
from pathlib import Path

import pytest

from aio_astro.paths import VENDOR_ENV
from aio_astro.services.json_store import CONFIG_DIR_ENV

if sys.platform == "win32":
    # Qt's offscreen platform on Windows has no font database of its own. Without the
    # system font folder every glyph is a placeholder box with made-up metrics, which
    # breaks layout-size checks; desktop subprocesses inherit this setting.
    _fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if _fonts.is_dir():
        os.environ.setdefault("QT_QPA_FONTDIR", str(_fonts))


@pytest.fixture
def desktop_env(tmp_path) -> dict[str, str]:
    """Environment for a desktop smoke subprocess: offscreen Qt, configuration confined to
    ``tmp_path / "config"`` and no developer vendor override, so the real Application Support
    folder is never read or written."""
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", CONFIG_DIR_ENV: str(config)}
    env.pop(VENDOR_ENV, None)
    return env
