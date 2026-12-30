"""Turn a user-supplied start/finish into coordinates, preferring offline lookups.

Resolution order:

1. ``"lat,lon"`` coordinates are used as-is.
2. ``"City, ST"`` is looked up in the bundled Census gazetteer (no network).
3. Anything else (street addresses, landmarks, a city without a state) goes to
   Nominatim, the free OpenStreetMap geocoder, and the answer is cached.

So the usual request needs no geocoding API call at all.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from .places import get_gazetteer, parse_state


class LocationError(Exception):
    """The location is not usable: unknown, or not in the United States."""


class GeocodingUnavailable(Exception):
    """The geocoding service could not be reached."""


@dataclass(frozen=True, slots=True)
class Location:
    query: str
    name: str
    lat: float
    lon: float
    source: str  # "coordinates" | "gazetteer" | "nominatim"

    def as_dict(self) -> dict:
        data = asdict(self)
        data["lat"], data["lon"] = round(self.lat, 6), round(self.lon, 6)
        return data


# Coarse bounding boxes (south, north, west, east) for a cheap "is this in the
# USA?" check on raw coordinates. Text inputs are checked properly instead: the
# gazetteer only contains US places and Nominatim reports the country.
_US_BOUNDS = (
    (24.3, 49.5, -125.0, -66.8),  # contiguous states
    (51.0, 71.6, -180.0, -129.9),  # Alaska
    (18.8, 22.4, -160.4, -154.7),  # Hawaii
)
_COORDINATES_RE = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
_COUNTRY_RE = re.compile(r"^(usa|us|u\.s\.a?\.?|united states(?: of america)?)$", re.IGNORECASE)
_ZIP_RE = re.compile(r"\s+\d{5}(?:-\d{4})?$")

_session = requests.Session()


def in_united_states(lat: float, lon: float) -> bool:
    return any(s <= lat <= n and w <= lon <= e for s, n, w, e in _US_BOUNDS)


def resolve_location(text: str) -> tuple[Location, int]:
    """Resolve ``text`` to a :class:`Location`.

    Returns the location and the number of external API calls it took (0 or 1).
    """
    query = " ".join(text.split())
    if not query:
        raise LocationError("Location is empty.")

    coordinates = _COORDINATES_RE.match(query)
    if coordinates:
        lat, lon = float(coordinates.group(1)), float(coordinates.group(2))
        if not in_united_states(lat, lon):
            raise LocationError(f'"{query}" is not inside the United States.')
        return Location(query, f"{lat:.5f}, {lon:.5f}", lat, lon, "coordinates"), 0

    place = _lookup_city_state(query)
    if place is not None:
        return Location(query, place.label, place.lat, place.lon, "gazetteer"), 0

    return _geocode_with_nominatim(query)


def _lookup_city_state(query: str):
    """Match "Dallas, TX", "Dallas TX", "Dallas, Texas 75201, USA" against the gazetteer."""
    parts = [part.strip() for part in query.split(",") if part.strip()]
    if len(parts) > 1 and _COUNTRY_RE.match(parts[-1]):
        parts.pop()
    if len(parts) == 2:
        city, state_text = parts[0], _ZIP_RE.sub("", parts[1])
    elif len(parts) == 1:
        # No comma: accept a trailing two-letter state code ("Dallas TX").
        match = re.match(r"^(.+?)\s+([A-Za-z]{2})$", _ZIP_RE.sub("", parts[0]))
        if not match:
            return None
        city, state_text = match.group(1), match.group(2)
    else:
        return None  # looks like a street address; let the geocoder handle it
    state = parse_state(state_text)
    if state is None:
        return None
    return get_gazetteer().lookup(city, state)


def _geocode_with_nominatim(query: str) -> tuple[Location, int]:
    config = settings.FUEL_PLANNER
    cache_key = "geocode:v1:" + hashlib.sha1(query.lower().encode()).hexdigest()
    cached = cache.get(cache_key)
    if cached is not None:
        return Location(query=query, **cached), 0

    try:
        # Deliberately not restricted to the US: a filtered search would turn
        # "Toronto, ON" into some "Toronto Court" in Indiana instead of an error.
        response = _session.get(
            config["NOMINATIM_URL"],
            params={"q": query, "format": "jsonv2", "limit": 1, "addressdetails": 1},
            headers={"User-Agent": config["HTTP_USER_AGENT"]},
            timeout=config["HTTP_TIMEOUT_SECONDS"],
        )
        response.raise_for_status()
        results = response.json()
    except (requests.RequestException, ValueError) as error:
        raise GeocodingUnavailable(f"The geocoding service is unavailable ({error}).") from error

    if not results:
        raise LocationError(f'Could not find "{query}". Try "City, ST" or "latitude,longitude".')
    best = results[0]
    address = best.get("address") or {}
    if address.get("country_code") != "us":
        country = address.get("country") or "another country"
        raise LocationError(
            f'"{query}" was found in {country}; both locations must be inside the United States.'
        )
    found = {
        "name": best.get("display_name", query),
        "lat": float(best["lat"]),
        "lon": float(best["lon"]),
        "source": "nominatim",
    }
    cache.set(cache_key, found, config["GEOCODE_CACHE_SECONDS"])
    return Location(query=query, **found), 1
