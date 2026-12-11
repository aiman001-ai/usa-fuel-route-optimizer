# USA Fuel Route Optimizer API

Django REST API that calculates driving routes between any two US locations and finds the cost-optimal refueling plan along the route for a vehicle with a 500-mile range (50-gallon tank) and 10 MPG fuel economy.

## Tech Stack

- Python 3.12+
- Django 6.1 and Django REST Framework
- SQLite with composite coordinate indexing (`latitude`, `longitude`)
- `scipy.spatial.KDTree` and NumPy for 3D spherical spatial corridor lookups
- `pgeocode` GeoNames US dataset and pre-geocoded station cache (`geocoded_stations.json`)
- OSRM Public Routing API (at most 1 external routing call per uncached trip)
- Leaflet.js + Esri World Street Map tiles for interactive route visualization

## Setup (3 Steps)

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Run database migrations and load the fuel station dataset (runs offline in ~1 second):
   ```bash
   python manage.py migrate && python manage.py load_fuel_stations
   ```
3. Start the development server:
   ```bash
   python manage.py runserver
   ```

`load_fuel_stations` reads `fuel-prices-for-be-assessment.csv`, filters out Canadian provinces and non-US entries, deduplicates by `OPIS Truckstop ID` keeping the lowest `Retail Price`, and loads coordinates from `geocoded_stations.json` with zero runtime geocoding overhead.

## API Endpoints

### 1. Plan Fuel Route

`POST /api/v1/route-plan/` (also accepts `GET /api/v1/route-plan/?start=...&finish=...`)

Example `curl`:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/route-plan/ \
  -H "Content-Type: application/json" \
  -d '{"start": "Los Angeles, CA", "finish": "New York, NY"}'
```

Request fields:
- `start` (string, required): US city/state (e.g., `"Los Angeles, CA"`), US street address, or `lat, lon`.
- `finish` (string, required): US destination.
- `start_full_tank` (boolean, optional, default `true`): Assumes the vehicle starts with a full 50-gallon tank (`500` miles range) when `true`.

Response fields (`200 OK`):

```json
{
  "route_summary": {
    "start": "Los Angeles, CA",
    "finish": "New York, NY",
    "start_coordinates": [34.0522, -118.2437],
    "finish_coordinates": [40.7128, -74.006],
    "total_distance_miles": 2789.45,
    "total_duration_hours": 40.25,
    "vehicle_mpg": 10,
    "max_range_miles": 500,
    "tank_capacity_gallons": 50,
    "start_full_tank": true,
    "starting_fuel_gallons": 50.0,
    "total_gallons_used": 278.95,
    "total_gallons_purchased": 228.95,
    "total_fuel_cost_usd": 699.21,
    "average_price_per_gallon_usd": 3.054,
    "estimated_full_trip_fuel_cost_usd": 851.91,
    "stops_count": 7,
    "assumption": "Vehicle starts at origin with a full 50-gallon tank (500-mile range) at 10 MPG; total_fuel_cost_usd sums actual fuel purchased at stops, while estimated_full_trip_fuel_cost_usd values all gallons used at the trip's weighted average price.",
    "external_routing_api_calls": 1,
    "cached": false
  },
  "fuel_stops": [
    {
      "stop_number": 1,
      "opis_id": 6562,
      "name": "Example Truckstop",
      "address": "I-40 Exit 48",
      "city": "Kingman",
      "state": "AZ",
      "latitude": 35.1894,
      "longitude": -114.053,
      "mile_marker": 318.4,
      "detour_miles": 0.42,
      "price_per_gallon": 3.499,
      "gallons_filled": 25.12,
      "stop_cost_usd": 87.9
    }
  ],
  "route_geojson": { "type": "FeatureCollection", "features": [] },
  "map_view_url": "http://127.0.0.1:8000/api/v1/route-map/?start=Los+Angeles%2C+CA&finish=New+York%2C+NY"
}
```

Error responses:
- `400 Bad Request`: missing/invalid parameters, non-US start or finish location (validated offline before routing), or no feasible route.
- `502 Bad Gateway`: upstream OSRM routing failure.

### 2. Interactive Route Map

`GET /api/v1/route-map/?start=Los+Angeles%2C+CA&finish=New+York%2C+NY`

Renders an interactive Leaflet + Esri World Street Map view displaying the route polyline, green/red Start and Finish pins, and numbered fuel stop markers with price, gallons, mile marker, and cost popups.

### 3. Health Check

`GET /api/v1/health/`

Returns service health status and the count of loaded fuel stations.

## Architecture & Optimization Logic

1. **Pre-Geocoded US Dataset**: All US stations in the CSV are deduplicated by lowest retail price and resolved offline via `geocoded_stations.json` into SQLite indexed on `(latitude, longitude)`.
2. **In-Memory `KDTree` Singleton**: `RoutingConfig.ready()` warms both the offline US city index (`routing/data/us_cities.json.gz`) and the `scipy.spatial.KDTree` station index once on startup.
3. **Single OSRM Request**: Every uncached trip performs at most **1** HTTP request to `router.project-osrm.org/route/v1/driving/...?overview=full&geometries=geojson` using a persistent keep-alive session.
4. **Corridor Spatial Matching**: The route geometry is sampled along the route and queried against the `KDTree` within a 10-mile corridor to map stations onto route mile markers and highway detours in ~50ms.
5. **Look-Ahead Cost Optimizer**:
   - Trips within 500 miles require 0 refueling stops (when starting with a full 50-gallon tank).
   - Intermediate refueling requires either a reachable station cheaper by at least `$0.08/gallon` or remaining range below `150` miles, with non-final stops purchasing at least `10` gallons (`100` miles) to avoid micro-stops.
   - No leg between origin, consecutive fuel stops, and destination ever exceeds `500` miles, producing roughly 6-8 stops on a ~2,800-mile cross-country route.
6. **Response Caching**: Normalized `(start, finish, start_full_tank)` responses are cached via Django's in-memory cache (`external_routing_api_calls: 0` on cache hits).

## Testing & Postman

Run the Django test suite:

```bash
python manage.py test -v 2
```

Import `postman_collection.json` into Postman to run five pre-configured requests (short, medium, cross-country POST/GET cache check, and non-US 400 validation) with a Leaflet Visualizer script.
