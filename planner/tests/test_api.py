import io
import tempfile
from decimal import Decimal
from unittest import mock

import numpy as np
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from planner.models import FuelStation
from planner.services.geo import cumulative_miles
from planner.services.routing import NoRouteFound, Route, RoutingError
from planner.services.stations import StationIndex, reset_station_index

START, FINISH = "40.0,-100.0", "40.0,-85.0"  # due east along the 40th parallel, ~795 miles


def straight_route(*_args, **_kwargs) -> Route:
    points = np.column_stack((np.full(301, 40.0), np.linspace(-100.0, -85.0, 301)))
    return Route(
        distance_miles=float(cumulative_miles(points)[-1]),
        duration_seconds=12 * 3600.0,
        polyline="encoded-polyline",
        points=points,
        api_calls=1,
    )


def make_station(opis_id, lon, price, lat=40.0, name=None):
    return FuelStation.objects.create(
        opis_id=opis_id,
        name=name or f"Station {opis_id}",
        address="I-70, EXIT 1",
        city=f"Town {opis_id}",
        state="KS",
        price=Decimal(str(price)),
        latitude=lat,
        longitude=lon,
    )


class RoutePlanApiTests(TestCase):
    def setUp(self):
        cache.clear()
        reset_station_index()
        self.addCleanup(reset_station_index)
        self.client = APIClient()
        make_station(1, -99.9, 3.50)  # ~5 miles in: the only option for the first fill-up
        make_station(2, -96.0, 2.90)  # ~212 miles: cheap
        make_station(3, -92.0, 3.80)  # ~423 miles: expensive
        make_station(4, -89.0, 3.10)  # ~582 miles: moderate
        make_station(5, -95.0, 1.00, lat=41.0)  # dirt cheap but ~69 miles off the route
        patcher = mock.patch("planner.services.routing.fetch_route", side_effect=straight_route)
        self.fetch_route = patcher.start()
        self.addCleanup(patcher.stop)

    def plan(self, **params):
        return self.client.get("/api/route/", {"start": START, "finish": FINISH, **params})

    def test_returns_route_stops_cost_and_map(self):
        response = self.plan()
        self.assertEqual(response.status_code, 200)
        body = response.json()

        self.assertAlmostEqual(body["route"]["distance_miles"], 794.6, delta=1.0)
        self.assertEqual(body["route"]["duration_hours"], 12.0)
        self.assertEqual(body["geometry"]["polyline"], "encoded-polyline")
        self.assertIn("/?start=40.0%2C-100.0&finish=40.0%2C-85.0", body["map_url"])

        fuel = body["fuel"]
        # 10 mpg: every mile of the trip is paid for.
        self.assertAlmostEqual(
            fuel["total_gallons"], body["route"]["distance_miles"] / 10, delta=0.02
        )
        self.assertEqual([stop["station"]["opis_id"] for stop in fuel["stops"]], [1, 2, 4])
        self.assertEqual([stop["order"] for stop in fuel["stops"]], [1, 2, 3])
        self.assertAlmostEqual(
            fuel["total_cost"], sum(stop["cost"] for stop in fuel["stops"]), delta=0.02
        )
        self.assertEqual(fuel["stations_considered"], 4)  # the off-route bargain is ignored

        first, second, third = fuel["stops"]
        self.assertAlmostEqual(
            first["gallons"], 21.19, delta=0.1
        )  # just enough to reach the cheap one
        self.assertAlmostEqual(second["gallons"], 50.0, delta=0.01)  # fill up where it is cheapest
        self.assertAlmostEqual(second["cost"], 145.0, delta=0.05)
        self.assertLess(third["gallons"], 10)  # top up only what is still missing

    def test_makes_exactly_one_routing_call_and_none_when_cached(self):
        first = self.plan().json()["meta"]
        self.assertEqual(
            (first["routing_api_calls"], first["geocoding_api_calls"], first["cache_hit"]),
            (1, 0, False),
        )
        second = self.plan().json()["meta"]
        self.assertEqual((second["routing_api_calls"], second["cache_hit"]), (0, True))
        self.fetch_route.assert_called_once()

    def test_post_json_is_equivalent_to_get(self):
        response = self.client.post(
            "/api/route/", {"start": START, "finish": FINISH}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["fuel"], self.plan().json()["fuel"])

    def test_missing_parameters_are_a_validation_error(self):
        response = self.client.get("/api/route/", {"start": START})
        self.assertEqual(response.status_code, 400)
        self.assertIn("finish", response.json())

    def test_location_outside_the_usa_is_rejected(self):
        response = self.plan(finish="48.8566,2.3522")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "invalid_location")
        self.fetch_route.assert_not_called()

    def test_identical_start_and_finish_is_rejected(self):
        response = self.plan(finish=START)
        self.assertEqual(response.status_code, 422)

    def test_no_drivable_route_is_unprocessable(self):
        self.fetch_route.side_effect = NoRouteFound("No drivable route was found.")
        response = self.plan()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "no_plan")

    def test_routing_outage_is_a_bad_gateway(self):
        self.fetch_route.side_effect = RoutingError("The routing service is unavailable.")
        self.assertEqual(self.plan().status_code, 502)

    def test_gap_longer_than_the_range_is_unprocessable(self):
        FuelStation.objects.filter(opis_id__in=[2, 3, 4]).delete()
        response = self.plan()
        self.assertEqual(response.status_code, 422)
        self.assertIn("range", response.json()["error"]["message"])

    def test_fills_up_at_the_nearest_station_when_none_is_on_the_first_miles(self):
        FuelStation.objects.filter(opis_id=1).delete()
        make_station(6, -100.3, 3.30)  # behind the start, ~16 miles away
        body = self.plan().json()
        first = body["fuel"]["stops"][0]
        self.assertEqual(first["station"]["opis_id"], 6)
        self.assertEqual(first["mile_marker"], 0.0)
        self.assertAlmostEqual(first["distance_from_route_miles"], 15.9, delta=0.5)

    def test_first_stop_may_be_further_along_when_it_is_the_closest_station(self):
        FuelStation.objects.filter(opis_id=1).delete()
        make_station(7, -98.5, 3.30)  # on the route, ~79 miles in
        first = self.plan().json()["fuel"]["stops"][0]
        self.assertEqual(first["station"]["opis_id"], 7)
        self.assertAlmostEqual(first["mile_marker"], 79.4, delta=0.6)
        self.assertLess(first["distance_from_route_miles"], 0.3)

    def test_no_station_anywhere_near_the_start_is_unprocessable(self):
        FuelStation.objects.filter(opis_id=1).delete()  # next one is ~212 miles away
        response = self.plan()
        self.assertEqual(response.status_code, 422)
        self.assertIn("start", response.json()["error"]["message"])

    def test_map_page_renders(self):
        response = self.client.get("/", {"start": START, "finish": FINISH})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "/api/route/")


