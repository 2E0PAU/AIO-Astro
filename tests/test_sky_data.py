"""Bundled sky data: catalog fields, OpenNGC addendum, layers and build-script helpers."""

import csv
import gzip
import importlib.util
import json
from collections import Counter
from importlib.resources import files
from pathlib import Path

import numpy as np
import pytest
from astropy.coordinates import SkyCoord

from aio_astro.sky.catalog import CatalogObject, load_catalog, object_from_row
from aio_astro.sky.layers import (
    LAYERS,
    OBLIQUITY_J2000_DEG,
    boundary_lines,
    densify,
    densify_great_circle,
    load_paths,
)
from aio_astro.sky.search import CatalogIndex

ROOT = Path(__file__).resolve().parents[1]
DATA = files("aio_astro.data")


def build_module():
    spec = importlib.util.spec_from_file_location(
        "build_sky_data", ROOT / "scripts" / "build_sky_data.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def index():
    return CatalogIndex(load_catalog())


def find(index, query) -> CatalogObject:
    hits = index.search(query)
    assert hits, query
    return index.objects[hits[0]]


def test_pleiades_from_addendum_has_messier_melotte_and_common_aliases(index):
    pleiades = find(index, "M45")
    assert pleiades.identifier == "Mel022"
    assert pleiades.target.name == "M45 · Mel 22 · Pleiades"
    for alias in ("M 45", "Mel 22", "Melotte 22", "Pleiades", "Mel022"):
        assert find(index, alias) == pleiades
    assert pleiades.kind == "Open cluster"
    assert pleiades.constellation == "Tau"
    assert pleiades.major_arcmin == pytest.approx(150.0)
    assert pleiades.magnitude == pytest.approx(1.2)
    assert pleiades.target.ra_hours == pytest.approx(3.7913, abs=1e-3)


def test_double_cluster_is_caldwell_14(index):
    double = find(index, "C 14")
    assert double.identifier == "C014"
    assert double.target.name == "C 14 · Double Cluster"
    assert find(index, "Caldwell 14") == double
    assert find(index, "Double Cluster") == double
    assert double.kind == "Asterism"
    assert double.constellation == "Per"
    assert double.target.dec_degrees == pytest.approx(57.1375, abs=1e-3)


def test_addendum_special_designations(index):
    m40 = find(index, "M40")
    assert (m40.identifier, m40.target.name, m40.kind) == ("M040", "M40", "Double star")
    assert find(index, "Barnard 33").target.name == "B 33 · Horsehead Nebula"
    assert find(index, "Caldwell 9").kind == "HII region"
    assert find(index, "ESO 56-115").target.name == "ESO 56-115 · Large Magellanic Cloud"
    assert find(index, "HCG 79").kind == "Galaxy group"
    assert find(index, "Cl 399").kind == "Asterism"
    assert find(index, "PGC 143").identifier == "PGC000143"


def test_m31_has_published_size_orientation_and_surface_brightness(index):
    m31 = find(index, "M31")
    assert m31.target.name == "M31 · NGC 224 · Andromeda Galaxy"  # Unchanged 0.7 display.
    assert m31.aliases == ("NGC0224", "NGC 224", "M31", "M 31", "Andromeda Galaxy")
    assert m31.major_arcmin == pytest.approx(177.83)
    assert m31.minor_arcmin == pytest.approx(69.66)
    assert m31.position_angle_deg == pytest.approx(35.0)
    assert m31.surface_brightness == pytest.approx(23.63)
    assert m31.constellation == "And"


def test_stars_carry_constellation_but_no_invented_sizes(index):
    vega = find(index, "Vega")
    assert vega.kind == "Star" and vega.constellation == "Lyr"
    assert vega.major_arcmin is None and vega.position_angle_deg is None
    assert vega.surface_brightness is None
    stars = [obj for obj in load_catalog() if obj.kind == "Star"]
    assert all(obj.identifier.startswith("HYG") for obj in stars)
    assert all(obj.major_arcmin is None for obj in stars)
    assert sum(not obj.constellation for obj in stars) == 0


def test_identifiers_unique_and_counts_match_manifest():
    objects = load_catalog()
    assert len({obj.identifier for obj in objects}) == len(objects)
    manifest = json.loads(DATA.joinpath("manifest.json").read_text())
    stars = sum(obj.kind == "Star" for obj in objects)
    assert (stars, len(objects) - stars) == (manifest["stars"], manifest["deep_sky"])
    assert manifest["addendum"] == 63
    assert sum(not obj.identifier.startswith(("HYG", "NGC", "IC")) for obj in objects) == 63
    hashes = manifest["source_sha256"]
    assert hashes["addendum.csv"] == (
        "c93f983dda6780b76b7b2e9271a856a892627710148a982ee98101a54c642fdd"
    )
    assert hashes["bounds.json"] == (
        "f2e2687af6b20b24567879f838c21874d412efcc93ecc1966be07e78431cc196"
    )
    assert set(hashes) == {
        "addendum.csv",
        "bounds.json",
        "constellations.json",
        "hyg.csv",
        "lines.json",
        "mw.json",
        "ngc.csv",
    }


def test_deep_sky_kinds_are_human_readable():
    kinds = Counter(obj.kind for obj in load_catalog())
    raw_codes = set(build_module().KINDS) - {"Nova", "Other"}
    assert not raw_codes & set(kinds)
    assert {"Galaxy pair", "Reflection nebula", "Dark nebula", "Catalogued star"} <= set(kinds)
    assert kinds["Star"] == 119625


def test_rows_with_ten_or_fifteen_fields_load():
    legacy = ["NGC0001", "NGC 1", 0.1, 27.7, "Galaxy", 12.9, ["NGC0001"], None, 0, 0]
    old = object_from_row(legacy)
    assert old.identifier == "NGC0001" and old.aliases == ("NGC0001",)
    assert (old.major_arcmin, old.minor_arcmin, old.position_angle_deg) == (None, None, None)
    assert (old.surface_brightness, old.constellation) == (None, "")
    current = object_from_row([*legacy, 1.6, 1.1, 112.0, 23.1, "Peg"])
    assert (current.major_arcmin, current.minor_arcmin) == (1.6, 1.1)
    assert (current.position_angle_deg, current.surface_brightness) == (112.0, 23.1)
    assert current.constellation == "Peg"
    assert object_from_row([*legacy, None, None, None, None, None]).constellation == ""
    with pytest.raises(ValueError, match="12 fields"):
        object_from_row([*legacy, 1, 2])


def test_catalog_object_positional_order_is_backward_compatible():
    target = object_from_row(["X", "X", 1, 2, "Star", 3, [], 0.5, 4, 5]).target
    obj = CatalogObject(target, "Star", 3.0, "X", ("X",), 0.5, 4.0, 5.0)
    assert (obj.identifier, obj.color_index, obj.pm_ra, obj.pm_dec) == ("X", 0.5, 4.0, 5.0)
    assert obj.major_arcmin is None and obj.constellation == ""


def test_layers_include_boundaries_ecliptic_and_galactic():
    paths = load_paths()
    assert {path.layer for path in paths} == set(LAYERS)
    for path in paths:
        assert path.coordinates.ndim == 2 and path.coordinates.shape[1] == 2
        assert np.isfinite(path.coordinates).all()
    boundaries = [path.coordinates for path in paths if path.layer == "boundaries"]
    assert len(boundaries) > 80
    for line in boundaries:
        assert np.abs(np.diff(line, axis=0)).max() <= 1.0 + 1e-9
    # Every shared boundary edge is drawn once: no duplicated undirected unit steps.
    steps = Counter()
    for line in boundaries:
        keys = [(round(ra % 360, 3) % 360, round(dec, 3)) for ra, dec in line]
        steps.update(frozenset(pair) for pair in zip(keys, keys[1:], strict=False))
    assert max(steps.values()) == 1


def test_boundaries_match_upstream_vertices():
    upstream = json.loads(
        gzip.decompress(DATA.joinpath("constellation_bounds.json.gz").read_bytes())
    )
    assert len(upstream["features"]) == 89
    vertices = {
        (round(ra % 360, 4) % 360, round(dec, 4))
        for feature in upstream["features"]
        for ring in feature["geometry"]["coordinates"]
        for ra, dec in ring
    }
    drawn = {
        (round(ra % 360, 4) % 360, round(dec, 4))
        for path in load_paths()
        if path.layer == "boundaries"
        for ra, dec in path.coordinates
    }
    assert vertices <= drawn


def test_ecliptic_follows_j2000_obliquity():
    (ecliptic,) = [path.coordinates for path in load_paths() if path.layer == "ecliptic"]
    assert len(ecliptic) == 361
    assert ecliptic[0] == pytest.approx([0.0, 0.0], abs=1e-12)
    assert ecliptic[90] == pytest.approx([90.0, OBLIQUITY_J2000_DEG])
    assert ecliptic[270] == pytest.approx([270.0, -OBLIQUITY_J2000_DEG])
    assert np.abs(np.diff(ecliptic[:, 0])).max() < 1.2  # Continuous RA.
    reference = SkyCoord(
        lon=np.arange(0, 361) * 1.0, lat=np.zeros(361), unit="deg", frame="barycentricmeanecliptic"
    ).icrs
    separation = SkyCoord(ra=ecliptic[:, 0], dec=ecliptic[:, 1], unit="deg").separation(reference)
    assert separation.arcsec.max() < 1.0


def test_galactic_equator_passes_galactic_centre():
    (galactic,) = [path.coordinates for path in load_paths() if path.layer == "galactic"]
    assert len(galactic) == 361
    assert galactic[0] == pytest.approx([266.405, -28.936], abs=1e-3)
    assert galactic[:, 1].max() == pytest.approx(90 - 27.128, abs=0.01)  # NGP at δ = +27.128°.
    assert np.abs(np.diff(galactic[:, 0])).max() < 3.0  # Continuous RA (unwrapped).


def test_densify_wraps_short_way_and_keeps_vertices():
    line = densify([[179.5, 10.0], [-179.5, 10.0], [-179.5, 12.5]])
    assert line[0] == pytest.approx([179.5, 10.0])
    assert line[-1] == pytest.approx([180.5, 12.5])
    assert np.abs(np.diff(line, axis=0)).max() <= 1.0
    assert len(line) == 1 + 1 + 3


def _unit_vectors(points):
    ra, dec = np.radians(points[:, 0]), np.radians(points[:, 1])
    return np.column_stack((np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)))


