"""Fetch JPL Horizons planet-centred states for planetary moons and build the bundled table.

This developer tool never runs in the app. It queries the NASA/JPL Horizons API
(https://ssd-api.jpl.nasa.gov/doc/horizons.html) through ``curl``, keeping each raw response in
the staging directory so a rebuild from the same responses is byte-identical, then writes
``satellites.json.gz`` (gzip mtime 0, compact JSON) for :mod:`aio_astro.sky.satellites`.

States are geometric, ICRF axes, centred on the parent planet's body centre (Horizons
``500@<planet>``), in TDB, km and km/s, every twelfth of an orbit. Each moon gets a reference
circle: the mean orbital plane (summed angular momentum), the mean radius, and a phase growing
uniformly at the least-squares mean motion. Its radial, along-track and normal departures from
that circle are smooth, so they are fitted with Chebyshev polynomials over equal segments of
1, 2, 4 or 8 orbits, each segment getting the lowest degree whose fit to the positions and
velocities stays within a margin of the tolerance (:data:`TOLERANCE_ARCSEC` at the planet's
closest distance from Earth in that segment). Coefficients are stored as integers of a per-moon
quantum (1/40 of its tightest tolerance). Every candidate is checked, after quantisation, against
every fetched state and a second Horizons fetch on an unrelated 997-minute grid; the smallest
candidate within :data:`ACCEPT_ARCSEC` is kept with its largest error, and the build fails when
there is none.

Usage (network access needed for the first run only)::

    uv run python scripts/build_satellite_data.py /path/to/staging src/aio_astro/data
"""

import argparse
import gzip
import hashlib
import json
import re
import subprocess
import time
import urllib.parse
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.coordinates import get_body
from astropy.time import Time
from erfa import ErfaWarning
from numpy.polynomial import chebyshev as cheb

from aio_astro.sky.astrometry import offline_astrometry
from aio_astro.sky.satellites import DATA_FILE, DATA_FORMAT, parse
from aio_astro.sky.spacecraft import J2000_JD

API = "https://ssd.jpl.nasa.gov/api/horizons.api"
TOLERANCE_ARCSEC = 0.1  # fit error allowed, as seen from Earth at the planet's distance
ACCEPT_ARCSEC = 0.15  # largest error kept, against every fetched and check state
SEGMENT_ORBITS = (1, 2, 4, 8)
MAX_SEGMENT_DAYS = 40.0
SAMPLES_PER_ORBIT = 12
MAX_DEGREE = 40
CHECK_STEP_MIN = 997
MAX_ROWS = 40_000  # Horizons rows per request
WINDOW_START = "2020-01-01"
WINDOW_STOP = "2036-01-01"
REQUEST_PAUSE_S = 0.5
PLANET_IDS = {"Mars": "499", "Jupiter": "599", "Saturn": "699", "Uranus": "799", "Neptune": "899"}


@dataclass(frozen=True)
class Moon:
    name: str
    horizons_id: str
    parent: str
    numeral: str
    period_days: float  # approximate sidereal period, only to choose sampling and segments
    description: str
    # The planet's centre wobbles with its other big moons, and that wobble is part of every
    # planet-centred offset: sample at least this finely (a twelfth of this period) to avoid
    # aliasing it (Jupiter: ~84 km from Ganymede, ~20 km from Io; Saturn: ~290 km from Titan).
    sample_period_days: float | None = None


