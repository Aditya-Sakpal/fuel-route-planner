import itertools
import random

import numpy as np
from django.test import SimpleTestCase
from scipy.optimize import linprog

from planner.services.optimizer import NoFeasiblePlan, plan_fuel_stops

RANGE, MPG, WINDOW = 500.0, 10.0, 25.0


def plan(miles, prices, total, **overrides):
    options = {"range_miles": RANGE, "mpg": MPG, "start_window_miles": WINDOW, "stop_penalty": 0.0}
    options.update(overrides)
    return plan_fuel_stops(miles, prices, total, **options)


def assert_feasible(test, purchases, total, *, range_miles=RANGE, mpg=MPG, window=WINDOW):
    """Drive the plan and check the tank never overflows or runs dry."""
    test.assertTrue(purchases)
    test.assertLessEqual(purchases[0].mile, window + 1e-6)
    test.assertEqual([p.mile for p in purchases], sorted(p.mile for p in purchases))
    position, fuel = purchases[0].mile, -purchases[0].mile  # reserve burned before the first stop
    for purchase in purchases:
        fuel -= purchase.mile - position
        position = purchase.mile
        if purchase is not purchases[0]:
            test.assertGreaterEqual(fuel, -1e-6, "ran out of fuel before a stop")
        test.assertGreater(purchase.gallons, 0)
        fuel += purchase.gallons * mpg
        test.assertLessEqual(fuel, range_miles + 1e-6, "tank overfilled")
        test.assertAlmostEqual(purchase.cost, purchase.gallons * purchase.price, places=6)
    test.assertAlmostEqual(
        fuel - (total - position), 0, places=6, msg="should arrive exactly empty"
    )
    test.assertAlmostEqual(sum(p.gallons for p in purchases), total / mpg, places=6)


def brute_force_optimum(miles, prices, total, *, range_miles, mpg, window, penalty):
    """Independent oracle: try every subset of stops, solving a small LP for each."""
    stations = sorted(zip(miles, prices, strict=True))
    best = float("inf")
    for size in range(1, len(stations) + 1):
        for stops in itertools.combinations(stations, size):
            x = [mile for mile, _ in stops]
            if x[0] > window:
                continue
            cost_per_mile = [price / mpg for _, price in stops]
            a_ub, b_ub = [], []
            for k in range(size):
                # Tank after buying at stop k must not exceed capacity.
                a_ub.append([1.0] * (k + 1) + [0.0] * (size - k - 1))
                b_ub.append(range_miles + (x[k] - x[0]))
                # Must reach the next stop (or the destination).
                target = x[k + 1] if k + 1 < size else total
                a_ub.append([-1.0] * (k + 1) + [0.0] * (size - k - 1))
                b_ub.append(-(target - x[0]))
            result = linprog(
                cost_per_mile, A_ub=np.array(a_ub), b_ub=np.array(b_ub), bounds=(0, None)
            )
            if result.status == 0:
                best = min(best, result.fun + cost_per_mile[0] * x[0] + penalty * size)
    return best


