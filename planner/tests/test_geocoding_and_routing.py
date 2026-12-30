from unittest import mock

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from planner.services import geocoding, routing
from planner.services.geocoding import GeocodingUnavailable, LocationError, resolve_location


def fake_response(payload, status_code=200):
    response = mock.Mock(status_code=status_code)
    response.json.return_value = payload
    response.raise_for_status.side_effect = (
        requests.HTTPError(f"{status_code}") if status_code >= 400 else None
    )
    return response


class ResolveLocationTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_coordinates_are_used_directly(self):
        location, calls = resolve_location(" 41.8781, -87.6298 ")
        self.assertEqual(
            (location.lat, location.lon, location.source), (41.8781, -87.6298, "coordinates")
        )
        self.assertEqual(calls, 0)

    def test_coordinates_outside_the_usa_are_rejected(self):
        for text in ("51.5074,-0.1278", "19.4326,-99.1332", "-33.86,151.21"):
            with self.assertRaises(LocationError):
                resolve_location(text)

    def test_city_and_state_resolve_offline(self):
        with mock.patch.object(geocoding._session, "get") as http_get:
            for text in ("Dallas, TX", "dallas tx", "Dallas, Texas", "Dallas, TX 75201, USA"):
                location, calls = resolve_location(text)
                self.assertEqual(
                    (location.name, location.source, calls), ("Dallas, TX", "gazetteer", 0)
                )
                self.assertAlmostEqual(location.lat, 32.8, delta=0.2)
        http_get.assert_not_called()

    def test_other_text_falls_back_to_nominatim_once_then_caches(self):
        payload = [
            {
                "lat": "38.8977",
                "lon": "-77.0365",
                "display_name": "White House, Washington, DC",
                "address": {"country": "United States", "country_code": "us"},
            }
        ]
        with mock.patch.object(
            geocoding._session, "get", return_value=fake_response(payload)
        ) as http_get:
            location, calls = resolve_location("1600 Pennsylvania Avenue NW, Washington, DC")
            self.assertEqual((location.source, calls), ("nominatim", 1))
            self.assertAlmostEqual(location.lat, 38.8977)
            _, calls = resolve_location("1600 Pennsylvania Avenue NW, Washington, DC")
            self.assertEqual(calls, 0)
        http_get.assert_called_once()

    def test_place_in_another_country_is_rejected(self):
        payload = [
            {
                "lat": "43.6535",
                "lon": "-79.3839",
                "display_name": "Toronto, Ontario, Canada",
                "address": {"country": "Canada", "country_code": "ca"},
            }
        ]
        with mock.patch.object(geocoding._session, "get", return_value=fake_response(payload)):
            with self.assertRaisesMessage(LocationError, "Canada"):
                resolve_location("Toronto, ON")

    def test_unknown_place_is_a_location_error(self):
        with mock.patch.object(geocoding._session, "get", return_value=fake_response([])):
            with self.assertRaises(LocationError):
                resolve_location("zzzz not a real place")

    def test_geocoder_outage_is_reported_as_unavailable(self):
        with mock.patch.object(
            geocoding._session, "get", side_effect=requests.ConnectionError("down")
        ):
            with self.assertRaises(GeocodingUnavailable):
                resolve_location("Some Landmark")

    def test_empty_input_is_rejected(self):
        with self.assertRaises(LocationError):
            resolve_location("   ")


OSRM_OK = {
    "code": "Ok",
    "routes": [
        {"distance": 160934.4, "duration": 7200.0, "geometry": "_p~iF~ps|U_ulLnnqC_mqNvxq`@"}
    ],
}
TWO_SERVERS = {"OSRM_BASE_URLS": ["https://primary.example", "https://backup.example"]}


class FetchRouteTests(SimpleTestCase):
    def settings_with(self, **overrides):
        from django.conf import settings

        return override_settings(FUEL_PLANNER={**settings.FUEL_PLANNER, **overrides})

    def test_one_request_returns_distance_duration_and_geometry(self):
        with (
            self.settings_with(**TWO_SERVERS),
            mock.patch.object(
                routing._session, "get", return_value=fake_response(OSRM_OK)
            ) as http_get,
        ):
            route = routing.fetch_route((40.0, -100.0), (41.0, -99.0))
        http_get.assert_called_once()
        url = http_get.call_args.args[0]
        # OSRM expects lon,lat order.
        self.assertTrue(
            url.endswith("/route/v1/driving/-100.000000,40.000000;-99.000000,41.000000")
        )
        self.assertAlmostEqual(route.distance_miles, 100.0, places=3)
        self.assertEqual(route.duration_seconds, 7200.0)
        self.assertEqual(route.points.shape, (3, 2))
        self.assertEqual(route.api_calls, 1)

    def test_falls_back_to_the_second_server_when_the_first_is_down(self):
        responses = [requests.ConnectionError("down"), fake_response(OSRM_OK)]
        with (
            self.settings_with(**TWO_SERVERS),
            mock.patch.object(routing._session, "get", side_effect=responses) as http_get,
        ):
            route = routing.fetch_route((40.0, -100.0), (41.0, -99.0))
        self.assertEqual(http_get.call_count, 2)
        self.assertEqual(route.api_calls, 2)

    def test_no_route_is_not_retried(self):
        response = fake_response(
            {"code": "NoRoute", "message": "Impossible route"}, status_code=400
        )
        with (
            self.settings_with(**TWO_SERVERS),
            mock.patch.object(routing._session, "get", return_value=response) as http_get,
        ):
            with self.assertRaises(routing.NoRouteFound):
                routing.fetch_route((40.0, -100.0), (21.3, -157.8))
        http_get.assert_called_once()

    def test_all_servers_failing_raises_routing_error(self):
        with (
            self.settings_with(**TWO_SERVERS),
            mock.patch.object(
                routing._session,
                "get",
                return_value=fake_response({"code": "TooBig"}, status_code=429),
            ),
        ):
            with self.assertRaises(routing.RoutingError):
                routing.fetch_route((40.0, -100.0), (41.0, -99.0))
