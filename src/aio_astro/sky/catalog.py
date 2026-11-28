"""Bundled HYG/OpenNGC catalog access; licenses and source versions are in data/README.md.

Rows in ``catalog.json.gz`` are JSON arrays (see scripts/build_sky_data.py). Indices 0..9 are
the original 0.7 layout; 10..14 add OpenNGC sizes, orientation, surface brightness and the
constellation. Both 10-field and 15-field rows load, so older data stays readable.
"""

import gzip
import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from importlib.resources import files

from aio_astro.domain.models import Target

LEGACY_ROW_FIELDS = 10
ROW_FIELDS = 15


@dataclass(frozen=True, slots=True)
class CatalogObject:
    """A fixed catalog entry; unknown measurements are ``None``, never estimated.

    ``pm_ra``/``pm_dec`` are proper motions in mas/yr (RA component includes cos δ).
    ``major_arcmin``/``minor_arcmin`` are OpenNGC apparent axes, ``position_angle_deg`` the
    major-axis PA east of north, and ``surface_brightness`` OpenNGC's mean B-band surface
    brightness within the 25 mag/arcsec² isophote, in mag/arcsec² (galaxies only).
    ``constellation`` is the published abbreviation: HYG ``con`` for stars, OpenNGC ``Const``
    for deep-sky objects (OpenNGC writes Serpens Caput/Cauda as ``Se1``/``Se2``).
    """

    target: Target
    kind: str
    magnitude: float | None
    identifier: str = ""
    aliases: tuple[str, ...] = ()
    color_index: float | None = None
    pm_ra: float = 0.0
    pm_dec: float = 0.0
    major_arcmin: float | None = None
    minor_arcmin: float | None = None
    position_angle_deg: float | None = None
    surface_brightness: float | None = None
    constellation: str = ""


def object_from_row(row: Sequence) -> CatalogObject:
    """Decode one bundled catalog row (10-field legacy or 15-field current layout)."""
    if len(row) not in (LEGACY_ROW_FIELDS, ROW_FIELDS):
        raise ValueError(
            f"Catalog row has {len(row)} fields; expected {LEGACY_ROW_FIELDS} or {ROW_FIELDS}"
        )
    extra = row[LEGACY_ROW_FIELDS:] if len(row) == ROW_FIELDS else (None, None, None, None, "")
    return CatalogObject(
        Target(row[1], row[2], row[3]),
        row[4],
        row[5],
        row[0],
        tuple(row[6]),
        row[7],
        row[8],
        row[9],
        *extra[:4],
        extra[4] or "",
    )


@cache
def load_catalog() -> tuple[CatalogObject, ...]:
    content = files("aio_astro.data").joinpath("catalog.json.gz").read_bytes()
    return tuple(object_from_row(row) for row in json.loads(gzip.decompress(content)))
