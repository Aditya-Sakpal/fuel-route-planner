"""Glue: locations -> route -> stations on the route -> cheapest fuel plan."""

from __future__ import annotations

import time

from django.conf import settings
from django.core.cache import cache

from . import routing
from .geo import cumulative_miles
from .geocoding import Location, resolve_location
from .optimizer import NoFeasiblePlan, plan_fuel_stops
from .stations import RouteStation, get_station_index


class PlanError(Exception):
    """The request is valid but no plan can be produced for it."""


def plan_trip(start_text: str, finish_text: str) -> dict:
    """Build the full API response for a trip between two free-text locations."""
    started = time.perf_counter()
    start, start_calls = resolve_location(start_text)
    finish, finish_calls = resolve_location(finish_text)
    if abs(start.lat - finish.lat) < 1e-4 and abs(start.lon - finish.lon) < 1e-4:
        raise PlanError("Start and finish are the same place.")

    # Everything derived from the two coordinates is cached, so asking for the
    # same trip again costs no routing call and no optimisation.
    cache_key = f"plan:v1:{start.lat:.4f},{start.lon:.4f}:{finish.lat:.4f},{finish.lon:.4f}"
    plan = cache.get(cache_key)
    cache_hit = plan is not None
    routing_calls = 0
    if plan is None:
        plan, routing_calls = _build_plan(start, finish)
        cache.set(cache_key, plan, settings.FUEL_PLANNER["ROUTE_CACHE_SECONDS"])

    return {
        "start": start.as_dict(),
        "finish": finish.as_dict(),
        **plan,
        "meta": {
            "routing_api_calls": routing_calls,
            "geocoding_api_calls": start_calls + finish_calls,
            "cache_hit": cache_hit,
            "processing_ms": round((time.perf_counter() - started) * 1000, 1),
        },
    }


def _build_plan(start: Location, finish: Location) -> tuple[dict, int]:
    config = settings.FUEL_PLANNER
    route = routing.fetch_route((start.lat, start.lon), (finish.lat, finish.lon))

    # Mile markers come from the geometry, rescaled so that the last point sits
    # exactly at the distance the routing engine reports.
    point_miles = cumulative_miles(route.points)
    if point_miles[-1] > 0:
        point_miles = point_miles * (route.distance_miles / point_miles[-1])

    index = get_station_index()
    if not len(index):
        raise PlanError("No fuel stations are loaded. Run: python manage.py import_fuel_stations")
    on_route = index.along_route(route.points, point_miles, config["CORRIDOR_MILES"])
    candidates = _thin(on_route, config["CANDIDATE_BUCKET_MILES"])

    # The trip starts on an empty tank, so the first fill-up normally has to be
    # in the first few miles. Where there is no station that early, use the
    # one closest to the start: either the first one along the route, or an
    # off-route station that we treat as a fill-up before setting off.
    start_window = config["START_WINDOW_MILES"]
    if not candidates or candidates[0].mile > start_window:
        nearest = index.nearest(start.lat, start.lon, config["START_FALLBACK_RADIUS_MILES"])
        if nearest is not None and any(station.row == nearest.row for station in on_route):
            start_window = candidates[0].mile
        elif nearest is not None:
            candidates.insert(0, nearest)

    try:
        purchases = plan_fuel_stops(
            [station.mile for station in candidates],
            [station.price for station in candidates],
            route.distance_miles,
            range_miles=config["VEHICLE_RANGE_MILES"],
            mpg=config["VEHICLE_MPG"],
            start_window_miles=start_window,
            stop_penalty=config["STOP_PENALTY_USD"],
        )
    except NoFeasiblePlan as error:
        raise PlanError(str(error)) from error

    stops = []
    for order, purchase in enumerate(purchases, start=1):
        station = candidates[purchase.index]
        record = index.records[station.row]
        stops.append(
            {
                "order": order,
                "station": {
                    "opis_id": record["opis_id"],
                    "name": record["name"],
                    "address": record["address"],
                    "city": record["city"],
                    "state": record["state"],
                    "lat": round(record["latitude"], 5),
                    "lon": round(record["longitude"], 5),
                },
                "mile_marker": round(purchase.mile, 1),
                "distance_from_route_miles": round(station.off_route_miles, 1),
                "price_per_gallon": round(purchase.price, 3),
                "gallons": round(purchase.gallons, 2),
                "cost": round(purchase.cost, 2),
            }
        )

    total_gallons = sum(purchase.gallons for purchase in purchases)
    total_cost = sum(purchase.cost for purchase in purchases)
    plan = {
        "route": {
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_seconds / 3600, 2),
        },
        "fuel": {
            "total_cost": round(total_cost, 2),
            "total_gallons": round(total_gallons, 2),
            "average_price_per_gallon": round(total_cost / total_gallons, 3)
            if total_gallons
            else None,
            "stop_count": len(stops),
            "vehicle_range_miles": config["VEHICLE_RANGE_MILES"],
            "miles_per_gallon": config["VEHICLE_MPG"],
            "stations_considered": len(on_route),
            "stops": stops,
        },
        # Encoded polyline (precision 5, the Google/OSRM format) of the route.
        "geometry": {
            "format": "polyline5",
            "points": len(route.points),
            "polyline": route.polyline,
        },
    }
    return plan, route.api_calls


def _thin(stations: list[RouteStation], bucket_miles: float) -> list[RouteStation]:
    """Keep only the cheapest station in each ``bucket_miles`` stretch of road.

    Stations are located by city, so a town's truck stops share one mile
    marker and only the cheapest can ever be worth a stop. Thinning nearby
    towns the same way bounds the work the optimiser has to do.
    """
    best: dict[int, RouteStation] = {}
    for station in stations:
        bucket = int(station.mile // bucket_miles)
        current = best.get(bucket)
        if current is None or (station.price, station.off_route_miles) < (
            current.price,
            current.off_route_miles,
        ):
            best[bucket] = station
    return [best[bucket] for bucket in sorted(best)]
