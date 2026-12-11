import json
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from routing.models import FuelStation
from routing.services.osrm import METERS_PER_MILE, compute_cumulative_miles
from routing.services.spatial import invalidate_station_index


def _interpolate_route(waypoints: list[tuple[float, float]], points_per_leg: int = 40) -> list[list[float]]:
    coords: list[list[float]] = []
    for idx in range(len(waypoints) - 1):
        lat1, lon1 = waypoints[idx]
        lat2, lon2 = waypoints[idx + 1]
        steps = points_per_leg if idx == len(waypoints) - 2 else points_per_leg - 1
        for step in range(steps):
            frac = step / max(1, points_per_leg - 1)
            coords.append([lon1 + frac * (lon2 - lon1), lat1 + frac * (lat2 - lat1)])
    return coords


def _mock_osrm_response(waypoints: list[tuple[float, float]], speed_mph: float = 65.0) -> MagicMock:
    import numpy as np

    coords = _interpolate_route(waypoints, points_per_leg=60)
    cum_miles = compute_cumulative_miles(np.asarray(coords, dtype=np.float64))
    total_miles = float(cum_miles[-1])

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "code": "Ok",
        "routes": [
            {
                "distance": total_miles * METERS_PER_MILE,
                "duration": (total_miles / speed_mph) * 3600.0,
                "geometry": {
                    "type": "LineString",
                    "coordinates": coords,
                },
            }
        ],
    }
    return mock_resp


