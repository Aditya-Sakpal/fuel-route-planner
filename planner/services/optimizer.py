"""Choose where to buy fuel, and how much, to minimise the cost of a trip.

This module is pure Python with no Django or network dependencies so it can be
tested exhaustively on its own.

Model
-----
* Stations sit at mile markers along the route and sell fuel at a fixed price.
* The tank holds ``range_miles`` worth of fuel and consumption is uniform.
* The trip starts with an empty tank: the first fill-up must be one of the
  stations in the first ``start_window_miles``, and the fuel burned getting to
  it is billed at that station's price. Every gallon burned on the trip is
  therefore paid for, so ``total gallons == trip miles / mpg`` exactly.
* The tank may arrive at the destination empty.
* Each stop additionally costs ``stop_penalty`` (the value of the time lost).
  The penalty only steers the choice of stops; it is never reported as fuel
  spend. With a penalty of zero the result is the pure minimum fuel cost.

Algorithm
---------
For any two consecutive stops ``i -> j`` in an optimal plan (Khuller, Malekian
& Mestre, "To Fill or Not to Fill"):

* if ``j`` is cheaper (or equal), buy just enough at ``i`` to reach ``j`` empty;
* if ``j`` is more expensive, leave ``i`` with a full tank.

So the fuel on arrival at a stop is either zero or ``range - distance from the
stop where we last filled up``. That gives a small dynamic programme over
stations in route order: ``empty[j]`` is the cheapest way to arrive at ``j``
with an empty tank and ``full[i]`` the cheapest way to leave ``i`` full. A
prefix minimum over the possible arrival fuel levels keeps it at
``O(n * w)`` for ``n`` stations with ``w`` of them inside one tank range,
which is a few milliseconds for a coast-to-coast route.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass

INFINITY = float("inf")
_EPSILON = 1e-9


class NoFeasiblePlan(Exception):
    """Raised when the trip cannot be completed with the stations available."""


@dataclass(frozen=True, slots=True)
class FuelPurchase:
    index: int  # position of the station in the ``miles`` / ``prices`` inputs
    mile: float
    price: float  # USD per gallon
    gallons: float
    cost: float  # USD


def _cheapest_arrival(fuel_levels, prefix, prefix_arg, distance: float):
    """Best arrival that still has to buy fuel to cover ``distance``.

    Arrivals carrying more fuel than ``distance`` are excluded: they would not
    need to stop here at all.
    """
    k = bisect_right(fuel_levels, distance + _EPSILON) - 1
    return (prefix[k], prefix_arg[k]) if k >= 0 else (INFINITY, None)


def plan_fuel_stops(
    miles: list[float],
    prices: list[float],
    total_miles: float,
    *,
    range_miles: float,
    mpg: float,
    start_window_miles: float,
    stop_penalty: float = 0.0,
) -> list[FuelPurchase]:
    """Return the purchases, in route order, of the cheapest feasible plan.

    ``miles[i]`` is the mile marker of station ``i`` (0 <= mile <= total_miles)
    and ``prices[i]`` its price per gallon.
    """
    if len(miles) != len(prices):
        raise ValueError("miles and prices must have the same length")
    if total_miles <= 0:
        return []
    order = sorted(range(len(miles)), key=lambda k: (miles[k], prices[k]))
    x = [float(miles[k]) for k in order]
    c = [float(prices[k]) / mpg for k in order]  # USD per mile driven
    n = len(order)
    if n == 0 or x[0] > start_window_miles + _EPSILON:
        raise NoFeasiblePlan("There is no fuel station close enough to the start of the route.")

    empty = [INFINITY] * n  # cost to arrive at i with an empty tank (incl. its stop penalty)
    full = [INFINITY] * n  # cost to leave i with a full tank
    # Back-pointers. An "arrival" at station i is described by the station we
    # last filled up at (None when we arrive empty).
    empty_from: list[tuple[int, int | None] | None] = [None] * n
    full_arrival: list[int | None] = [None] * n
    best_total, best_last = INFINITY, None  # (station, arrival) of the final stop

    for i in range(n):
        if x[i] <= start_window_miles + _EPSILON:
            # First stop of the trip: pay for the fuel burned getting here.
            first_stop_cost = c[i] * x[i] + stop_penalty
            if first_stop_cost < empty[i]:
                empty[i], empty_from[i] = first_stop_cost, None

        # Every way of arriving at i: (fuel on arrival, cost so far, filled-up-at).
        arrivals: list[tuple[float, float, int | None]] = []
        if empty[i] < INFINITY:
            arrivals.append((0.0, empty[i], None))
        h = i - 1
        while h >= 0 and x[i] - x[h] <= range_miles + _EPSILON:
            if c[h] < c[i] and full[h] < INFINITY:
                arrivals.append((range_miles - (x[i] - x[h]), full[h] + stop_penalty, h))
            h -= 1
        if not arrivals:
            continue
        arrivals.sort(key=lambda arrival: arrival[0])

        # prefix[k]: cheapest "cost so far minus the value of fuel in the tank"
        # among arrivals with no more fuel than arrivals[k]. Buying up to a
        # target level T at station i then costs prefix + c[i] * T.
        fuel_levels, prefix, prefix_arg = [], [], []
        running, running_arg = INFINITY, None
        for fuel, cost, source in arrivals:
            value = cost - c[i] * fuel
            if value < running:
                running, running_arg = value, source
            fuel_levels.append(fuel)
            prefix.append(running)
            prefix_arg.append(running_arg)

        # Leaving i with a full tank is possible from any arrival.
        full[i], full_arrival[i] = prefix[-1] + c[i] * range_miles, prefix_arg[-1]

        # Finish the trip from i, arriving at the destination empty.
        remaining = total_miles - x[i]
        if remaining <= range_miles + _EPSILON:
            value, source = _cheapest_arrival(fuel_levels, prefix, prefix_arg, remaining)
            if value + c[i] * remaining < best_total:
                best_total, best_last = value + c[i] * remaining, (i, source)

        # Drive to a station that is no more expensive, arriving empty.
        j = i + 1
        while j < n and x[j] - x[i] <= range_miles + _EPSILON:
            if c[j] <= c[i]:
                distance = x[j] - x[i]
                value, source = _cheapest_arrival(fuel_levels, prefix, prefix_arg, distance)
                candidate = value + c[i] * distance + stop_penalty
                if candidate < empty[j]:
                    empty[j], empty_from[j] = candidate, (i, source)
            j += 1

    if best_last is None:
        raise NoFeasiblePlan(
            "No sequence of fuel stops can cover this route within the vehicle's range."
        )

    # Walk the back-pointers to recover how many miles of fuel to buy where.
    bought = [0.0] * n
    station, arrival = best_last
    target = total_miles - x[station]  # fuel level to leave the station with
    while True:
        on_arrival = 0.0 if arrival is None else range_miles - (x[station] - x[arrival])
        bought[station] += target - on_arrival
        if arrival is not None:
            # We came here on a full tank bought at ``arrival``.
            station, arrival, target = arrival, full_arrival[arrival], range_miles
            continue
        previous = empty_from[station]
        if previous is None:
            bought[station] += x[station]  # fuel burned before the first stop
            break
        target = x[station] - x[previous[0]]
        station, arrival = previous

    purchases = []
    for i in range(n):
        if bought[i] > 1e-6:
            gallons = bought[i] / mpg
            purchases.append(
                FuelPurchase(
                    index=order[i],
                    mile=x[i],
                    price=float(prices[order[i]]),
                    gallons=gallons,
                    cost=gallons * float(prices[order[i]]),
                )
            )
    return purchases
