"""Fetch JPL Horizons state vectors for deep-space probes and build the bundled trajectory table.

This developer tool never runs in the app. It queries the NASA/JPL Horizons API
(https://ssd-api.jpl.nasa.gov/doc/horizons.html) through ``curl``, keeping each raw response in
the staging directory so a rebuild from the same responses is byte-identical, then writes
``spacecraft.json.gz`` (gzip mtime 0, compact JSON) for :mod:`aio_astro.sky.spacecraft`.

States are geometric (no light time or aberration), ICRF axes, centred on the geocentre
(Horizons ``500@399``), in TDB, km and km/s. Geocentric states keep Earth flybys exact: the
app's own Earth ephemeris cancels out of the topocentric vector. Each span is first fetched
every 12 h; wherever cubic Hermite interpolation from the 1-day nodes misses the tolerance at
the 12 h midpoints (flybys, perijoves, perihelia, manoeuvres) that stretch is fetched again at
30 min, 5 min, 1 min and finally 10 s spacing. All fetched states are then thinned greedily
to the fewest nodes that still reproduce every fetched state within the tolerance, and the
largest remaining error is recorded.

Usage (network access needed for the first run only)::

    uv run python scripts/build_spacecraft_data.py /path/to/staging src/aio_astro/data
"""

import argparse
import gzip
import hashlib
import json
import re
import subprocess
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from astropy.time import Time

from aio_astro.sky.spacecraft import DATA_FILE, DATA_FORMAT, J2000_JD, hermite, parse

API = "https://ssd.jpl.nasa.gov/api/horizons.api"
TOLERANCE_ARCSEC = 0.1  # interpolation error allowed, as seen from the geocentre
MINIMUM_TOLERANCE_KM = 0.005  # never demand better than this (Earth flybys)
REJECT_ARCSEC = 2.0  # fail the build if any fetched state is worse than this
HALF_STEPS_S = (43200, 1800, 300, 60, 10)  # sample spacing per refinement level, seconds
WINDOW_START = "2020-01-01"
WINDOW_STOP = "2040-01-01"
REQUEST_PAUSE_S = 0.5


@dataclass(frozen=True)
class Craft:
    name: str
    horizons_id: str
    start: str  # TDB calendar date; inside Horizons' coverage
    stop: str
    description: str
    aliases: tuple[str, ...] = ()


# Spans are the Horizons trajectory coverage found on 2026-11-21, clipped to 2020–2040.
CRAFT = (
    Craft("Voyager 1", "-31", WINDOW_START, WINDOW_STOP,
          "Launched 1977; in interstellar space since 2012"),
    Craft("Voyager 2", "-32", WINDOW_START, WINDOW_STOP,
          "Launched 1977; in interstellar space since 2018"),
    Craft("New Horizons", "-98", WINDOW_START, WINDOW_STOP,
          "Pluto flyby 2015, Arrokoth 2019; now in the Kuiper Belt"),
    Craft("Pioneer 10", "-23", WINDOW_START, WINDOW_STOP,
          "Launched 1972; last signal 2003; untracked, so its position is a prediction"),
    Craft("Pioneer 11", "-24", WINDOW_START, WINDOW_STOP,
          "Launched 1973; last signal 1995; untracked, so its position is a prediction"),
    Craft("JWST", "-170", "2021-12-26", "2031-11-16",
          "James Webb Space Telescope, orbiting Sun–Earth L2",
          ("James Webb Space Telescope", "Webb")),
    Craft("Euclid", "-680", "2023-07-02", "2031-10-05",
          "ESA survey telescope orbiting Sun–Earth L2"),
    Craft("Gaia", "-139479", WINDOW_START, WINDOW_STOP,
          "ESA astrometry mission; retired in 2025 and moved off Sun–Earth L2"),
    Craft("Europa Clipper", "-159", "2024-10-15", "2034-09-03",
          "NASA mission en route to Jupiter's moon Europa", ("Clipper",)),
    Craft("JUICE", "-28", "2023-04-15", "2031-07-21",
          "ESA Jupiter Icy Moons Explorer, en route to Jupiter", ("Jupiter Icy Moons Explorer",)),
    Craft("Lucy", "-49", "2021-10-17", "2033-03-13",
          "NASA tour of the Jupiter Trojan asteroids"),
    Craft("Psyche", "-255", "2023-10-14", "2029-02-24",
          "NASA mission en route to asteroid (16) Psyche"),
    Craft("Juno", "-61", WINDOW_START, "2028-09-02", "NASA Jupiter orbiter"),
    Craft("Parker Solar Probe", "-96", WINDOW_START, "2030-01-01",
          "NASA probe making the closest passes of the Sun", ("Parker", "PSP")),
    Craft("Solar Orbiter", "-144", "2020-02-11", "2030-11-20",
          "ESA/NASA Sun observatory", ("SolO",)),
    Craft("BepiColombo", "-121", WINDOW_START, "2027-04-11",
          "ESA/JAXA Mercury mission (Mercury Planetary Orbiter)", ("MPO-BepiColombo",)),
    Craft("OSIRIS-APEX", "-64", WINDOW_START, "2030-03-22",
          "Formerly OSIRIS-REx; en route to asteroid (99942) Apophis", ("OSIRIS-REx",)),
    Craft("Hera", "-91", "2024-10-08", "2027-01-13",
          "ESA mission to the Didymos–Dimorphos asteroid pair"),
    Craft("Hayabusa2", "-37", WINDOW_START, "2027-01-29",
          "JAXA extended mission to asteroid 1998 KY26", ("Hayabusa 2",)),
)  # fmt: skip


