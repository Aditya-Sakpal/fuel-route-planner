"""Geocode the handful of truck stop cities the Census Gazetteer does not know.

About 3% of the cities in the fuel price list are unincorporated communities
("Ruther Glen, VA", "Breezewood, PA") that are not in ``data/us_places.csv``.
This one-off script looks those up with Nominatim (1 request/second, per its
usage policy) and writes ``data/city_overrides.csv``, which is committed so the
application never has to geocode a truck stop at runtime.

Usage:

    python scripts/geocode_missing_cities.py
"""

from __future__ import annotations

import csv
import os
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

from planner.services.places import US_STATES, Gazetteer, normalize_place_name  # noqa: E402

CONFIG = settings.FUEL_PLANNER
OUTPUT = ROOT / "data" / "city_overrides.csv"


def state_bounds(gazetteer_csv) -> dict[str, tuple[float, float, float, float]]:
    """Rough per-state bounding boxes, used to reject geocodes in the wrong state."""
    bounds: dict[str, list[float]] = {}
    with open(gazetteer_csv, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            lat, lon = float(row["lat"]), float(row["lon"])
            box = bounds.setdefault(row["state"], [lat, lat, lon, lon])
            box[0], box[1] = min(box[0], lat), max(box[1], lat)
            box[2], box[3] = min(box[2], lon), max(box[3], lon)
    return {state: (a - 0.5, b + 0.5, c - 0.5, d + 0.5) for state, (a, b, c, d) in bounds.items()}


def main() -> None:
    gazetteer = Gazetteer(CONFIG["GAZETTEER_CSV"], overrides_path=None)
    bounds = state_bounds(CONFIG["GAZETTEER_CSV"])

    missing = set()
    with open(CONFIG["FUEL_PRICES_CSV"], newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            city, state = " ".join(row["City"].split()), row["State"].strip().upper()
            if state in US_STATES and gazetteer.lookup(city, state) is None:
                missing.add((city, state))

    session = requests.Session()
    session.headers["User-Agent"] = CONFIG["HTTP_USER_AGENT"]
    resolved, unresolved = [], []
    for city, state in sorted(missing, key=lambda item: (item[1], item[0])):
        response = session.get(
            CONFIG["NOMINATIM_URL"],
            params={
                "city": city,
                "state": US_STATES[state],
                "countrycodes": "us",
                "format": "jsonv2",
                "limit": 1,
            },
            timeout=CONFIG["HTTP_TIMEOUT_SECONDS"],
        )
        response.raise_for_status()
        results = response.json()
        time.sleep(1.1)
        if results:
            lat, lon = float(results[0]["lat"]), float(results[0]["lon"])
            south, north, west, east = bounds[state]
            if south <= lat <= north and west <= lon <= east:
                resolved.append(
                    (normalize_place_name(city), state, city.title(), f"{lat:.5f}", f"{lon:.5f}")
                )
                continue
        unresolved.append(f"{city}, {state}")

    with OUTPUT.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["key", "state", "name", "lat", "lon"])
        writer.writerows(resolved)
    print(f"resolved {len(resolved)} of {len(missing)} cities -> {OUTPUT}")
    if unresolved:
        print("unresolved:", "; ".join(unresolved))


if __name__ == "__main__":
    main()
