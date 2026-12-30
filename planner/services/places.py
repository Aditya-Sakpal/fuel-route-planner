"""Offline US place lookup backed by the Census Gazetteer (``data/us_places.csv``).

Used twice:

* at import time, to give every truck stop a coordinate from its city/state;
* at request time, to resolve "City, ST" inputs without calling a geocoder.

``scripts/build_gazetteer.py`` uses the naming helpers below to precompute the
lookup keys, so loading the index at runtime is a plain CSV read.
"""

from __future__ import annotations

import csv
import os
import re
import threading
from dataclasses import dataclass

from django.conf import settings

US_STATES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
}
STATE_BY_NAME = {name.lower(): code for code, name in US_STATES.items()}
STATE_BY_NAME.update({"washington dc": "DC", "washington d c": "DC", "d c": "DC"})

# Legal/statistical descriptors the Census appends to a place name. They are
# always lowercase (or CDP/CCD/UT), which is what tells "Oklahoma City city"
# apart from "Carson City", so the match is deliberately case-sensitive.
_DESCRIPTORS = (
    "consolidated government",
    "metropolitan government",
    "unified government",
    "metro government",
    "urban county",
    "charter township",
    "city and borough",
    "township",
    "municipality",
    "plantation",
    "borough",
    "village",
    "precinct",
    "district",
    "city",
    "town",
    "CDP",
    "CCD",
    "UT",
)
_DESCRIPTOR_RE = re.compile(rf"\s+(?:{'|'.join(_DESCRIPTORS)})$")
_BALANCE_RE = re.compile(r"\s*\(balance\)")
_ABBREVIATIONS = {
    "st": "saint",
    "ste": "sainte",
    "ft": "fort",
    "mt": "mount",
    "mtn": "mountain",
    "pt": "point",
    "spgs": "springs",
    "hts": "heights",
    "jct": "junction",
    "n": "north",
    "s": "south",
    "e": "east",
    "w": "west",
}


def normalize_place_name(name: str) -> str:
    """Canonical key for a place name: lowercase, no punctuation, abbreviations expanded."""
    text = name.lower().replace("&", " and ")
    text = re.sub(r"[.'’`]", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return " ".join(_ABBREVIATIONS.get(token, token) for token in text.split())


def strip_descriptor(name: str) -> str:
    """ "Big Cabin town" -> "Big Cabin"; "Oklahoma City city" -> "Oklahoma City"."""
    return _DESCRIPTOR_RE.sub("", _BALANCE_RE.sub("", name).strip(), count=1).strip()


def gazetteer_aliases(name: str) -> list[tuple[str, str]]:
    """Every ``(lookup key, display name)`` a gazetteer entry answers to, best first."""
    names = [name]
    alternate = re.match(r"^(.*?)\s*\((?!balance)([^)]+)\)\s*(.*)$", name)
    if alternate:  # "San Buenaventura (Ventura) city" answers to both names
        names = [
            f"{alternate.group(1)} {alternate.group(3)}",
            f"{alternate.group(2)} {alternate.group(3)}",
        ]
    aliases = []
    for candidate in names:
        base = strip_descriptor(candidate)
        aliases.append(base)
        # Consolidated city-counties: "Nashville-Davidson metropolitan
        # government", "Lexington-Fayette urban county", "Macon-Bibb County".
        if re.search(r"government|[Cc]ounty|\(balance\)", candidate) and re.search(r"[-/]", base):
            aliases.append(re.split(r"[-/]", base)[0])
        if base.endswith(" City"):  # "Boise City city" is just Boise to everyone else
            aliases.append(base[: -len(" City")])
        if base.startswith("Urban "):  # "Urban Honolulu CDP"
            aliases.insert(0, base[len("Urban ") :])
    seen = {}
    for alias in aliases:
        seen.setdefault(normalize_place_name(alias), alias.strip())
    return [(key, display) for key, display in seen.items() if key]


@dataclass(frozen=True, slots=True)
class Place:
    name: str
    state: str
    lat: float
    lon: float

    @property
    def label(self) -> str:
        return f"{self.name}, {self.state}"


class Gazetteer:
    """In-memory ``(normalized name, state) -> place`` index, loaded lazily once.

    ``overrides_path`` is an optional second file in the same format holding
    places the Census does not list (see ``scripts/geocode_missing_cities.py``).
    """

    def __init__(self, csv_path, overrides_path=None):
        self._paths = [csv_path] + ([overrides_path] if overrides_path else [])
        self._index: dict[tuple[str, str], tuple] | None = None
        self._compact: dict[tuple[str, str], tuple] = {}
        self._lock = threading.Lock()

    def _load(self) -> None:
        index: dict[tuple[str, str], tuple] = {}
        compact: dict[tuple[str, str], tuple] = {}
        for path in self._paths:
            if not os.path.exists(path):
                continue
            with open(path, newline="", encoding="utf-8") as handle:
                reader = csv.reader(handle)
                next(reader)  # header: key,state,name,lat,lon
                for key, state, name, lat, lon in reader:
                    row = (name, state, lat, lon)
                    index.setdefault((key, state), row)
                    # "mc calla" / "mccalla", "de forest" / "deforest", ...
                    compact.setdefault((key.replace(" ", ""), state), row)
        self._compact = compact
        self._index = index

    def _ensure_loaded(self) -> None:
        if self._index is None:
            with self._lock:
                if self._index is None:
                    self._load()

    def __len__(self) -> int:
        self._ensure_loaded()
        return len(self._index)

    def lookup(self, city: str, state: str) -> Place | None:
        self._ensure_loaded()
        key = normalize_place_name(city)
        state = state.strip().upper()
        row = self._index.get((key, state)) or self._compact.get((key.replace(" ", ""), state))
        if row is None:
            return None
        return Place(row[0], row[1], float(row[2]), float(row[3]))


_gazetteer: Gazetteer | None = None
_gazetteer_lock = threading.Lock()


def get_gazetteer() -> Gazetteer:
    global _gazetteer
    if _gazetteer is None:
        with _gazetteer_lock:
            if _gazetteer is None:
                config = settings.FUEL_PLANNER
                _gazetteer = Gazetteer(config["GAZETTEER_CSV"], config["CITY_OVERRIDES_CSV"])
    return _gazetteer


def parse_state(token: str) -> str | None:
    """Return a USPS code for ``TX`` / ``Texas`` style input, else ``None``."""
    cleaned = re.sub(r"[^a-z ]", " ", token.lower())
    cleaned = " ".join(cleaned.split())
    if cleaned.upper() in US_STATES:
        return cleaned.upper()
    return STATE_BY_NAME.get(cleaned)