@dataclass
class Response:
    days: np.ndarray  # TDB days since J2000
    position: np.ndarray
    velocity: np.ndarray
    target: str
    source: str
    retrieved: str  # "YYYY-MM-DD" from the Horizons banner


def _julian(days: float) -> str:
    return f"JD {J2000_JD + days:.8f}"


def _days(date: str) -> float:
    return float(Time(date, scale="tdb").jd - J2000_JD)


def _step(start: float, stop: float, step_s: int) -> str:
    """Horizons STEP_SIZE: whole minutes, or a count of equal intervals below a minute."""
    if step_s % 60 == 0:
        return f"{step_s // 60}m"
    return str(round((stop - start) * 86400 / step_s))


def fetch(staging: Path, craft: Craft, start: float, stop: float, step_s: int) -> Response:
    params = {
        "format": "json",
        "COMMAND": f"'{craft.horizons_id}'",
        "OBJ_DATA": "'NO'",
        "MAKE_EPHEM": "'YES'",
        "EPHEM_TYPE": "'VECTORS'",
        "CENTER": "'500@399'",
        "REF_PLANE": "'FRAME'",
        "REF_SYSTEM": "'ICRF'",
        "TIME_TYPE": "'TDB'",
        "START_TIME": f"'{_julian(start)}'",
        "STOP_TIME": f"'{_julian(stop)}'",
        "STEP_SIZE": f"'{_step(start, stop, step_s)}'",
        "VEC_TABLE": "'2'",
        "VEC_CORR": "'NONE'",
        "OUT_UNITS": "'KM-S'",
        "CSV_FORMAT": "'YES'",
        "VEC_LABELS": "'NO'",
    }
    query = urllib.parse.urlencode(params)
    path = staging / f"{craft.horizons_id}_{hashlib.sha256(query.encode()).hexdigest()[:20]}.json"
    if not path.exists():
        result = subprocess.run(
            ["curl", "-sS", "--fail", "-m", "180", f"{API}?{query}"],
            capture_output=True,
            check=True,
        )
        json.loads(result.stdout)  # refuse to cache anything but a JSON reply
        path.write_bytes(result.stdout)
        time.sleep(REQUEST_PAUSE_S)
    reply = json.loads(path.read_text())
    if "result" not in reply:
        raise RuntimeError(f"Horizons error for {craft.name}: {reply.get('error', reply)}")
    text = reply["result"]
    if "$$SOE" not in text:
        raise RuntimeError(f"Horizons returned no states for {craft.name}:\n{text[:800]}")
    body = text.split("$$SOE", 1)[1].split("$$EOE", 1)[0]
    rows = [line.split(",") for line in body.strip().splitlines()]
    jd = np.array([float(row[0]) for row in rows])
    values = np.array([[float(value) for value in row[2:8]] for row in rows])
    target = re.search(r"Target body name: (.+?)\s+\{source: ([^}]+)\}", text)
    banner = re.search(r"Ephemeris / \S+ \w{3} (\w{3}) +(\d+) [\d:]+ (\d{4})", text)
    if target is None or banner is None:
        raise RuntimeError(f"Unrecognised Horizons header for {craft.name}")
    month, day, year = banner.groups()
    retrieved = time.strftime("%Y-%m-%d", time.strptime(f"{year} {month} {day}", "%Y %b %d"))
    return Response(
        jd - J2000_JD,
        values[:, :3],
        values[:, 3:],
        target.group(1).strip(),
        target.group(2).strip(),
        retrieved,
    )


def tolerance_km(position: np.ndarray) -> np.ndarray:
    distance = np.linalg.norm(position, axis=1)  # geocentric states
    return np.maximum(MINIMUM_TOLERANCE_KM, np.radians(TOLERANCE_ARCSEC / 3600) * distance)


def failing_intervals(response: Response) -> list[int]:
    """Node intervals (even samples are nodes) whose odd midpoint misses the tolerance."""
    nodes = slice(0, None, 2)
    mids = slice(1, None, 2)
    guess = hermite(
        response.days[nodes],
        response.position[nodes],
        response.velocity[nodes],
        response.days[mids],
    )
    error = np.linalg.norm(guess - response.position[mids], axis=1)
    return list(np.flatnonzero(error > tolerance_km(response.position[mids])))


