"""In-memory index of fuel stations for fast "which stations are on this route?" queries.

All ~6.5k stations are loaded from the database once per process into numpy
arrays. Matching them against a route is then a single KD-tree query, so the
database is not touched on the request path at all.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from planner.models import FuelStation

from .geo import chord_to_miles, haversine_miles, miles_to_chord, to_unit_vectors

# The route is resampled to one point per this many miles before matching.
ROUTE_SAMPLE_MILES = 0.5


@dataclass(frozen=True, slots=True)
class RouteStation:
    """A station together with where it falls along a particular route."""

    row: int  # row in the StationIndex arrays
    mile: float  # distance from the start of the route to the nearest point on it
    off_route_miles: float  # distance from the station's city to the route line
    price: float


class StationIndex:
    def __init__(self, records: list[dict]):
        self.records = records
        self.lat = np.array([record["latitude"] for record in records], dtype=float)
        self.lon = np.array([record["longitude"] for record in records], dtype=float)
        self.price = np.array([float(record["price"]) for record in records], dtype=float)
        self.xyz = to_unit_vectors(self.lat, self.lon) if records else np.empty((0, 3))

    def __len__(self) -> int:
        return len(self.records)

    @classmethod
    def from_database(cls) -> StationIndex:
        fields = ("opis_id", "name", "address", "city", "state", "price", "latitude", "longitude")
        return cls(list(FuelStation.objects.order_by("opis_id").values(*fields)))

    def along_route(
        self, points: np.ndarray, point_miles: np.ndarray, corridor_miles: float
    ) -> list[RouteStation]:
        """Stations within ``corridor_miles`` of the route, ordered by mile marker.

        ``points`` is the route as an ``(n, 2)`` lat/lon array and
        ``point_miles`` the distance travelled at each of those points.
        """
        if not len(self) or len(points) < 2:
            return []
        total = float(point_miles[-1])
        # Evenly spaced samples along the route: dense enough that the nearest
        # sample is a good stand-in for the nearest point on the line.
        sample_miles = np.linspace(0.0, total, max(2, int(total / ROUTE_SAMPLE_MILES) + 2))
        samples = to_unit_vectors(
            np.interp(sample_miles, point_miles, points[:, 0]),
            np.interp(sample_miles, point_miles, points[:, 1]),
        )
        distance, nearest = cKDTree(samples).query(
            self.xyz, k=1, distance_upper_bound=miles_to_chord(corridor_miles)
        )
        rows = np.flatnonzero(np.isfinite(distance))
        off_route = chord_to_miles(distance[rows])
        matches = [
            RouteStation(
                row=int(row),
                mile=float(sample_miles[nearest[row]]),
                off_route_miles=float(miles),
                price=float(self.price[row]),
            )
            for row, miles in zip(rows, off_route, strict=True)
        ]
        matches.sort(key=lambda station: station.mile)
        return matches

    def nearest(self, lat: float, lon: float, max_miles: float) -> RouteStation | None:
        """The closest station to a point, treated as sitting at the start of the route."""
        if not len(self):
            return None
        distances = haversine_miles(lat, lon, self.lat, self.lon)
        row = int(np.argmin(distances))
        if distances[row] > max_miles:
            return None
        return RouteStation(
            row=row, mile=0.0, off_route_miles=float(distances[row]), price=float(self.price[row])
        )


_index: StationIndex | None = None
_index_lock = threading.Lock()


def get_station_index() -> StationIndex:
    global _index
    if _index is None:
        with _index_lock:
            if _index is None:
                index = StationIndex.from_database()
                if not len(index):
                    return index  # nothing imported yet: do not cache emptiness
                _index = index
    return _index


def reset_station_index() -> None:
    """Drop the cached index (after an import, or between tests)."""
    global _index
    with _index_lock:
        _index = None
