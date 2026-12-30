"""Driving routes from OSRM (Open Source Routing Machine, OpenStreetMap data).

The public OSRM servers are free and need no API key. Exactly one request is
made per route: it returns the distance, the duration and the full geometry,
which is everything the planner needs.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import requests
from django.conf import settings

from .geo import METERS_PER_MILE, decode_polyline


class RoutingError(Exception):
    """The routing service could not be reached or returned an unusable answer."""


class NoRouteFound(RoutingError):
    """The routing service answered, but there is no drivable route."""


@dataclass(frozen=True, slots=True)
class Route:
    distance_miles: float
    duration_seconds: float
    polyline: str  # encoded polyline, precision 5
    points: np.ndarray  # (n, 2) array of lat, lon
    api_calls: int  # how many HTTP requests it took to get this route


_session = requests.Session()


def fetch_route(start: tuple[float, float], finish: tuple[float, float]) -> Route:
    """Fetch the driving route between two ``(lat, lon)`` points.

    Servers in ``OSRM_BASE_URLS`` are tried in order, so the second one is only
    ever contacted if the first is down.
    """
    config = settings.FUEL_PLANNER
    coordinates = f"{start[1]:.6f},{start[0]:.6f};{finish[1]:.6f},{finish[0]:.6f}"
    params = {
        "overview": "full",
        "geometries": "polyline",
        "steps": "false",
        "alternatives": "false",
    }
    failure: Exception | None = None
    for attempt, base_url in enumerate(config["OSRM_BASE_URLS"], start=1):
        try:
            response = _session.get(
                f"{base_url.rstrip('/')}/route/v1/driving/{coordinates}",
                params=params,
                headers={"User-Agent": config["HTTP_USER_AGENT"]},
                timeout=config["HTTP_TIMEOUT_SECONDS"],
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as error:
            failure = error
            continue
        code = payload.get("code")
        if code in {"NoRoute", "NoSegment"}:
            raise NoRouteFound("No drivable route was found between the two locations.")
        if response.status_code != 200 or code != "Ok" or not payload.get("routes"):
            failure = RoutingError(f"{base_url} answered {response.status_code} {code!r}")
            continue
        best = payload["routes"][0]
        return Route(
            distance_miles=best["distance"] / METERS_PER_MILE,
            duration_seconds=float(best["duration"]),
            polyline=best["geometry"],
            points=decode_polyline(best["geometry"]),
            api_calls=attempt,
        )
    raise RoutingError(f"The routing service is unavailable ({failure}).")