MOONS = (
    Moon("Phobos", "401", "Mars", "I", 0.31891,
         "Mars's larger, inner moon; mag ~11, very close to the glare of Mars"),
    Moon("Deimos", "402", "Mars", "II", 1.26244, "Mars's small outer moon; mag ~12"),
    Moon("Io", "501", "Jupiter", "I", 1.769138,
         "Galilean moon; the most volcanically active body known"),
    Moon("Europa", "502", "Jupiter", "II", 3.551181,
         "Galilean moon with an ice crust over a subsurface ocean"),
    Moon("Ganymede", "503", "Jupiter", "III", 7.154553,
         "Galilean moon; the largest moon in the Solar System", 3.551181),
    Moon("Callisto", "504", "Jupiter", "IV", 16.689017,
         "Galilean moon; the outermost and most heavily cratered", 3.551181),
    Moon("Mimas", "601", "Saturn", "I", 0.942422,
         "Small inner moon with the huge crater Herschel; mag ~13"),
    Moon("Enceladus", "602", "Saturn", "II", 1.370218, "Icy moon venting water plumes; mag ~12"),
    Moon("Tethys", "603", "Saturn", "III", 1.887802, "Icy moon; mag ~10"),
    Moon("Dione", "604", "Saturn", "IV", 2.736915, "Icy moon; mag ~10"),
    Moon("Rhea", "605", "Saturn", "V", 4.517500, "Saturn's second-largest moon; mag ~10"),
    Moon("Titan", "606", "Saturn", "VI", 15.945421,
         "Saturn's largest moon, with a thick atmosphere; mag ~8"),
    Moon("Hyperion", "607", "Saturn", "VII", 21.276609,
         "Irregular, chaotically tumbling moon; mag ~14", 7.97271),
    Moon("Iapetus", "608", "Saturn", "VIII", 79.330183,
         "Two-toned moon, brighter west of Saturn than east; mag 10–12", 15.945421),
    Moon("Ariel", "701", "Uranus", "I", 2.520379, "Uranian moon; mag ~14"),
    Moon("Umbriel", "702", "Uranus", "II", 4.144177, "Darkest of the large Uranian moons; mag ~15"),
    Moon("Titania", "703", "Uranus", "III", 8.705872, "Largest moon of Uranus; mag ~14"),
    Moon("Oberon", "704", "Uranus", "IV", 13.463239, "Outermost large Uranian moon; mag ~14"),
    Moon("Miranda", "705", "Uranus", "V", 1.413479, "Small inner Uranian moon; mag ~16"),
    Moon("Triton", "801", "Neptune", "I", 5.876854,
         "Neptune's large retrograde moon, a captured Kuiper Belt object; mag ~13.5"),
)  # fmt: skip


@dataclass
class States:
    days: np.ndarray
    position: np.ndarray
    velocity: np.ndarray
    text: str  # the first reply's full text (header with physical data)


def _days(date: str) -> float:
    return float(Time(date, scale="tdb").jd - J2000_JD)


def _request(
    staging: Path, command: str, centre: str, name: str, start: float, stop: float, step_min: int
) -> str:
    params = {
        "format": "json",
        "COMMAND": f"'{command}'",
        "OBJ_DATA": "'YES'",
        "MAKE_EPHEM": "'YES'",
        "EPHEM_TYPE": "'VECTORS'",
        "CENTER": f"'500@{centre}'",
        "REF_PLANE": "'FRAME'",
        "REF_SYSTEM": "'ICRF'",
        "TIME_TYPE": "'TDB'",
        "START_TIME": f"'JD {J2000_JD + start:.8f}'",
        "STOP_TIME": f"'JD {J2000_JD + stop:.8f}'",
        "STEP_SIZE": f"'{step_min}m'",
        "VEC_TABLE": "'2'",
        "VEC_CORR": "'NONE'",
        "OUT_UNITS": "'KM-S'",
        "CSV_FORMAT": "'YES'",
        "VEC_LABELS": "'NO'",
    }
    query = urllib.parse.urlencode(params)
    path = staging / f"{command}_{hashlib.sha256(query.encode()).hexdigest()[:20]}.json"
    if not path.exists():
        result = subprocess.run(
            ["curl", "-sS", "--fail", "-m", "300", f"{API}?{query}"],
            capture_output=True,
            check=True,
        )
        json.loads(result.stdout)  # refuse to cache anything but a JSON reply
        path.write_bytes(result.stdout)
        time.sleep(REQUEST_PAUSE_S)
    reply = json.loads(path.read_text())
    if "result" not in reply or "$$SOE" not in reply["result"]:
        raise RuntimeError(f"Horizons error for {name}: {str(reply)[:800]}")
    return reply["result"]