def _plane_deviation_deg(points, start, end):
    normal = np.cross(*_unit_vectors(np.array([start, end], dtype=float)))
    normal /= np.linalg.norm(normal)
    vectors = _unit_vectors(np.asarray(points, dtype=float))
    return np.degrees(np.abs(np.arcsin(np.clip(vectors @ normal, -1, 1)))).max()


def test_figure_lines_follow_great_circles_near_the_pole():
    # Polaris – δ UMi: RA/Dec-linear interpolation bows 1.6° off the great circle here.
    start, end = [-96.95, 86.59], [37.95, 89.26]
    line = densify_great_circle([start, end])
    assert _plane_deviation_deg(line, start, end) < 0.01
    assert _plane_deviation_deg(densify([start, end]), start, end) > 1.0
    assert line[0] == pytest.approx(start)
    assert line[-1][1] == pytest.approx(end[1])
    assert (line[-1][0] - end[0]) % 360 == pytest.approx(0.0, abs=1e-9)
    vectors = _unit_vectors(line)
    steps = np.degrees(np.arccos(np.clip(np.sum(vectors[1:] * vectors[:-1], axis=1), -1, 1)))
    assert steps.max() <= 1.0 + 1e-9


def test_every_drawn_figure_segment_lies_on_its_great_circle():
    source = json.loads(gzip.decompress(DATA.joinpath("constellations.json.gz").read_bytes()))
    lines = [line for feature in source["features"] for line in feature["geometry"]["coordinates"]]
    figures = [path.coordinates for path in load_paths() if path.layer == "constellations"]
    assert len(figures) == len(lines)
    worst = 0.0
    for line in lines:
        for start, end in zip(line, line[1:], strict=False):
            segment = densify_great_circle([start, end])
            worst = max(worst, _plane_deviation_deg(segment, start, end))
    assert worst < 0.01
    for drawn, line in zip(figures, lines, strict=True):
        np.testing.assert_allclose(drawn, densify_great_circle(line))


