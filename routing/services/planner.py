from __future__ import annotations

import hashlib
import re
import numpy as np
from django.core.cache import cache
from routing.services.geocoder import resolve_us_location
from routing.services.optimizer import (
    MAX_RANGE_MILES,
    TANK_CAPACITY_GALLONS,
    VEHICLE_MPG,
    optimize_fuel_stops,
)
from routing.services.osrm import fetch_osrm_route
from routing.services.spatial import CorridorStation, find_corridor_stations, get_station_index


MAX_GEOJSON_POINTS = 1500
ROUTE_CACHE_TTL_SECONDS = 3600


def _normalize_cache_part(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower())


def _downsample_coords(coords_lon_lat: np.ndarray, max_points: int = MAX_GEOJSON_POINTS) -> list[list[float]]:
    n = len(coords_lon_lat)
    if n <= max_points:
        return [[round(float(lon), 5), round(float(lat), 5)] for lon, lat in coords_lon_lat]

    indices = np.linspace(0, n - 1, max_points, dtype=int)
    return [[round(float(coords_lon_lat[i, 0]), 5), round(float(coords_lon_lat[i, 1]), 5)] for i in indices]


def _estimate_average_price(
    total_fuel_cost_usd: float,
    total_gallons_purchased: float,
    corridor_stations: list[CorridorStation],
) -> float:
    if total_gallons_purchased > 0.0:
        return total_fuel_cost_usd / total_gallons_purchased
    if corridor_stations:
        return sum(c.station.price for c in corridor_stations) / len(corridor_stations)
    records = get_station_index().records
    if records:
        return sum(r.price for r in records) / len(records)
    return 0.0


def _build_geojson(
    start_label: str,
    start_lat: float,
    start_lon: float,
    finish_label: str,
    finish_lat: float,
    finish_lon: float,
    route_coords: list[list[float]],
    fuel_stops: list[dict],
    total_distance_miles: float,
) -> dict:
    features = [
        {
            "type": "Feature",
            "geometry": {
                "type": "LineString",
                "coordinates": route_coords,
            },
            "properties": {
                "role": "route",
                "name": f"{start_label} to {finish_label}",
                "distance_miles": total_distance_miles,
                "stroke": "#2563eb",
                "stroke-width": 4,
            },
        },
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [round(start_lon, 6), round(start_lat, 6)],
            },
            "properties": {
                "role": "start",
                "title": f"Start: {start_label}",
                "marker-color": "#16a34a",
                "marker-size": "medium",
            },
        },
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [round(finish_lon, 6), round(finish_lat, 6)],
            },
            "properties": {
                "role": "finish",
                "title": f"Finish: {finish_label}",
                "marker-color": "#dc2626",
                "marker-size": "medium",
            },
        },
    ]

    for stop in fuel_stops:
        features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [round(stop["longitude"], 6), round(stop["latitude"], 6)],
                },
                "properties": {
                    "role": "fuel_stop",
                    "stop_number": stop["stop_number"],
                    "station_name": stop["name"],
                    "title": f"Stop #{stop['stop_number']}: {stop['name']}",
                    "address": stop["address"],
                    "city": stop["city"],
                    "state": stop["state"],
                    "price_per_gallon": stop["price_per_gallon"],
                    "gallons_filled": stop["gallons_filled"],
                    "stop_cost_usd": stop["stop_cost_usd"],
                    "mile_marker": stop["mile_marker"],
                    "marker-color": "#d97706",
                    "marker-symbol": "fuel",
                },
            }
        )

    return {
        "type": "FeatureCollection",
        "features": features,
    }