class FuelPlanBasicsTests(SimpleTestCase):
    def test_single_station_buys_exactly_the_fuel_the_trip_burns(self):
        purchases = plan([5.0], [3.0], 200.0)
        self.assertEqual(len(purchases), 1)
        self.assertAlmostEqual(purchases[0].gallons, 20.0)
        self.assertAlmostEqual(purchases[0].cost, 60.0)
        assert_feasible(self, purchases, 200.0)

    def test_buys_just_enough_to_reach_a_cheaper_station(self):
        purchases = plan([0.0, 100.0], [4.0, 3.0], 300.0)
        self.assertEqual([round(p.gallons, 6) for p in purchases], [10.0, 20.0])
        assert_feasible(self, purchases, 300.0)

    def test_fills_up_before_a_more_expensive_stretch(self):
        purchases = plan([0.0, 400.0], [3.0, 4.0], 700.0)
        # Full tank at the cheap station, then only the missing 200 miles.
        self.assertEqual([round(p.gallons, 6) for p in purchases], [50.0, 20.0])
        assert_feasible(self, purchases, 700.0)

    def test_skips_expensive_stations_it_does_not_need(self):
        purchases = plan([0.0, 100.0, 200.0, 450.0], [3.0, 5.0, 5.0, 2.5], 800.0)
        self.assertEqual([p.index for p in purchases], [0, 3])
        assert_feasible(self, purchases, 800.0)

    def test_result_refers_to_the_original_station_positions(self):
        purchases = plan([450.0, 0.0], [2.5, 3.0], 800.0)  # unsorted input
        self.assertEqual([p.index for p in purchases], [1, 0])

    def test_zero_length_trip_needs_no_fuel(self):
        self.assertEqual(plan([0.0], [3.0], 0.0), [])

    def test_gap_longer_than_the_range_is_infeasible(self):
        with self.assertRaises(NoFeasiblePlan):
            plan([0.0, 600.0], [3.0, 3.0], 900.0)

    def test_destination_out_of_reach_of_the_last_station_is_infeasible(self):
        with self.assertRaises(NoFeasiblePlan):
            plan([0.0], [3.0], 501.0)

    def test_no_station_near_the_start_is_infeasible(self):
        with self.assertRaises(NoFeasiblePlan):
            plan([100.0], [3.0], 300.0)
        with self.assertRaises(NoFeasiblePlan):
            plan([], [], 300.0)

    def test_stop_penalty_trades_a_little_fuel_cost_for_fewer_stops(self):
        # Prices fall slowly along the road: with no penalty the cheapest plan
        # hops from station to station buying two gallons at a time.
        miles = [20.0 * k for k in range(20)]
        prices = [4.0 - 0.01 * k for k in range(20)]
        greedy = plan(miles, prices, 400.0, stop_penalty=0.0)
        practical = plan(miles, prices, 400.0, stop_penalty=5.0)
        self.assertGreater(len(greedy), 15)
        self.assertLess(len(practical), 5)
        self.assertLess(sum(p.cost for p in greedy), sum(p.cost for p in practical))
        assert_feasible(self, greedy, 400.0)
        assert_feasible(self, practical, 400.0)


class FuelPlanOptimalityTests(SimpleTestCase):
    def test_matches_brute_force_on_random_instances(self):
        rng = random.Random(20261231)
        feasible = infeasible = 0
        for _ in range(70):
            count = rng.randint(1, 6)
            range_miles = rng.choice([200.0, 350.0, 500.0])
            total = rng.uniform(40.0, range_miles * 3.2)
            penalty = rng.choice([0.0, 0.0, 5.0, 25.0])
            miles = [round(rng.uniform(0.0, WINDOW), 1)]
            miles += [round(rng.uniform(0.0, total), 1) for _ in range(count - 1)]
            # Few distinct prices so that ties are exercised too.
            prices = [rng.choice([2.799, 2.999, 3.199, 3.499, 3.899]) for _ in range(count)]
            expected = brute_force_optimum(
                miles,
                prices,
                total,
                range_miles=range_miles,
                mpg=MPG,
                window=WINDOW,
                penalty=penalty,
            )
            arguments = {"range_miles": range_miles, "stop_penalty": penalty}
            if expected == float("inf"):
                infeasible += 1
                with self.assertRaises(NoFeasiblePlan):
                    plan(miles, prices, total, **arguments)
                continue
            feasible += 1
            purchases = plan(miles, prices, total, **arguments)
            assert_feasible(self, purchases, total, range_miles=range_miles)
            objective = sum(p.cost for p in purchases) + penalty * len(purchases)
            self.assertAlmostEqual(objective, expected, places=4, msg=f"{miles} {prices} {total}")
        # Make sure the sample really covers both outcomes.
        self.assertGreater(feasible, 20)
        self.assertGreater(infeasible, 5)