def test_boundary_lines_drop_shared_edges():
    square_a = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
    square_b = [[1, 0], [2, 0], [2, 1], [1, 1], [1, 0]]
    lines = boundary_lines([square_a, square_b])
    edges = sum(len(line) - 1 for line in lines)
    assert edges == 7  # 8 edges, the shared one kept once.


def test_build_designations_and_addendum_rows(tmp_path):
    build = build_module()
    expected = {
        "Mel022": ("Mel", "22"),
        "C009": ("C", "9"),
        "B033": ("B", "33"),
        "PGC000143": ("PGC", "143"),
        "UGC04305": ("UGC", "4305"),
        "HCG079": ("HCG", "79"),
        "ESO056-115": ("ESO", "56-115"),
        "MWSC3156": ("MWSC", "3156"),
        "H05": ("H", "5"),
        "Cl399": ("Cl", "399"),
        "M040": ("M", "40"),
    }
    for identifier, parts in expected.items():
        assert build.designation(identifier) == parts
    with pytest.raises(ValueError):
        build.designation("123")

    header = (  # Column layout of OpenNGC database_files/*.csv.
        "Name;Type;RA;Dec;Const;MajAx;MinAx;PosAng;B-Mag;V-Mag;J-Mag;H-Mag;K-Mag;SurfBr;Hubble;"
        "Pax;Pm-RA;Pm-Dec;RadVel;Redshift;Cstar U-Mag;Cstar B-Mag;Cstar V-Mag;M;NGC;IC;"
        "Cstar Names;Identifiers;Common names;NED notes;OpenNGC notes;Sources"
    ).split(";")
    records = [
        {"Name": "C014", "Type": "*Ass", "RA": "02:20:42.0", "Dec": "+57:08:15", "Const": "Per",
         "MajAx": "50.00", "Common names": "Double Cluster,h & chi Persei"},
        {"Name": "M102", "Type": "Dup", "RA": "14:03:12.54", "Dec": "+54:20:56.2", "M": "101"},
        {"Name": "X001", "Type": "G", "RA": "", "Dec": ""},
        {"Name": "M040", "Type": "**", "RA": "12:22:16.1", "Dec": "+58:05:04", "M": "040",
         "V-Mag": "8.00"},
    ]  # fmt: skip
    source = tmp_path / "addendum.csv"
    with source.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, header, delimiter=";")
        writer.writeheader()
        for record in records:
            writer.writerow({key: record.get(key, "") for key in header})
    rows = build.addendum(source)
    assert [row[0] for row in rows] == ["C014", "M040"]
    double, m40 = rows
    assert double[1] == "C 14 · Double Cluster"
    assert double[6] == ["C014", "C 14", "Caldwell 14", "Double Cluster", "h & chi Persei"]
    assert double[4] == "Asterism" and double[5] is None
    assert double[10:] == [50.0, None, None, None, "Per"]
    assert m40[1] == "M40" and m40[6] == ["M040", "M 40", "M40"] and m40[5] == 8.0
    assert len(double) == len(m40) == 15
    with pytest.raises(ValueError, match="Duplicate"):
        build.require_unique([double, double])


def test_bundled_compressed_outputs_are_deterministic():
    for name in ("catalog.json.gz", "constellation_bounds.json.gz"):
        content = DATA.joinpath(name).read_bytes()
        assert content[4:8] == b"\0\0\0\0"  # gzip MTIME = 0
    bounds = DATA.joinpath("constellation_bounds.json.gz").read_bytes()
    text = gzip.decompress(bounds)
    assert b": " not in text and b", " not in text  # Compact separators.