def fetch(
    staging: Path,
    command: str,
    centre: str,
    name: str,
    start: float,
    stop: float,
    step_min: int,
) -> States:
    """States of Horizons ``command`` relative to ``500@centre`` on a uniform grid, in
    requests of at most :data:`MAX_ROWS` rows."""
    chunk = MAX_ROWS * step_min / 1440.0
    days, values, first = [], [], None
    begin = start
    while begin < stop:
        end = min(stop, begin + chunk)
        text = _request(staging, command, centre, name, begin, end, step_min)
        first = first or text
        body = text.split("$$SOE", 1)[1].split("$$EOE", 1)[0]
        rows = [line.split(",") for line in body.strip().splitlines()]
        jd = np.array([float(row[0]) for row in rows]) - J2000_JD
        keep = jd > (days[-1][-1] if days else -np.inf)
        days.append(jd[keep])
        values.append(np.array([[float(v) for v in row[2:8]] for row in rows])[keep])
        begin = end
    stacked = np.concatenate(values)
    return States(np.concatenate(days), stacked[:, :3], stacked[:, 3:], first)


def header_number(text: str, label: str) -> float | None:
    match = re.search(rf"{label}\s*=\s*([-+]?\d+(?:\.\d+)?)", text)
    return None if match is None else float(match.group(1))


def planet_distance_km(parent: str, days: np.ndarray) -> np.ndarray:
    when = Time(J2000_JD, days, format="jd", scale="tdb")
    with offline_astrometry():
        coord = get_body(parent.lower(), when, ephemeris="builtin")
    return np.asarray(coord.distance.to_value(u.km), dtype=np.float64)


_DERIVATIVE = {n: cheb.chebder(np.eye(n + 1)) for n in range(1, MAX_DEGREE + 1)}


def fit_segment(
    tau: np.ndarray,
    position: np.ndarray,
    velocity_tau: np.ndarray,
    allowed: float,
    lowest: int,
    highest: int,
) -> np.ndarray:
    """Lowest-degree least-squares Chebyshev (3, degree + 1) within ``allowed`` km at samples."""
    weight = 0.1  # light velocity rows steady the curve between samples
    target = np.vstack([position, weight * velocity_tau])
    top = max(3, min(MAX_DEGREE, highest))
    for degree in range(min(max(3, lowest), top), top + 1):
        basis = cheb.chebvander(tau, degree)
        slope = cheb.chebvander(tau, degree - 1) @ _DERIVATIVE[degree]
        matrix = np.vstack([basis, weight * slope])
        coefficients = np.linalg.lstsq(matrix, target, rcond=None)[0].T
        error = np.linalg.norm(basis @ coefficients.T - position, axis=1).max()
        if error <= allowed:
            return coefficients
    if lowest > 3:
        return fit_segment(tau, position, velocity_tau, allowed, 3, highest)
    raise RuntimeError(f"No Chebyshev fit within {allowed:.3f} km up to degree {top}")


