# Fuel Route Planner

A Django API that takes a start and a finish location in the USA and returns the driving
route, the cheapest places to refuel along it, how much to buy at each, and the total fuel
cost. The vehicle has a 500-mile range and does 10 miles per gallon.

![Route from Chicago to Miami with four fuel stops](docs/map.jpg)

- **Django 6.1.4** (latest stable) with Django REST Framework, Python 3.12+
- **One external API call per request**: a single OSRM routing request. Repeat requests make none.
- **About 40 ms of server-side work** for a coast-to-coast route; the rest is the routing call.

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py import_fuel_stations   # loads data/fuel-prices-for-be-assessment.csv
python manage.py runserver
```

Then open <http://127.0.0.1:8000/> for the map, or call the API:

```bash
curl -G http://127.0.0.1:8000/api/route/ \
  --data-urlencode "start=Chicago, IL" --data-urlencode "finish=Miami, FL"
```

No API keys or accounts are needed. A Postman collection is in
[docs/postman_collection.json](docs/postman_collection.json).

## API

### `GET /api/route/?start=...&finish=...`

`POST /api/route/` with a JSON body `{"start": "...", "finish": "..."}` is equivalent.

Each location can be:

| Form | Example | Geocoding API calls |
| --- | --- | --- |
| City and state | `Chicago, IL`, `chicago il`, `Chicago, Illinois, USA` | 0 (bundled gazetteer) |
| Coordinates | `41.8781,-87.6298` | 0 |
| Anything else | `Statue of Liberty`, a street address | 1 (Nominatim, cached for a week) |

Response (stops and polyline shortened):

```json
{
  "start": {"query": "Chicago, IL", "name": "Chicago, IL", "lat": 41.83705, "lon": -87.68494, "source": "gazetteer"},
  "finish": {"query": "Miami, FL", "name": "Miami, FL", "lat": 25.77516, "lon": -80.20861, "source": "gazetteer"},
  "route": {"distance_miles": 1344.4, "duration_hours": 25.35},
  "fuel": {
    "total_cost": 394.2,
    "total_gallons": 134.44,
    "average_price_per_gallon": 2.932,
    "stop_count": 4,
    "vehicle_range_miles": 500.0,
    "miles_per_gallon": 10.0,
    "stations_considered": 220,
    "stops": [
      {
        "order": 1,
        "station": {
          "opis_id": 72577, "name": "QUIKTRIP #7205", "address": "I-80, EXIT 161",
          "city": "Lansing", "state": "IL", "lat": 41.565, "lon": -87.546
        },
        "mile_marker": 21.0,
        "distance_from_route_miles": 4.7,
        "price_per_gallon": 3.169,
        "gallons": 29.6,
        "cost": 93.8
      }
    ]
  },
  "geometry": {"format": "polyline5", "points": 16812, "polyline": "shj~Fp}dvOh@I~AU..."},
  "meta": {"routing_api_calls": 1, "geocoding_api_calls": 0, "cache_hit": false, "processing_ms": 182.4},
  "map_url": "http://127.0.0.1:8000/?start=Chicago%2C+IL&finish=Miami%2C+FL"
}
```

- `fuel.total_cost` is the total money spent on fuel, in USD.
- `geometry.polyline` is the route as an encoded polyline (precision 5, the Google/OSRM format).
- `map_url` opens the same trip on an interactive map.
- `meta` reports how many external calls this request actually made.

Errors use one shape, `{"error": {"code": "...", "message": "..."}}`:

| Status | When |
| --- | --- |
| 400 | A parameter is missing, or a location is unknown or outside the USA |
| 422 | No drivable route, or no sequence of stations can cover it within range |
| 502 | The routing or geocoding service is unreachable |

### `GET /`

A Leaflet map that calls the API and draws the route and the numbered fuel stops.
`/?start=...&finish=...` loads a trip directly.

## How it works

1. **Resolve the two locations.** `City, ST` is looked up in a bundled US Census gazetteer and
   coordinates are used as given, so most requests need no geocoding call.
2. **Fetch the route once.** One OSRM request returns the distance, the duration and the full
   geometry. A second public OSRM server is used only if the first is down.
3. **Find the stations on the route.** All 6,620 stations sit in memory as numpy arrays. The
   route is resampled every half mile into a KD-tree, and one query finds every station within
   5 miles of the route and its mile marker. The database is not touched during a request.
4. **Choose the stops.** A dynamic programme picks where to buy and how much (details below).
5. **Cache the result** for six hours, keyed on the two coordinates.

### External API calls per request

| Case | Routing | Geocoding |
| --- | --- | --- |
| `City, ST` or coordinates (typical) | 1 | 0 |
| A free-text address at one or both ends | 1 | 1 or 2 |
| Same trip requested again | 0 | 0 |

### Speed

Measured on a laptop against the public OSRM demo server:

| Request | Time |
| --- | --- |
| New trip, coast to coast (2,800 to 3,300 miles) | 0.2 to 0.4 s, almost all of it the OSRM call |
| Server-side work in that request (decode, match, optimise) | about 40 ms |
| Same trip again (cache hit) | under 15 ms |
| First request after the server starts | about 0.8 s (new TLS connection to OSRM) |

### Choosing the fuel stops

The textbook greedy for this problem (buy just enough to reach the next cheaper station,
otherwise fill up) gives the true minimum fuel cost, but the plan is impractical. For
Seattle to Miami it makes 21 stops, some for less than half a gallon, to save $7.86 over a
9-stop plan.

So each stop also carries a small fixed penalty (`STOP_PENALTY_USD`, default $5) that stands
for the time lost. It affects only which stops are chosen and is never added to the reported
cost. Setting it to 0 gives the pure minimum fuel cost.

With a fixed cost per stop the greedy no longer works, so
[planner/services/optimizer.py](planner/services/optimizer.py) uses a dynamic programme. It
relies on a known property of optimal plans: between two consecutive stops you either buy just
enough to arrive at the next one empty (when it is no more expensive) or leave with a full tank
(when it is more expensive). The fuel level on arrival at a station is therefore either zero or
"full tank minus the distance since the last fill-up", which keeps the state space small. A
coast-to-coast route solves in about 3 ms.

The optimiser is checked against a brute-force oracle that tries every subset of stops and
solves a linear programme for each.

## Assumptions

- **The tank starts empty.** The first fill-up is at a station in the first 25 miles of the
  route, and the fuel burned getting there is billed at that station's price. Every gallon
  burned is therefore paid for, and total gallons always equals trip miles / 10. If no station
  is that close, the nearest station to the start is used instead.
- **The tank may arrive empty.** No reserve is kept at the destination.
- **Stations are located by city.** The price file has no coordinates and its addresses are
  highway exits (`I-44, EXIT 283 & US-69`), which geocoders cannot place reliably. Each station
  is put at its city's coordinates. A station counts as on the route when that point is within
  5 miles of it, and the detour to reach it is not costed.
- **Duplicate rows are averaged.** The file has 8,151 rows but 6,626 distinct US truck stops,
  because a stop appears once per price observation. Their prices are averaged.
- **Canadian rows are dropped** (620 rows), since both ends of the trip are in the USA.
- **Six stations are skipped** because their five cities could not be located. The import
  command lists them.

All the numbers above are settings in `FUEL_PLANNER` in
[config/settings.py](config/settings.py).

## Where the station coordinates come from

Geocoding 3,800 cities through an API on every import would be slow and would break the
"don't call the API too much" requirement, so it is done offline:

- [data/us_places.csv](data/us_places.csv) is built from the public-domain US Census Gazetteer
  by [scripts/build_gazetteer.py](scripts/build_gazetteer.py). It resolves 96.5% of the cities.
- [data/city_overrides.csv](data/city_overrides.csv) holds 129 unincorporated communities the
  Census does not list. They were geocoded once with Nominatim by
  [scripts/geocode_missing_cities.py](scripts/geocode_missing_cities.py).

Both files are committed, so importing stations and serving requests never geocodes a station.

## Tests

```bash
python manage.py test
```

49 tests, about 3 seconds, no network access. They cover the optimiser (including the
brute-force comparison on random instances), geometry, the gazetteer, geocoding and routing
clients with mocked HTTP, the import command, and the API end to end.

## Project layout

```
config/                     Django project (settings, urls, wsgi)
planner/
  models.py                 FuelStation
  views.py, serializers.py  API endpoint and map page
  management/commands/      import_fuel_stations
  services/
    geocoding.py            start/finish text -> coordinates
    places.py               offline gazetteer lookup
    routing.py              OSRM client
    stations.py             in-memory station index and route matching
    optimizer.py            fuel stop optimisation (pure Python)
    planner.py              ties the steps together, caching
    geo.py                  haversine, polyline decoding
  templates/planner/map.html
  tests/
data/                       fuel prices, gazetteer, city overrides
scripts/                    one-off data preparation
```

## Limitations and next steps

- **City-level station positions.** A truck stop on the far side of a large city can be
  several miles from where it is placed. Matching the exit numbers in the address field to
  OpenStreetMap motorway junctions would place most stations exactly.
- **Detours are free.** A station 5 miles off the route costs the same as one on it. The
  optimiser could add the detour fuel to each station's effective price.
- **The cache is per process.** Point `CACHES` at Redis when running more than one worker.
- **Public demo servers.** The OSRM and Nominatim servers are free and rate limited. For real
  traffic, set `OSRM_BASE_URLS` and `NOMINATIM_URL` to self-hosted instances.
- **"In the USA" for raw coordinates is a bounding-box check**, so a point just across the
  border passes. Named places are checked properly.

## Credits

Routing by [OSRM](https://project-osrm.org/) and geocoding by
[Nominatim](https://nominatim.org/), both on © OpenStreetMap contributors data (ODbL). Place
coordinates from the US Census Bureau Gazetteer files. Map tiles © OpenStreetMap contributors.