def runs(indices: list[int], count: int) -> list[tuple[int, int]]:
    """Contiguous runs of failing intervals, widened by one interval each side."""
    result: list[tuple[int, int]] = []
    for index in indices:
        low, high = max(0, index - 1), min(count - 1, index + 1)
        if result and low <= result[-1][1] + 1:
            result[-1] = (result[-1][0], high)
        else:
            result.append((low, high))
    return result


def collect(staging: Path, craft: Craft) -> tuple[list[Response], Response]:
    """Every fetched response for ``craft``: the 12 h base span plus refinements."""
    base = fetch(staging, craft, _days(craft.start), _days(craft.stop), HALF_STEPS_S[0])
    responses = [base]
    pending = [(base, 0)]
    while pending:
        response, level = pending.pop()
        bad = failing_intervals(response)
        if not bad:
            continue
        if level + 1 == len(HALF_STEPS_S):
            print(f"  {craft.name}: {len(bad)} 20 s intervals still above tolerance")
            continue
        nodes = response.days[::2]
        for first, last in runs(bad, nodes.size - 1):
            finer = fetch(staging, craft, nodes[first], nodes[last + 1], HALF_STEPS_S[level + 1])
            responses.append(finer)
            pending.append((finer, level + 1))
    return responses, base


def thin(days: np.ndarray, position: np.ndarray, velocity: np.ndarray) -> list[int]:
    """Greedy node choice: each segment as long as every inner sample stays in tolerance."""
    allowed = tolerance_km(position)

    def fits(i: int, j: int) -> bool:
        if j - i < 2:
            return True
        inner = slice(i + 1, j)
        guess = hermite(days[[i, j]], position[[i, j]], velocity[[i, j]], days[inner])
        return bool(np.all(np.linalg.norm(guess - position[inner], axis=1) <= allowed[inner]))

    nodes, i, last = [0], 0, days.size - 1
    while i < last:
        good, step = i + 1, 1
        while good + step <= last and fits(i, good + step):
            good, step = good + step, step * 2
        high = min(good + step, last + 1)  # first known (or assumed) failure
        while high - good > 1:
            middle = (good + high) // 2
            if fits(i, middle):
                good = middle
            else:
                high = middle
        nodes.append(good)
        i = good
    return nodes


def build(staging: Path, craft: Craft) -> tuple[dict, str]:
    responses, base = collect(staging, craft)
    days = np.concatenate([item.days for item in responses])
    position = np.concatenate([item.position for item in responses])
    velocity = np.concatenate([item.velocity for item in responses])
    order = np.argsort(days, kind="stable")
    days, position, velocity = days[order], position[order], velocity[order]
    keep = np.concatenate(([True], np.diff(days) > 1e-9))
    days, position, velocity = days[keep], position[keep], velocity[keep]
    chosen = thin(days, position, velocity)
    t = np.round(days[chosen], 9)
    p = np.round(position[chosen], 3)
    v = np.round(velocity[chosen], 9)
    guess = hermite(t, p, v, days)
    error_km = np.linalg.norm(guess - position, axis=1)
    distance = np.linalg.norm(position, axis=1)
    error_arcsec = np.degrees(error_km / distance) * 3600
    if error_arcsec.max() > REJECT_ARCSEC:
        raise RuntimeError(f"{craft.name}: interpolation error {error_arcsec.max():.2f}″")
    print(
        f"{craft.name:20s} {base.target} [{base.source}] {days.size} states -> {len(chosen)} "
        f"nodes; max error {error_km.max():.3f} km / {error_arcsec.max():.3f}″"
    )
    item = {
        "name": craft.name,
        "aliases": list(craft.aliases),
        "description": craft.description,
        "horizons_id": craft.horizons_id,
        "horizons_name": base.target,
        "source": base.source,
        "max_error_km": round(float(error_km.max()), 3),
        "max_error_arcsec": round(float(error_arcsec.max()), 3),
        "t": t.tolist(),
        "p": p.reshape(-1).tolist(),
        "v": v.reshape(-1).tolist(),
    }
    return item, base.retrieved


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("staging", type=Path, help="Directory for cached raw Horizons replies")
    parser.add_argument("output", type=Path, help="Destination data directory")
    args = parser.parse_args()
    args.staging.mkdir(parents=True, exist_ok=True)
    built = [build(args.staging, craft) for craft in CRAFT]
    document = {
        "format": DATA_FORMAT,
        "source": "NASA/JPL Horizons API (Solar System Dynamics Group, JPL/Caltech)",
        "frame": "ICRF, geocentre (Earth body centre), TDB days since J2000.0, km, km/s, geometric",
        "centre": "geocentre",
        "fetched": max(retrieved for _, retrieved in built),
        "tolerance_arcsec": TOLERANCE_ARCSEC,
        "spacecraft": [item for item, _ in built],
    }
    parse(document)  # the app must accept exactly what is written
    path = args.output / DATA_FILE
    with gzip.GzipFile(filename=str(path), mode="wb", mtime=0) as output:
        output.write(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode())
    print(f"Wrote {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
