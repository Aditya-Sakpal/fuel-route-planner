import numpy as np
from django.test import SimpleTestCase

from planner.services.geo import (
    chord_to_miles,
    cumulative_miles,
    decode_polyline,
    haversine_miles,
    miles_to_chord,
    to_unit_vectors,
)
from planner.services.places import (
    gazetteer_aliases,
    get_gazetteer,
    normalize_place_name,
    parse_state,
    strip_descriptor,
)


class GeometryTests(SimpleTestCase):
    def test_decode_polyline_matches_the_reference_example(self):
        # Example from Google's encoded polyline algorithm documentation.
        points = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
        np.testing.assert_allclose(points, [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]])

    def test_decode_polyline_rejects_truncated_input(self):
        with self.assertRaises(ValueError):
            decode_polyline("_p~iF")

    def test_haversine_new_york_to_los_angeles(self):
        self.assertAlmostEqual(
            haversine_miles(40.7128, -74.0060, 34.0522, -118.2437), 2446, delta=5
        )

    def test_cumulative_miles_adds_up_segment_lengths(self):
        points = np.array([[40.0, -100.0], [40.0, -99.0], [41.0, -99.0]])
        miles = cumulative_miles(points)
        self.assertEqual(miles[0], 0.0)
        self.assertAlmostEqual(miles[1], 52.9, delta=0.2)  # one degree of longitude at 40N
        self.assertAlmostEqual(miles[2] - miles[1], 69.1, delta=0.2)  # one degree of latitude

    def test_chord_distance_round_trips_to_miles(self):
        a, b = to_unit_vectors([40.0, 40.0], [-100.0, -99.0])
        chord = float(np.linalg.norm(a - b))
        self.assertAlmostEqual(float(chord_to_miles(chord)), 52.9, delta=0.2)
        self.assertAlmostEqual(float(chord_to_miles(miles_to_chord(5.0))), 5.0, places=6)


class PlaceNameTests(SimpleTestCase):
    def test_normalize_expands_abbreviations_and_drops_punctuation(self):
        self.assertEqual(normalize_place_name("St. Louis"), "saint louis")
        self.assertEqual(normalize_place_name("  Ft Worth "), "fort worth")
        self.assertEqual(normalize_place_name("Coeur d'Alene"), "coeur dalene")
        self.assertEqual(normalize_place_name("Winston-Salem"), "winston salem")

    def test_strip_descriptor_only_removes_the_census_suffix(self):
        self.assertEqual(strip_descriptor("Big Cabin town"), "Big Cabin")
        self.assertEqual(strip_descriptor("Oklahoma City city"), "Oklahoma City")
        self.assertEqual(strip_descriptor("Carson City"), "Carson City")
        self.assertEqual(strip_descriptor("Indianapolis city (balance)"), "Indianapolis")

    def test_aliases_for_consolidated_and_renamed_places(self):
        self.assertEqual(
            dict(gazetteer_aliases("Nashville-Davidson metropolitan government (balance)")),
            {"nashville davidson": "Nashville-Davidson", "nashville": "Nashville"},
        )
        self.assertIn("ventura", dict(gazetteer_aliases("San Buenaventura (Ventura) city")))
        self.assertIn("boise", dict(gazetteer_aliases("Boise City city")))
        self.assertEqual(gazetteer_aliases("Urban Honolulu CDP")[0], ("honolulu", "Honolulu"))

    def test_parse_state_accepts_codes_and_names(self):
        self.assertEqual(parse_state("tx"), "TX")
        self.assertEqual(parse_state("New York"), "NY")
        self.assertEqual(parse_state("D.C."), "DC")
        self.assertIsNone(parse_state("Ontario"))


class GazetteerTests(SimpleTestCase):
    """Runs against the gazetteer file shipped in ``data/``."""

    def test_finds_major_cities(self):
        gazetteer = get_gazetteer()
        expected = {
            ("New York", "NY"): (40.7, -74.0),
            ("Los Angeles", "CA"): (34.0, -118.4),
            ("St. Louis", "MO"): (38.6, -90.2),
            ("Nashville", "TN"): (36.2, -86.8),
            ("Oklahoma City", "OK"): (35.5, -97.5),
        }
        for (city, state), (lat, lon) in expected.items():
            place = gazetteer.lookup(city, state)
            self.assertIsNotNone(place, f"{city}, {state}")
            self.assertAlmostEqual(place.lat, lat, delta=0.2)
            self.assertAlmostEqual(place.lon, lon, delta=0.2)

    def test_tolerates_spacing_differences_and_uses_overrides(self):
        gazetteer = get_gazetteer()
        self.assertIsNotNone(gazetteer.lookup("Mc Calla", "AL"))  # listed as McCalla
        self.assertIsNotNone(gazetteer.lookup("Breezewood", "PA"))  # from city_overrides.csv
        self.assertIsNone(gazetteer.lookup("Nowhere At All", "TX"))
