"""The user's Great Red Spot reference: a measured System II longitude, date and drift.

Observers update it from a current JUPOS, ALPO or BAA report; until then the built-in default
(:data:`aio_astro.sky.features.DEFAULT_GRS`) is used and the app says how stale it is.
"""

import json
from datetime import date
from pathlib import Path

from aio_astro.services.json_store import atomic_write_json, config_dir
from aio_astro.sky.features import DEFAULT_GRS, GreatRedSpot


def default_grs_path() -> Path:
    return config_dir() / "great_red_spot.json"


class GrsStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_grs_path()

    def load(self) -> GreatRedSpot:
        """The saved reference, or the built-in default when none was saved."""
        if not self.path.exists():
            return DEFAULT_GRS
        try:
            raw = json.loads(self.path.read_text())
            if raw["version"] != 1:
                raise ValueError("Unsupported format")
            return GreatRedSpot(
                float(raw["longitude_deg"]),
                date.fromisoformat(raw["measured"]),
                float(raw["drift_deg_per_30d"]),
                str(raw["source"]),
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(
                f"Unable to read the Great Red Spot setting at {self.path}: {exc}"
            ) from exc

    def save(self, spot: GreatRedSpot) -> None:
        if self.path.exists():
            self.load()  # never overwrite a file that cannot be read
        atomic_write_json(
            self.path,
            {
                "version": 1,
                "longitude_deg": spot.longitude_deg,
                "measured": spot.measured.isoformat(),
                "drift_deg_per_30d": spot.drift_deg_per_30d,
                "source": spot.source,
            },
        )