class StationIndexTests(TestCase):
    def test_along_route_orders_stations_by_mile_and_respects_the_corridor(self):
        make_station(1, -96.0, 3.0)
        make_station(2, -99.0, 3.2)
        make_station(3, -97.0, 2.5, lat=40.05)  # ~3.5 miles north of the line
        make_station(4, -97.0, 2.0, lat=40.5)  # ~35 miles north
        route = straight_route()
        index = StationIndex.from_database()
        matches = index.along_route(
            route.points, cumulative_miles(route.points), corridor_miles=5.0
        )
        self.assertEqual([index.records[m.row]["opis_id"] for m in matches], [2, 3, 1])
        self.assertAlmostEqual(matches[0].mile, 52.9, delta=0.6)
        self.assertAlmostEqual(matches[1].off_route_miles, 3.45, delta=0.2)


class ImportFuelStationsTests(TestCase):
    CSV = (
        "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"
        '7,WOODSHED OF BIG CABIN,"I-44, EXIT 283 & US-69",Big Cabin,OK,307,3.00\n'
        '7,WOODSHED OF BIG CABIN,"I-44, EXIT 283 & US-69",Big Cabin,OK,307,3.20\n'
        "128,THE EFFINGHAM CHROME SHOP,I-57,Effingham                  ,IL,510,3.399\n"
        "900,NORTHERN STOP,HWY 1,Calgary,AB,1,4.50\n"
        "901,GHOST STOP,HWY 2,Nowhere At All,TX,1,3.10\n"
    )

    def test_import_deduplicates_geocodes_and_skips_what_it_cannot_place(self):
        make_station(999, -100.0, 9.99)  # stale row that a re-import must replace
        with tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, encoding="utf-8"
        ) as handle:
            handle.write(self.CSV)
        output = io.StringIO()
        call_command("import_fuel_stations", csv=handle.name, stdout=output)

        self.assertEqual(set(FuelStation.objects.values_list("opis_id", flat=True)), {7, 128})
        big_cabin = FuelStation.objects.get(opis_id=7)
        self.assertEqual(big_cabin.price, Decimal("3.1000"))  # average of the two observations
        self.assertAlmostEqual(big_cabin.latitude, 36.54, delta=0.05)
        self.assertEqual(FuelStation.objects.get(opis_id=128).city, "Effingham")
        self.assertIn("Imported 2 fuel stations", output.getvalue())
        self.assertIn("outside the USA", output.getvalue())
        self.assertIn("Nowhere At All, TX", output.getvalue())
