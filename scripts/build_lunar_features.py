"""Select lunar surface names from the IAU/USGS Gazetteer and write the bundled table.

This developer tool never runs in the app. Input is the Gazetteer of Planetary Nomenclature
point export ``MOON_nomenclature_center_pts.zip`` (IAU Working Group for Planetary System
Nomenclature and USGS Astrogeology Science Center,
https://planetarynames.wr.usgs.gov/GIS_Downloads), a public-domain US Government work. The tool
reads only the shapefile's attribute table (``.dbf``) and keeps the features an observer can
see: maria and similar plains, near-side and limb craters of at least
:data:`MIN_CRATER_KM`, mountains, valleys, scarps, capes and stations of at least
:data:`MIN_OTHER_KM` (stations at any size). Satellite craters ("Copernicus A") are left out.
Output is ``lunar_features.json.gz`` (gzip mtime 0): name, IAU type code, centre latitude,
east longitude (0–360°) and diameter in km.

Usage::

    uv run python scripts/build_lunar_features.py \
        MOON_nomenclature_center_pts.zip src/aio_astro/data
"""

import argparse
import gzip
import json
import struct
import zipfile
from pathlib import Path

DATA_FILE = "lunar_features.json.gz"
MIN_CRATER_KM = 20.0
MIN_OTHER_KM = 40.0
PLAINS = {"ME", "OC", "SI", "LC", "PA", "PL"}  # mare, oceanus, sinus, lacus, palus, planitia
OTHER = {"MO", "VA", "RU", "PR", "DO", "CA"}  # mons, vallis, rupes, promontorium, dorsum, catena
NEAR_SIDE_LIMIT_DEG = 100.0  # east or west of the mean sub-Earth meridian (libration ≤ 8°)


def records(dbf: bytes) -> list[dict[str, str]]:
    """dBASE III records as strings (enough for the Gazetteer attribute table)."""
    count, header, length = struct.unpack("<IHH", dbf[4:12])
    fields, offset = [], 32
    while dbf[offset] != 0x0D:
        name = dbf[offset : offset + 11].split(b"\0")[0].decode()
        fields.append((name, dbf[offset + 16]))
        offset += 32
    result = []
    for row in range(count):
        start = header + row * length
        if dbf[start] == 0x2A:  # deleted
            continue
        cursor, record = start + 1, {}
        for name, width in fields:
            record[name] = dbf[cursor : cursor + width].decode("utf-8", "replace").strip()
            cursor += width
        result.append(record)
    return result


def keep(record: dict[str, str]) -> bool:
    code = record["code"]
    diameter = float(record["diameter"] or 0)
    east = float(record["center_lon"]) % 360.0
    near = min(east, 360.0 - east) <= NEAR_SIDE_LIMIT_DEG
    if code in PLAINS or code == "ST":
        return near
    if code == "AA":
        return near and diameter >= MIN_CRATER_KM
    if code in OTHER:
        return near and diameter >= MIN_OTHER_KM
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("archive", type=Path, help="MOON_nomenclature_center_pts.zip")
    parser.add_argument("output", type=Path, help="Destination data directory")
    args = parser.parse_args()
    with zipfile.ZipFile(args.archive) as archive:
        name = next(n for n in archive.namelist() if n.lower().endswith(".dbf"))
        rows = records(archive.read(name))
        stamp = max(info.date_time for info in archive.infolist())
    features = sorted(
        (
            [
                " ".join((row["clean_name"] or row["name"]).split()),
                row["code"],
                round(float(row["center_lat"]), 3),
                round(float(row["center_lon"]) % 360.0, 3),
                round(float(row["diameter"] or 0), 1),
            ]
            for row in rows
            if row["approval"].startswith("Adopted") and keep(row)
        ),
        key=lambda item: (-item[4], item[0]),
    )
    document = {
        "format": 1,
        "source": "Gazetteer of Planetary Nomenclature, IAU WGPSN and USGS Astrogeology "
        "Science Center (public domain), MOON_nomenclature_center_pts",
        "exported": "{:04d}-{:02d}-{:02d}".format(*stamp[:3]),
        "columns": ["name", "code", "latitude_deg", "east_longitude_deg", "diameter_km"],
        "features": features,
    }
    path = args.output / DATA_FILE
    with gzip.GzipFile(filename=str(path), mode="wb", mtime=0) as output:
        output.write(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode())
    print(f"Wrote {len(features)} features to {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
