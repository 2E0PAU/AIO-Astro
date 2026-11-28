"""Fetch JPL Horizons states of the Moon and the planets and build the bundled table.

This developer tool never runs in the app. It queries the NASA/JPL Horizons API through
``curl`` (cached in the staging directory, so a rebuild from the same replies is
byte-identical) and writes ``major_bodies.json.gz`` for :mod:`aio_astro.sky.major_bodies`.

States are geometric, ICRF axes, TDB, km and km/s, from 2000-01-01 to mid-2051 (so that every
table's whole segments reach at least 2050-01-01): the planets'
body centres (Horizons 199 … 899, not the system barycentres) relative to the Solar-System
barycentre (``500@0``), and the Moon (301) relative to the geocentre (``500@399``). The fit is
the planetary-moon method of ``build_satellite_data.py``: a reference circle plus Chebyshev
departures over equal segments, quantised, with the tolerance of 0.1″ at the body's closest
distance from Earth in each segment. Each candidate segment length is checked against every
fetched state and an independent 997-minute Horizons grid; the smallest within 0.15″ is kept.

Sampling is fine enough for the body centres' wobble about their system barycentre: Jupiter's
centre moves ~100 km with Ganymede and Callisto, Saturn's ~290 km with Titan.

The Earth (399, from ``500@0``) is bundled too, only to correct the others: Astropy's offline
barycentric Earth is ~100 km from Horizons' (it moves Mars by 0.2″), so the app shifts each
planet by the difference at the observation instant and Astropy's Earth then cancels.

Usage (network access needed for the first run only)::

    uv run python scripts/build_major_body_data.py /path/to/staging src/aio_astro/data
"""

import argparse
import gzip
import json
import re
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from erfa import ErfaWarning

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_satellite_data import (  # noqa: E402 - the sibling script is the shared fitter
    CHECK_STEP_MIN,
    TOLERANCE_ARCSEC,
    best_fit,
    fetch,
    planet_distance_km,
    retrieved_date,
    tolerance_of,
)

from aio_astro.sky.major_bodies import DATA_FILE, DATA_FORMAT, parse  # noqa: E402
from aio_astro.sky.spacecraft import J2000_JD  # noqa: E402

WINDOW_START = "2000-01-01"
WINDOW_STOP = "2051-07-01"  # beyond 2050 so that whole segments (up to 512 d) cover 2050


@dataclass(frozen=True)
class Body:
    name: str
    horizons_id: str
    centre: str  # Horizons centre body: "0" (Solar-System barycentre) or "399" (Earth)
    step_min: int
    lengths: tuple[float, ...]  # candidate segment lengths, days
    # Tolerance distance when it is not the body's own distance from Earth (the Earth table
    # only corrects other bodies, so it must be good enough for Venus at its closest).
    fixed_distance_km: float | None = None


BODIES = (
    Body("Moon", "301", "399", 240, (1.0, 2.0, 4.0, 8.0)),
    Body("Mercury", "199", "0", 720, (16.0, 32.0, 64.0)),
    Body("Venus", "299", "0", 1440, (32.0, 64.0, 128.0)),
    Body("Mars", "499", "0", 1440, (32.0, 64.0, 128.0)),
    Body("Jupiter", "599", "0", 720, (32.0, 64.0, 128.0)),
    Body("Saturn", "699", "0", 1440, (32.0, 64.0, 128.0)),
    Body("Uranus", "799", "0", 2880, (128.0, 256.0, 512.0)),
    Body("Neptune", "899", "0", 2880, (128.0, 256.0, 512.0)),
    Body("Earth", "399", "0", 240, (8.0, 16.0, 32.0, 64.0), 0.264 * 149_597_870.7),
)


def _days(date: str) -> float:
    from astropy.time import Time

    return float(Time(date, scale="tdb").jd - J2000_JD)


def _document(items: list[dict], fetched: str = "") -> dict:
    return {
        "format": DATA_FORMAT,
        "source": "NASA/JPL Horizons API (Solar System Dynamics Group, JPL/Caltech)",
        "frame": "ICRF axes; planets: body centre from the Solar-System barycentre; Moon: from "
        "the geocentre; TDB days since J2000.0, km, geometric",
        "fetched": fetched,
        "tolerance_arcsec": TOLERANCE_ARCSEC,
        "bodies": items,
    }


def build(staging: Path, body: Body) -> dict:
    start, stop = _days(WINDOW_START), _days(WINDOW_STOP)
    ident, centre = body.horizons_id, body.centre
    states = fetch(staging, ident, centre, body.name, start, stop, body.step_min)
    check = fetch(
        staging, ident, centre, body.name, start + 0.37 * body.step_min / 1440, stop,
        CHECK_STEP_MIN,
    )  # fmt: skip
    target = re.search(r"Target body name: (.+?)\s+\{source: ([^}]+)\}", states.text)
    if target is None:
        raise RuntimeError(f"Unrecognised Horizons header for {body.name}")

    def distance(days):
        if body.fixed_distance_km is not None:
            return np.full(np.shape(days), body.fixed_distance_km)
        return planet_distance_km(body.name, days)

    def make_item(length, ref, quantum, degrees, flat) -> dict:
        return {
            "name": body.name,
            "horizons_id": ident,
            "horizons_name": target.group(1).strip(),
            "source": target.group(2).strip(),
            "centre": "geocentre" if centre == "399" else "ssb",
            "start_days": start,
            "segment_days": length,
            "frame": [round(float(v), 15) for v in ref["frame"].ravel()],
            "circle_km": round(ref["circle_km"], 6),
            "phase_rad": ref["phase_rad"],
            "rate_rad_per_day": ref["rate"],
            "quantum_km": quantum,
            "degrees": degrees,
            "c": flat,
            "max_error_km": 0.0,
            "max_error_arcsec": 0.0,
        }

    def model_of(item: dict):
        return parse(_document([item])).tables[body.name].position_km

    best = best_fit(
        body.name, states, check, start, list(body.lengths), float("inf"),
        tolerance_of(distance), distance, make_item, model_of,
    )  # fmt: skip
    best["retrieved"] = retrieved_date(states.text)
    return best


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("staging", type=Path, help="Directory for cached raw Horizons replies")
    parser.add_argument("output", type=Path, help="Destination data directory")
    parser.add_argument("--only", nargs="*", help="Build just these bodies (for testing)")
    args = parser.parse_args()
    warnings.simplefilter("ignore", ErfaWarning)  # UTC of dates past the leap-second table
    args.staging.mkdir(parents=True, exist_ok=True)
    chosen = [body for body in BODIES if not args.only or body.name in args.only]
    built = [build(args.staging, body) for body in chosen]
    fetched = max(item.pop("retrieved") for item in built)
    document = _document(built, fetched)
    parse(document)  # the app must accept exactly what is written
    path = args.output / DATA_FILE
    with gzip.GzipFile(filename=str(path), mode="wb", mtime=0) as output:
        output.write(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode())
    print(f"Wrote {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