class RoutePlanAPITests(TestCase):
    def setUp(self):
        cache.clear()
        invalidate_station_index()
        self.client = APIClient()

        stations = [
            # LA -> NYC corridor stations
            (1001, "Station Barstow", "I-15 Exit 184", "Barstow", "CA", "4.6500", 34.8958, -117.0173),
            (1002, "Station Kingman", "I-40 Exit 48", "Kingman", "AZ", "3.6500", 35.1894, -114.0530),
            (1003, "Station Flagstaff", "I-40 Exit 198", "Flagstaff", "AZ", "3.5500", 35.1983, -111.6513),
            (1004, "Station Albuquerque", "I-40 Exit 158", "Albuquerque", "NM", "3.1500", 35.0844, -106.6504),
            (1005, "Station Tucumcari", "I-40 Exit 333", "Tucumcari", "NM", "3.8500", 35.1717, -103.7249),
            (1006, "Station Amarillo", "I-40 Exit 74", "Amarillo", "TX", "2.8900", 35.2220, -101.8313),
            (1007, "Station Oklahoma City", "I-40 Exit 140", "Oklahoma City", "OK", "2.8500", 35.4676, -97.5164),
            (1008, "Station Joplin", "I-44 Exit 4", "Joplin", "MO", "3.0500", 37.0842, -94.5133),
            (1009, "Station St Louis", "I-70 Exit 247", "Saint Louis", "MO", "2.9500", 38.6270, -90.1994),
            (1010, "Station Effingham", "I-70 Exit 159", "Effingham", "IL", "3.2900", 39.1200, -88.5434),
            (1011, "Station Indianapolis", "I-70 Exit 77", "Indianapolis", "IN", "3.4500", 39.7684, -86.1581),
            (1012, "Station Columbus", "I-70 Exit 94", "Columbus", "OH", "3.1000", 39.9612, -82.9988),
            (1013, "Station Wheeling", "I-70 Exit 11", "Valley Grove", "WV", "3.4200", 40.0640, -80.7209),
            (1014, "Station Harrisburg", "I-81 Exit 77", "Harrisburg", "PA", "3.4900", 40.2732, -76.8867),
            (1015, "Station Allentown", "I-78 Exit 55", "Allentown", "PA", "3.7900", 40.6084, -75.4902),
            # Chicago -> Dallas corridor stations
            (2001, "Station Bloomington", "I-55 Exit 160", "Bloomington", "IL", "3.3900", 40.4842, -88.9937),
            (2002, "Station Springfield", "I-55 Exit 90", "Springfield", "IL", "3.2500", 39.7817, -89.6501),
            (2003, "Station Rolla", "I-44 Exit 189", "Rolla", "MO", "3.1200", 37.9514, -91.7713),
            (2004, "Station Tulsa", "I-44 Exit 238", "Tulsa", "OK", "2.9200", 36.1540, -95.9928),
            (2005, "Station Durant", "US-69 Exit 1", "Durant", "OK", "3.1900", 33.9940, -96.3708),
        ]
        FuelStation.objects.bulk_create(
            [
                FuelStation(
                    opis_id=oid,
                    name=name,
                    address=addr,
                    city=city,
                    state=state,
                    retail_price=Decimal(price),
                    latitude=lat,
                    longitude=lon,
                )
                for oid, name, addr, city, state, price, lat, lon in stations
            ]
        )

    def tearDown(self):
        cache.clear()
        invalidate_station_index()

    @patch("routing.services.osrm._SESSION.get")
    def test_short_trip_requires_zero_stops(self, mock_get):
        mock_get.return_value = _mock_osrm_response([
            (32.7767, -96.7970),
            (31.5493, -97.1467),
            (30.2672, -97.7431),
        ])

        response = self.client.post(
            "/api/v1/route-plan/",
            {"start": "Dallas, TX", "finish": "Austin, TX"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        summary = data["route_summary"]
        self.assertLess(summary["total_distance_miles"], 500)
        self.assertEqual(summary["tank_capacity_gallons"], 50)
        self.assertEqual(summary["stops_count"], 0)
        self.assertEqual(data["fuel_stops"], [])
        self.assertEqual(summary["total_fuel_cost_usd"], 0.0)
        self.assertEqual(
            summary["total_gallons_used"],
            round(summary["total_distance_miles"] / 10.0, 2),
        )
        self.assertGreater(summary["estimated_full_trip_fuel_cost_usd"], 0.0)
        self.assertEqual(summary["external_routing_api_calls"], 1)
        self.assertEqual(mock_get.call_count, 1)

    @patch("routing.services.osrm._SESSION.get")
    def test_medium_trip_selects_optimal_stops_and_caches(self, mock_get):
        mock_get.return_value = _mock_osrm_response([
            (41.8781, -87.6298),
            (40.4842, -88.9937),
            (38.6270, -90.1994),
            (37.9514, -91.7713),
            (36.1540, -95.9928),
            (32.7767, -96.7970),
        ])

        first = self.client.post(
            "/api/v1/route-plan/",
            {"start": "Chicago, IL", "finish": "Dallas, TX"},
            format="json",
        )
        self.assertEqual(first.status_code, 200)
        body = first.json()
        summary = body["route_summary"]
        stops = body["fuel_stops"]

        self.assertGreater(summary["total_distance_miles"], 500)
        self.assertIn(len(stops), (1, 2, 3))
        self.assertEqual(summary["external_routing_api_calls"], 1)
        self.assertEqual(mock_get.call_count, 1)

        miles = [0.0] + [s["mile_marker"] for s in stops] + [summary["total_distance_miles"]]
        for i in range(len(miles) - 1):
            self.assertLessEqual(miles[i + 1] - miles[i], 500.01)

        second = self.client.get("/api/v1/route-plan/?start=chicago%2C+il&finish=Dallas%2C+TX")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["route_summary"]["external_routing_api_calls"], 0)
        self.assertTrue(second.json()["route_summary"]["cached"])
        self.assertEqual(mock_get.call_count, 1)

    @patch("routing.services.osrm._SESSION.get")
    def test_cross_country_trip_constraints_and_math(self, mock_get):
        la_to_nyc_waypoints = [
            (34.0522, -118.2437),
            (34.8958, -117.0173),
            (35.1894, -114.0530),
            (35.1983, -111.6513),
            (35.0844, -106.6504),
            (35.1717, -103.7249),
            (35.2220, -101.8313),
            (35.4676, -97.5164),
            (37.0842, -94.5133),
            (38.6270, -90.1994),
            (39.1200, -88.5434),
            (39.7684, -86.1581),
            (39.9612, -82.9988),
            (40.0640, -80.7209),
            (40.2732, -76.8867),
            (40.6084, -75.4902),
            (40.7128, -74.0060),
        ]
        mock_get.return_value = _mock_osrm_response(la_to_nyc_waypoints)

        response = self.client.post(
            "/api/v1/route-plan/",
            {"start": "Los Angeles, CA", "finish": "New York, NY"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        summary = body["route_summary"]
        stops = body["fuel_stops"]

        self.assertGreater(summary["total_distance_miles"], 2400)
        self.assertGreaterEqual(len(stops), 5)
        self.assertLessEqual(len(stops), 8)
        self.assertEqual(summary["external_routing_api_calls"], 1)
        self.assertEqual(mock_get.call_count, 1)

        checkpoints = [0.0] + [s["mile_marker"] for s in stops] + [summary["total_distance_miles"]]
        for i in range(len(checkpoints) - 1):
            leg = checkpoints[i + 1] - checkpoints[i]
            self.assertGreater(leg, 0)
            self.assertLessEqual(leg, 500.01)

        for stop in stops[:-1]:
            self.assertGreaterEqual(stop["gallons_filled"], 10.0)

        expected_gallons_used = round(summary["total_distance_miles"] / 10.0, 2)
        self.assertAlmostEqual(summary["total_gallons_used"], expected_gallons_used, places=2)
        expected_purchased = round((summary["total_distance_miles"] - 500.0) / 10.0, 2)
        self.assertAlmostEqual(summary["total_gallons_purchased"], expected_purchased, places=1)
        self.assertAlmostEqual(
            sum(s["stop_cost_usd"] for s in stops),
            summary["total_fuel_cost_usd"],
            places=2,
        )
        expected_full_cost = round(
            summary["total_gallons_used"] * summary["average_price_per_gallon_usd"],
            2,
        )
        self.assertAlmostEqual(
            summary["estimated_full_trip_fuel_cost_usd"],
            expected_full_cost,
            delta=0.25,
        )

        geojson = body["route_geojson"]
        self.assertEqual(geojson["type"], "FeatureCollection")
        geom_types = [f["geometry"]["type"] for f in geojson["features"]]
        self.assertIn("LineString", geom_types)
        self.assertEqual(geom_types.count("Point"), len(stops) + 2)

    @patch("routing.services.osrm._SESSION.get")
    def test_non_us_location_returns_400_without_calling_osrm(self, mock_get):
        for payload in (
            {"start": "Toronto, ON", "finish": "New York, NY"},
            {"start": "Mexico City, Mexico", "finish": "Los Angeles, CA"},
            {"start": "Paris, France", "finish": "Chicago, IL"},
        ):
            response = self.client.post("/api/v1/route-plan/", payload, format="json")
            self.assertEqual(response.status_code, 400)
            self.assertIn("detail", response.json())
        mock_get.assert_not_called()

    @patch("routing.services.osrm._SESSION.get")
    def test_empty_tank_start_purchases_full_trip_fuel(self, mock_get):
        mock_get.return_value = _mock_osrm_response([
            (32.7767, -96.7970),
            (31.5493, -97.1467),
            (30.2672, -97.7431),
        ])
        FuelStation.objects.create(
            opis_id=3001,
            name="Origin Station Dallas",
            address="I-35E Exit 428",
            city="Dallas",
            state="TX",
            retail_price=Decimal("2.8500"),
            latitude=32.7767,
            longitude=-96.7970,
        )

        response = self.client.post(
            "/api/v1/route-plan/",
            {"start": "Dallas, TX", "finish": "Austin, TX", "start_full_tank": False},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        summary = response.json()["route_summary"]
        self.assertFalse(summary["start_full_tank"])
        self.assertGreaterEqual(summary["stops_count"], 1)
        self.assertAlmostEqual(summary["total_gallons_purchased"], summary["total_gallons_used"], places=1)
        self.assertAlmostEqual(
            summary["estimated_full_trip_fuel_cost_usd"],
            summary["total_fuel_cost_usd"],
            places=2,
        )

    def test_missing_parameters_returns_400(self):
        response = self.client.post("/api/v1/route-plan/", {"start": "Dallas, TX"}, format="json")
        self.assertEqual(response.status_code, 400)

    @patch("routing.services.osrm._SESSION.get")
    def test_route_map_html_renders(self, mock_get):
        mock_get.return_value = _mock_osrm_response([
            (32.7767, -96.7970),
            (30.2672, -97.7431),
        ])
        response = self.client.get("/api/v1/route-map/?start=Dallas,%20TX&finish=Austin,%20TX")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")
        self.assertIn("route-geojson-data", content)
        self.assertIn("city-picker-data", content)
        self.assertIn("combo-toggle", content)
        self.assertIn("Chicago, IL", content)
        self.assertIn("Seattle, WA", content)
        self.assertIn('<meta name="referrer" content="origin">', content)
        self.assertIn("https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}", content)
        self.assertIn("Tiles &copy; Esri", content)
        self.assertNotIn("basemaps.cartocdn.com", content)
        self.assertNotIn("stadiamaps.com", content)
        self.assertNotIn("tile.openstreetmap.org", content)
        self.assertIn("map.fitBounds", content)


class LoadFuelStationsCommandTests(TestCase):
    def test_filters_non_us_and_deduplicates_lowest_price(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "sample.csv"
            cache_path = Path(tmpdir) / "geo.json"

            csv_path.write_text(
                "\n".join(
                    [
                        "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price",
                        '10,Station A,"I-10 Exit 1",Austin,TX,1,3.599',
                        '10,Station A Duplicate,"I-10 Exit 1",Austin,TX,1,3.199',
                        '20,Canadian Stop,"Hwy 401",Toronto,ON,2,4.450',
                        '30,Station B,"I-95 Exit 5",Miami,FL,3,3.750',
                    ]
                ),
                encoding="utf-8",
            )
            cache_path.write_text(
                json.dumps(
                    {
                        "10": [30.2672, -97.7431],
                        "30": [25.7617, -80.1918],
                    }
                ),
                encoding="utf-8",
            )

            call_command("load_fuel_stations", csv=str(csv_path), cache=str(cache_path))

            self.assertEqual(FuelStation.objects.count(), 2)
            self.assertFalse(FuelStation.objects.filter(state="ON").exists())
            station_10 = FuelStation.objects.get(opis_id=10)
            self.assertEqual(station_10.retail_price, Decimal("3.19900000"))
