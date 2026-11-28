"""User-editable optical trains in ``optical_trains.json`` (versioned, atomic).

A missing file means the built-in ``DEFAULT_TRAINS`` (nothing is written until the
user saves). An empty saved list is respected. File format, version 1::

    {"version": 1, "trains": [{"name": ..., "telescope": {"name", "aperture_mm",
      "focal_length_mm"}, "sensor": {"name", "width_px", "height_px", "pixel_um",
      "colour"}, "modifier": {"name", "factor", "nominal"}, "binning": 1,
      "purpose": "deep-sky", "notes": "", "mounting": "equatorial"}]}
"""

from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from aio_astro.domain.optics import (
    DEFAULT_TRAINS,
    FocalModifier,
    OpticalTrain,
    SensorSpec,
    TelescopeSpec,
)
from aio_astro.services.json_store import (
    atomic_write_json,
    config_dir,
    json_number,
    json_object,
    read_versioned_json,
)

FORMAT_VERSION = 1
_TRAIN_FIELDS = ("name", "telescope", "sensor", "modifier", "binning", "purpose", "mounting")


def default_optics_path() -> Path:
    return config_dir() / "optical_trains.json"


def train_to_json(train: OpticalTrain) -> dict[str, Any]:
    return {
        "name": train.name,
        "telescope": asdict(train.telescope),
        "sensor": asdict(train.sensor),
        "modifier": asdict(train.modifier),
        "binning": train.binning,
        "purpose": train.purpose.value,
        "notes": train.notes,
        "mounting": train.mounting.value,
    }


def _text(data: Any, key: str, what: str) -> str:
    if not isinstance(data[key], str):
        raise ValueError(f"{what} must be text")
    return data[key]


def _integer(value: object, what: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{what} must be a whole number")
    return value


def _flag(value: object, what: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{what} must be true or false")
    return value


def train_from_json(raw: object) -> OpticalTrain:
    data = json_object(raw, "An optical train", required=_TRAIN_FIELDS, optional=("notes",))
    telescope = json_object(
        data["telescope"], "A telescope", required=("name", "aperture_mm", "focal_length_mm")
    )
    sensor = json_object(
        data["sensor"],
        "A sensor",
        required=("name", "width_px", "height_px", "pixel_um", "colour"),
    )
    modifier = json_object(
        data["modifier"], "A focal modifier", required=("name", "factor"), optional=("nominal",)
    )
    return OpticalTrain(
        _text(data, "name", "Train name"),
        TelescopeSpec(
            _text(telescope, "name", "Telescope name"),
            json_number(telescope["aperture_mm"], "Telescope aperture"),
            json_number(telescope["focal_length_mm"], "Telescope focal length"),
        ),
        SensorSpec(
            _text(sensor, "name", "Sensor name"),
            _integer(sensor["width_px"], "Sensor width"),
            _integer(sensor["height_px"], "Sensor height"),
            json_number(sensor["pixel_um"], "Pixel size"),
            _flag(sensor["colour"], "Sensor colour"),
        ),
        FocalModifier(
            _text(modifier, "name", "Modifier name"),
            json_number(modifier["factor"], "Modifier factor"),
            _flag(modifier.get("nominal", False), "Modifier nominal"),
        ),
        _integer(data["binning"], "Binning"),
        _text(data, "purpose", "Train purpose"),
        _text(data, "notes", "Train notes") if "notes" in data else "",
        _text(data, "mounting", "Train mounting"),
    )


def _unique(trains: Iterable[OpticalTrain]) -> tuple[OpticalTrain, ...]:
    result = tuple(trains)
    names: set[str] = set()
    for train in result:
        if not isinstance(train, OpticalTrain):
            raise ValueError("Only optical trains can be saved")
        if train.name in names:
            raise ValueError(f"Duplicate optical train name {train.name!r}")
        names.add(train.name)
    return result


class OpticsStore:
    """Load and replace the user's optical-train list."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_optics_path()

    def load(self) -> tuple[OpticalTrain, ...]:
        """Return the saved trains, or ``DEFAULT_TRAINS`` when no file exists yet."""
        try:
            data = read_versioned_json(self.path, version=FORMAT_VERSION, collection="trains")
            if data is None:
                return DEFAULT_TRAINS
            json_object(data, "The optical train file", required=("version", "trains"))
            return _unique(train_from_json(raw) for raw in data["trains"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Unable to read optical trains at {self.path}: {exc}") from exc

    def save_all(self, trains: Iterable[OpticalTrain]) -> tuple[OpticalTrain, ...]:
        """Atomically replace the saved list (names must be unique).

        An existing file that cannot be read is never overwritten: move it aside first.
        """
        result = _unique(trains)
        self.load()
        try:
            atomic_write_json(
                self.path,
                {"version": FORMAT_VERSION, "trains": [train_to_json(t) for t in result]},
            )
        except OSError as exc:
            raise ValueError(f"Unable to save optical trains to {self.path}: {exc}") from exc
        return result
