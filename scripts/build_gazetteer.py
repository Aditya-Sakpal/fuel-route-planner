"""Build ``data/us_places.csv`` from the US Census Bureau Gazetteer files.

The fuel price list only gives a city and state per truck stop, so we need an
offline city -> coordinate lookup. The Census Gazetteer is public domain and
covers ~68k incorporated places, census designated places and county
subdivisions (townships), which is enough to place almost every truck stop
without calling a geocoding API.

The output has one row per lookup key (``key,state,name,lat,lon``) so the
application can load it without doing any name processing at startup.

Usage (run once, the output is committed to the repo):

    python scripts/build_gazetteer.py Gaz_place_national.zip Gaz_cousubs_national.zip

Source: https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html
"""

from __future__ import annotations

import csv
import io
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from planner.services.places import US_STATES, gazetteer_aliases  # noqa: E402

OUTPUT = ROOT / "data" / "us_places.csv"
# Real places beat townships, which beat the purely statistical CCDs.
KIND_PRIORITY = {"place": 0, "cousub": 1}


def read_gazetteer(zip_path: str):
    with zipfile.ZipFile(zip_path) as archive:
        raw = archive.read(archive.namelist()[0]).decode("utf-8", "replace")
    delimiter = "|" if "|" in raw.splitlines()[0] else "\t"
    reader = csv.reader(io.StringIO(raw), delimiter=delimiter)
    header = [column.strip() for column in next(reader)]
    for row in reader:
        yield dict(zip(header, (value.strip() for value in row), strict=False))


def main(place_zip: str, cousub_zip: str) -> None:
    best: dict[tuple[str, str], tuple] = {}
    for kind, path in (("place", place_zip), ("cousub", cousub_zip)):
        for record in read_gazetteer(path):
            state = record["USPS"]
            if state not in US_STATES:
                continue
            name = record["NAME"]
            if kind == "cousub" and any(character.isdigit() for character in name):
                continue  # "District 3", "Township 12": never a postal city name
            statistical = name.endswith((" CCD", " UT"))
            for position, (key, display) in enumerate(gazetteer_aliases(name)):
                # Lower rank wins: kind, statistical area, alias position,
                # then the larger of two namesakes in the same state.
                rank = (KIND_PRIORITY[kind], statistical, position, -float(record["ALAND_SQMI"]))
                slot = (key, state)
                if slot in best and best[slot][0] <= rank:
                    continue
                best[slot] = (
                    rank,
                    display,
                    f"{float(record['INTPTLAT']):.5f}",
                    f"{float(record['INTPTLONG']):.5f}",
                )

    with OUTPUT.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["key", "state", "name", "lat", "lon"])
        for (key, state), (_, name, lat, lon) in sorted(
            best.items(), key=lambda item: (item[0][1], item[0][0])
        ):
            writer.writerow([key, state, name, lat, lon])
    print(f"wrote {len(best)} lookup keys to {OUTPUT}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
