"""Small spherical-geometry toolkit (numpy only, no GIS stack required)."""

from __future__ import annotations

import math

import numpy as np

EARTH_RADIUS_MILES = 3958.7613
METERS_PER_MILE = 1609.344


def haversine_miles(lat1, lon1, lat2, lon2):
    """Great-circle distance in miles. Accepts scalars or numpy arrays (degrees)."""
    lat1, lon1, lat2, lon2 = (np.radians(value) for value in (lat1, lon1, lat2, lon2))
    a = (
        np.sin((lat2 - lat1) / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(a))


def to_unit_vectors(lat, lon) -> np.ndarray:
    """Convert degrees to points on the unit sphere, shape ``(n, 3)``.

    Straight-line (chord) distance between unit vectors is monotonic in
    great-circle distance, which lets a plain KD-tree answer "within N miles".
    """
    lat = np.radians(np.asarray(lat, dtype=float))
    lon = np.radians(np.asarray(lon, dtype=float))
    cos_lat = np.cos(lat)
    return np.column_stack((cos_lat * np.cos(lon), cos_lat * np.sin(lon), np.sin(lat)))


def miles_to_chord(miles: float) -> float:
    return 2 * math.sin(miles / (2 * EARTH_RADIUS_MILES))


def chord_to_miles(chord):
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.clip(np.asarray(chord, dtype=float) / 2, 0, 1))


def cumulative_miles(points: np.ndarray) -> np.ndarray:
    """Distance from the first point to each point along a ``(n, 2)`` lat/lon path."""
    if len(points) < 2:
        return np.zeros(len(points))
    steps = haversine_miles(points[:-1, 0], points[:-1, 1], points[1:, 0], points[1:, 1])
    return np.concatenate(([0.0], np.cumsum(steps)))


def decode_polyline(encoded: str, precision: int = 5) -> np.ndarray:
    """Decode a Google/OSRM encoded polyline into an ``(n, 2)`` array of lat, lon."""
    values = []
    accumulator = shift = 0
    for character in encoded:
        chunk = ord(character) - 63
        accumulator |= (chunk & 0x1F) << shift
        shift += 5
        if chunk < 0x20:
            values.append(~(accumulator >> 1) if accumulator & 1 else accumulator >> 1)
            accumulator = shift = 0
    if len(values) % 2:
        raise ValueError("malformed polyline")
    deltas = np.asarray(values, dtype=np.int64).reshape(-1, 2)
    return np.cumsum(deltas, axis=0) / float(10**precision)
