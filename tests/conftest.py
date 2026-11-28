"""Shared test helpers."""

import os

import pytest

from aio_astro.paths import VENDOR_ENV
from aio_astro.services.json_store import CONFIG_DIR_ENV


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