def reference(states: States, start: float) -> dict:
    """Mean orbital plane, circle radius and uniform phase rate of the fetched states."""
    momentum = np.cross(states.position, states.velocity)
    pole = momentum.sum(axis=0)
    pole /= np.linalg.norm(pole)
    seed = np.array([0.0, 0.0, 1.0]) if abs(pole[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    x = np.cross(seed, pole)
    x /= np.linalg.norm(x)
    frame = np.column_stack([x, np.cross(pole, x), pole])
    plane = states.position @ frame
    phase = np.unwrap(np.arctan2(plane[:, 1], plane[:, 0]))
    rate, phase0 = np.polyfit(states.days - start, phase, 1)
    circle = float(np.mean(np.hypot(plane[:, 0], plane[:, 1])))
    return {"frame": frame, "circle_km": circle, "phase_rad": float(phase0), "rate": float(rate)}


def departures(states: States, ref: dict, start: float) -> tuple[np.ndarray, np.ndarray]:
    """Radial/along-track/normal departures from the reference circle and their rates."""
    plane = states.position @ ref["frame"]
    speed = states.velocity @ ref["frame"]
    phase = ref["phase_rad"] + ref["rate"] * (states.days - start)
    cos, sin = np.cos(phase), np.sin(phase)
    x = cos * plane[:, 0] + sin * plane[:, 1]
    y = -sin * plane[:, 0] + cos * plane[:, 1]
    rate_s = ref["rate"] / 86400.0
    dx = cos * speed[:, 0] + sin * speed[:, 1] + rate_s * y
    dy = -sin * speed[:, 0] + cos * speed[:, 1] - rate_s * x
    return (
        np.column_stack([x - ref["circle_km"], y, plane[:, 2]]),
        np.column_stack([dx, dy, speed[:, 2]]),
    )


def fit(states, ref, start, length, allowed_of, margin):
    """Integer coefficients for equal segments of ``length`` days (degrees, flat, quantum)."""
    value, rate = departures(states, ref, start)
    segments = int(np.floor((states.days[-1] - start) / length))
    edges = start + length * np.arange(segments + 1)
    allowed = allowed_of(edges, length)
    quantum = float(allowed.min()) / 40.0
    degrees, flat = [], []
    for k in range(segments):
        a, b = edges[k], edges[k + 1]
        inside = np.flatnonzero((states.days >= a - 1e-9) & (states.days <= b + 1e-9))
        tau = 2 * (states.days[inside] - a) / length - 1
        lowest = degrees[-1] - 1 if degrees else 3
        coefficients = fit_segment(
            tau, value[inside], rate[inside] * (length * 86400.0 / 2), allowed[k] * margin,
            lowest, inside.size * 3 // 4,
        )  # fmt: skip
        integers = np.rint(coefficients / quantum).astype(np.int64)
        degrees.append(integers.shape[1] - 1)
        flat.extend(int(v) for v in integers.ravel())
    return degrees, flat, quantum


def best_fit(
    name: str,
    states: States,
    check: States,
    start: float,
    lengths: list[float],
    max_days: float,
    allowed_of: Callable[[np.ndarray, float], np.ndarray],
    seen_of: Callable[[np.ndarray], np.ndarray],
    make_item: Callable[[float, dict, float, list[int], list[int]], dict],
    model_of: Callable[[dict], Callable[[np.ndarray], np.ndarray]],
) -> dict:
    """The smallest checked fit over segment ``lengths`` (see the module docstring).

    ``allowed_of(edges, length)`` gives each segment's tolerance in km, ``seen_of(days)`` the
    distance from Earth used to express errors in arcseconds, ``make_item`` the document entry
    and ``model_of(item)`` a function evaluating that entry exactly as the app will.
    """
    ref = reference(states, start)
    best = None
    for length in lengths:
        if length > max_days and best is not None:
            break
        candidate = None  # the last margin's result that fitted
        for margin in (0.5, 0.25, 0.12):
            try:
                degrees, flat, quantum = fit(states, ref, start, length, allowed_of, margin)
            except RuntimeError as error:
                print(f"  {name}: {length:.3f} d segments, margin {margin}: {error}")
                break
            item = make_item(length, ref, quantum, degrees, flat)
            model = model_of(item)
            worst_km = worst_arcsec = 0.0
            for sample in (states, check):
                keep = sample.days <= start + length * len(degrees)
                error = np.linalg.norm(model(sample.days[keep]) - sample.position[keep], axis=1)
                seen = seen_of(sample.days[keep])
                worst_km = max(worst_km, float(error.max()))
                worst_arcsec = max(worst_arcsec, float((np.degrees(error / seen) * 3600).max()))
            candidate = (item, worst_km, worst_arcsec, margin)
            if worst_arcsec <= TOLERANCE_ARCSEC:
                break
        if candidate is None:
            continue
        item, worst_km, worst_arcsec, margin = candidate
        flat, degrees = item["c"], item["degrees"]
        item["max_error_km"] = round(worst_km, 4)
        item["max_error_arcsec"] = round(worst_arcsec, 4)
        print(
            f"  {name}: {length:.3f} d segments, margin {margin}: "
            f"{len(flat):,} coefficients, mean degree {np.mean(degrees):.1f}, "
            f"max error {worst_km:.2f} km = {worst_arcsec:.3f}″"
        )
        if worst_arcsec <= ACCEPT_ARCSEC and (best is None or len(flat) < len(best["c"])):
            best = item
    if best is None:
        raise RuntimeError(f"{name}: no fit within {ACCEPT_ARCSEC}″")
    print(f"{name}: kept {best['segment_days']:.3f} d segments, {len(best['c']):,} values")
    return best


def retrieved_date(text: str) -> str:
    banner = re.search(r"Ephemeris / \S+ \w{3} (\w{3}) +(\d+) [\d:]+ (\d{4})", text)
    if banner is None:
        raise RuntimeError("Unrecognised Horizons banner")
    month, day, year = banner.groups()
    return time.strftime("%Y-%m-%d", time.strptime(f"{year} {month} {day}", "%Y %b %d"))


def tolerance_of(distance: Callable[[np.ndarray], np.ndarray]):
    """``allowed_of`` for :func:`best_fit`: the tolerance at the closest Earth distance among
    each segment's ends and middle."""

    def allowed_of(edges: np.ndarray, length: float) -> np.ndarray:
        count = edges.size - 1
        near = distance(np.concatenate([edges, edges[:-1] + length / 2]))
        near = np.minimum(np.minimum(near[:count], near[1 : count + 1]), near[count + 1 :])
        return np.radians(TOLERANCE_ARCSEC / 3600) * near

    return allowed_of


def build(staging: Path, moon: Moon) -> dict:
    start, stop = _days(WINDOW_START), _days(WINDOW_STOP)
    step_min = int((moon.sample_period_days or moon.period_days) * 1440 / SAMPLES_PER_ORBIT)
    centre = PLANET_IDS[moon.parent]
    states = fetch(staging, moon.horizons_id, centre, moon.name, start, stop, step_min)
    check = fetch(
        staging, moon.horizons_id, centre, moon.name, start + 0.37 * step_min / 1440, stop,
        CHECK_STEP_MIN,
    )  # fmt: skip
    target = re.search(r"Target body name: (.+?)\s+\{source: ([^}]+)\}", states.text)
    radius = header_number(states.text, r"Mean radius \(km\)") or header_number(
        states.text, r"Radius \(km\)"
    )
    if target is None or radius is None:
        raise RuntimeError(f"Unrecognised Horizons header for {moon.name}")

    def distance(days: np.ndarray) -> np.ndarray:
        return planet_distance_km(moon.parent, days)

    def make_item(length, ref, quantum, degrees, flat) -> dict:
        return {
            "name": moon.name,
            "parent": moon.parent,
            "designation": f"{moon.parent} {moon.numeral}",
            "description": moon.description,
            "horizons_id": moon.horizons_id,
            "horizons_name": target.group(1).strip(),
            "source": target.group(2).strip(),
            "radius_km": radius,
            "v10": header_number(states.text, r"V\(1,0\)"),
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
        return parse(_document([item])).satellites[0].offset_km

    best = best_fit(
        moon.name, states, check, start, [moon.period_days * n for n in SEGMENT_ORBITS],
        MAX_SEGMENT_DAYS, tolerance_of(distance), distance, make_item, model_of,
    )  # fmt: skip
    best["retrieved"] = retrieved_date(states.text)
    return best


def _document(items: list[dict]) -> dict:
    return {
        "format": DATA_FORMAT,
        "source": "NASA/JPL Horizons API (Solar System Dynamics Group, JPL/Caltech)",
        "frame": "ICRF axes, parent planet body centre, TDB days since J2000.0, km, geometric",
        "centre": "parent",
        "fetched": "",
        "tolerance_arcsec": TOLERANCE_ARCSEC,
        "satellites": items,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("staging", type=Path, help="Directory for cached raw Horizons replies")
    parser.add_argument("output", type=Path, help="Destination data directory")
    parser.add_argument("--only", nargs="*", help="Build just these moons (for testing)")
    args = parser.parse_args()
    warnings.simplefilter("ignore", ErfaWarning)  # UTC of dates past the leap-second table
    args.staging.mkdir(parents=True, exist_ok=True)
    chosen = [moon for moon in MOONS if not args.only or moon.name in args.only]
    built = [build(args.staging, moon) for moon in chosen]
    fetched = max(item.pop("retrieved") for item in built)
    document = {**_document(built), "fetched": fetched}
    parse(document)  # the app must accept exactly what is written
    path = args.output / DATA_FILE
    with gzip.GzipFile(filename=str(path), mode="wb", mtime=0) as output:
        output.write(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode())
    print(f"Wrote {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
