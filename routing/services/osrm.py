from __future__ import annotations

from dataclasses import dataclass
import numpy as np
import requests
from django.conf import settings


EARTH_RADIUS_MILES = 3958.7613
METERS_PER_MILE = 1609.344

_SESSION = requests.Session()
_SESSION.headers.update({"Accept-Encoding": "gzip"})


class RoutingServiceError(Exception):
    pass


class RouteNotFoundError(ValueError):
    pass


@dataclass(frozen=True)
class OSRMRoute:
    coords_lon_lat: np.ndarray
    cumulative_miles: np.ndarray
    total_distance_miles: float
    total_duration_hours: float


def compute_cumulative_miles(coords_lon_lat: np.ndarray) -> np.ndarray:
    if len(coords_lon_lat) < 2:
        return np.zeros(len(coords_lon_lat), dtype=np.float64)

    lat1 = np.radians(coords_lon_lat[:-1, 1])
    lon1 = np.radians(coords_lon_lat[:-1, 0])
    lat2 = np.radians(coords_lon_lat[1:, 1])
    lon2 = np.radians(coords_lon_lat[1:, 0])

    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2.0) ** 2
    segments = 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))
    return np.concatenate([[0.0], np.cumsum(segments)])


def fetch_osrm_route(
    start_lat: float,
    start_lon: float,
    finish_lat: float,
    finish_lon: float,
) -> OSRMRoute:
    base_url = settings.OSRM_BASE_URL.rstrip("/")
    url = (
        f"{base_url}/route/v1/driving/"
        f"{start_lon:.6f},{start_lat:.6f};{finish_lon:.6f},{finish_lat:.6f}"
    )
    params = {
        "overview": "full",
        "geometries": "geojson",
    }

    try:
        response = _SESSION.get(url, params=params, timeout=settings.OSRM_TIMEOUT_SECONDS)
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise RoutingServiceError(f"Routing service request failed: {exc}") from exc
    except ValueError as exc:
        raise RoutingServiceError("Routing service returned invalid JSON.") from exc

    if payload.get("code") != "Ok" or not payload.get("routes"):
        message = payload.get("message") or "No drivable route found between start and finish."
        raise RouteNotFoundError(message)

    route = payload["routes"][0]
    raw_coords = route.get("geometry", {}).get("coordinates") or []
    if len(raw_coords) < 2:
        raise RouteNotFoundError("Routing response contained insufficient route geometry.")

    coords = np.asarray(raw_coords, dtype=np.float64)
    total_distance_miles = float(route["distance"]) / METERS_PER_MILE
    total_duration_hours = float(route["duration"]) / 3600.0

    cum_miles = compute_cumulative_miles(coords)
    if cum_miles[-1] > 0.0 and total_distance_miles > 0.0:
        cum_miles = cum_miles * (total_distance_miles / cum_miles[-1])

    return OSRMRoute(
        coords_lon_lat=coords,
        cumulative_miles=cum_miles,
        total_distance_miles=total_distance_miles,
        total_duration_hours=total_duration_hours,
    )
