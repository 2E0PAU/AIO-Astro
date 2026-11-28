"""The atlas frame selection remembered between sessions in ``atlas_frames.json``.

Versioned and written atomically like the other user files; a damaged or newer-format file
is reported and never overwritten. A missing file means "first run". File format, version 1::

    {"version": 1, "ticked": ["GT71 + 0.8× reducer + ASI2600MC Pro"],
     "angle_deg": 0.0, "anchor": "selected"}
"""

from collections.abc import Iterable
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from aio_astro.domain.optics import DEFAULT_FRAME_TRAIN, OpticalTrain, TrainPurpose
from aio_astro.services.json_store import (
    atomic_write_json,
    config_dir,
    json_number,
    json_object,
    read_versioned_json,
)

FORMAT_VERSION = 1
ANCHORS = ("selected", "view", "mount")
"""Where frames are centred: selected target, view centre or mount pointing."""


@dataclass(frozen=True, slots=True)
class FrameState:
    ticked: tuple[str, ...] = ()  # names of the trains drawn as frames
    angle_deg: float = 0.0
    anchor: str = "selected"

    def __post_init__(self) -> None:
        ticked = tuple(self.ticked)
        if not all(isinstance(name, str) for name in ticked):
            raise ValueError("Ticked train names must be text")
        if not isfinite(self.angle_deg):
            raise ValueError("The frame angle must be a finite number")
        if self.anchor not in ANCHORS:
            raise ValueError(f"Unknown frame anchor {self.anchor!r}")
        object.__setattr__(self, "ticked", tuple(dict.fromkeys(ticked)))
        object.__setattr__(self, "angle_deg", float(self.angle_deg) % 360.0)


def first_run_state(trains: Iterable[OpticalTrain]) -> FrameState:
    """Tick one frame on a first run so frames are visible at once.

    The GT71 default train when present, else the first deep-sky train, else nothing.
    """
    trains = tuple(trains)
    names = [train.name for train in trains]
    if DEFAULT_FRAME_TRAIN in names:
        return FrameState((DEFAULT_FRAME_TRAIN,))
    deep_sky = [train.name for train in trains if train.purpose is TrainPurpose.DEEP_SKY]
    return FrameState(tuple(deep_sky[:1]))


def default_frame_state_path() -> Path:
    return config_dir() / "atlas_frames.json"


class FrameStateStore:
    """Load and replace the remembered frame selection."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_frame_state_path()

    def load(self) -> FrameState | None:
        """The saved state, or ``None`` when nothing has been saved yet."""
        try:
            data = read_versioned_json(self.path, version=FORMAT_VERSION, collection="ticked")
            if data is None:
                return None
            json_object(
                data,
                "The frame selection file",
                required=("version", "ticked", "angle_deg", "anchor"),
            )
            if not isinstance(data["anchor"], str):
                raise ValueError("The frame anchor must be text")
            return FrameState(
                tuple(data["ticked"]), json_number(data["angle_deg"], "Frame angle"), data["anchor"]
            )
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"Unable to read the frame selection at {self.path}: {exc}") from exc

    def save(self, state: FrameState) -> None:
        """Atomically replace the saved state; an unreadable file is never overwritten."""
        self.load()
        try:
            atomic_write_json(
                self.path,
                {
                    "version": FORMAT_VERSION,
                    "ticked": list(state.ticked),
                    "angle_deg": state.angle_deg,
                    "anchor": state.anchor,
                },
            )
        except OSError as exc:
            raise ValueError(f"Unable to save the frame selection to {self.path}: {exc}") from exc