def plan_fuel_route(start: str, finish: str, start_full_tank: bool = True) -> dict:
    raw_key = f"{_normalize_cache_part(start)}|{_normalize_cache_part(finish)}|{int(bool(start_full_tank))}"
    cache_key = f"route_plan:{hashlib.sha256(raw_key.encode('utf-8')).hexdigest()}"
    cached_payload = cache.get(cache_key)
    if cached_payload is not None:
        return {
            **cached_payload,
            "route_summary": {
                **cached_payload["route_summary"],
                "external_routing_api_calls": 0,
                "cached": True,
            },
        }

    start_loc = resolve_us_location(start)
    finish_loc = resolve_us_location(finish)

    route = fetch_osrm_route(
        start_lat=start_loc.latitude,
        start_lon=start_loc.longitude,
        finish_lat=finish_loc.latitude,
        finish_lon=finish_loc.longitude,
    )
    external_calls = start_loc.external_calls + finish_loc.external_calls + 1

    corridor_stations = find_corridor_stations(
        coords_lon_lat=route.coords_lon_lat,
        cum_miles=route.cumulative_miles,
        corridor_miles=10.0,
    )

    plan = optimize_fuel_stops(
        corridor_stations=corridor_stations,
        total_distance_miles=route.total_distance_miles,
        max_range_miles=MAX_RANGE_MILES,
        mpg=VEHICLE_MPG,
        start_full_tank=start_full_tank,
    )

    fuel_stops = [
        {
            "stop_number": item.stop_number,
            "opis_id": item.station.station.opis_id,
            "name": item.station.station.name,
            "address": item.station.station.address,
            "city": item.station.station.city,
            "state": item.station.station.state,
            "latitude": round(item.station.station.latitude, 6),
            "longitude": round(item.station.station.longitude, 6),
            "mile_marker": round(item.station.mile_marker, 2),
            "detour_miles": round(item.station.detour_miles, 2),
            "price_per_gallon": round(item.station.station.price, 4),
            "gallons_filled": item.gallons_filled,
            "stop_cost_usd": item.stop_cost_usd,
        }
        for item in plan.stops
    ]

    total_distance = round(route.total_distance_miles, 2)
    avg_price = _estimate_average_price(
        total_fuel_cost_usd=plan.total_fuel_cost_usd,
        total_gallons_purchased=plan.total_gallons_purchased,
        corridor_stations=corridor_stations,
    )
    estimated_full_trip_cost = (
        plan.total_fuel_cost_usd
        if not start_full_tank and plan.total_gallons_purchased > 0.0
        else round(plan.total_gallons_used * avg_price, 2)
    )

    route_coords = _downsample_coords(route.coords_lon_lat)
    geojson = _build_geojson(
        start_label=start_loc.display_name,
        start_lat=start_loc.latitude,
        start_lon=start_loc.longitude,
        finish_label=finish_loc.display_name,
        finish_lat=finish_loc.latitude,
        finish_lon=finish_loc.longitude,
        route_coords=route_coords,
        fuel_stops=fuel_stops,
        total_distance_miles=total_distance,
    )

    assumption = (
        "Vehicle starts at origin with a full 50-gallon tank (500-mile range) at 10 MPG; "
        "total_fuel_cost_usd sums actual fuel purchased at stops, while "
        "estimated_full_trip_fuel_cost_usd values all gallons used at the trip's weighted average price."
        if start_full_tank
        else "Vehicle starts with an empty tank at 10 MPG and purchases fuel for the entire trip."
    )

    payload = {
        "route_summary": {
            "start": start_loc.display_name,
            "finish": finish_loc.display_name,
            "start_coordinates": [round(start_loc.latitude, 6), round(start_loc.longitude, 6)],
            "finish_coordinates": [round(finish_loc.latitude, 6), round(finish_loc.longitude, 6)],
            "total_distance_miles": total_distance,
            "total_duration_hours": round(route.total_duration_hours, 2),
            "vehicle_mpg": int(VEHICLE_MPG),
            "max_range_miles": int(MAX_RANGE_MILES),
            "tank_capacity_gallons": int(TANK_CAPACITY_GALLONS),
            "start_full_tank": bool(start_full_tank),
            "starting_fuel_gallons": float(TANK_CAPACITY_GALLONS) if start_full_tank else 0.0,
            "total_gallons_used": plan.total_gallons_used,
            "total_gallons_purchased": plan.total_gallons_purchased,
            "total_fuel_cost_usd": plan.total_fuel_cost_usd,
            "average_price_per_gallon_usd": round(avg_price, 4),
            "estimated_full_trip_fuel_cost_usd": estimated_full_trip_cost,
            "stops_count": len(fuel_stops),
            "assumption": assumption,
            "external_routing_api_calls": external_calls,
            "cached": False,
        },
        "fuel_stops": fuel_stops,
        "route_geojson": geojson,
    }

    cache.set(cache_key, payload, timeout=ROUTE_CACHE_TTL_SECONDS)
    return payload
