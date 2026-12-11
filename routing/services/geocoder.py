from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import gzip
import hashlib
import json
from pathlib import Path
import re
import threading
import requests
from django.conf import settings
from django.core.cache import cache


US_STATES = frozenset({
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "DC",
})

US_STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
    "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT",
    "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC",
}

CANADIAN_PROVINCES = frozenset({
    "AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT",
})

NON_US_COUNTRY_TOKENS = frozenset({
    "canada", "mexico", "uk", "united kingdom", "england", "france", "germany",
    "spain", "italy", "australia", "india", "china", "japan", "brazil",
    "ontario", "quebec", "alberta", "british columbia", "manitoba", "saskatchewan",
    "toronto", "vancouver", "montreal", "calgary", "edmonton", "ottawa", "winnipeg",
    "mexico city", "guadalajara", "monterrey", "tijuana", "cancun",
    "tokyo", "beijing", "mumbai", "sydney", "berlin", "madrid", "rome",
})

CITY_ALIASES = {
    "nyc": ("new york", "NY"),
    "new york city": ("new york", "NY"),
    "la": ("los angeles", "CA"),
    "sf": ("san francisco", "CA"),
    "dc": ("washington", "DC"),
    "washington dc": ("washington", "DC"),
    "washington d c": ("washington", "DC"),
}

_DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "us_cities.json.gz"
_DATA_LOCK = threading.Lock()
_CITY_INDEX: dict[str, list] | None = None
_CITY_ONLY_INDEX: dict[str, tuple[float, float, str]] | None = None
_DROPDOWN_CACHE: dict[int, tuple[list[str], list[str]]] = {}

POPULAR_US_CITIES = (
    "Los Angeles, CA",
    "New York, NY",
    "Chicago, IL",
    "Houston, TX",
    "Dallas, TX",
    "Austin, TX",
    "Miami, FL",
    "Atlanta, GA",
    "Seattle, WA",
    "Denver, CO",
    "Phoenix, AZ",
    "Boston, MA",
    "San Francisco, CA",
    "Washington, DC",
    "Philadelphia, PA",
    "Las Vegas, NV",
    "San Diego, CA",
    "San Antonio, TX",
    "San Jose, CA",
    "Sacramento, CA",
    "Orlando, FL",
    "Jacksonville, FL",
    "Tampa, FL",
    "Charlotte, NC",
    "Raleigh, NC",
    "Nashville, TN",
    "Memphis, TN",
    "New Orleans, LA",
    "Detroit, MI",
    "Minneapolis, MN",
    "Indianapolis, IN",
    "Columbus, OH",
    "Cleveland, OH",
    "Cincinnati, OH",
    "Kansas City, MO",
    "Saint Louis, MO",
    "Oklahoma City, OK",
    "Tulsa, OK",
    "Portland, OR",
    "Salt Lake City, UT",
    "Pittsburgh, PA",
    "Baltimore, MD",
    "Milwaukee, WI",
    "Albuquerque, NM",
    "Tucson, AZ",
    "El Paso, TX",
    "Louisville, KY",
    "Birmingham, AL",
    "Little Rock, AR",
    "Jackson, MS",
    "Omaha, NE",
    "Wichita, KS",
    "Des Moines, IA",
    "Boise, ID",
    "Reno, NV",
    "Buffalo, NY",
    "Newark, NJ",
    "Hartford, CT",
    "Providence, RI",
    "Manchester, NH",
    "Portland, ME",
    "Burlington, VT",
    "Wilmington, DE",
    "Virginia Beach, VA",
    "Richmond, VA",
    "Charleston, WV",
    "Charleston, SC",
    "Sioux Falls, SD",
    "Fargo, ND",
    "Billings, MT",
    "Cheyenne, WY",
)


class LocationValidationError(ValueError):
    pass


@dataclass(frozen=True)
class GeocodedLocation:
    query: str
    display_name: str
    latitude: float
    longitude: float
    external_calls: int = 0


def normalize_place(name: str) -> str:
    text = name.lower().strip()
    text = re.sub(r"[^a-z0-9 ]", " ", text)
    text = re.sub(r"\bsaint\b", "st", text)
    text = re.sub(r"\bfort\b", "ft", text)
    text = re.sub(r"\bmount\b", "mt", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _load_city_indexes() -> tuple[dict[str, list], dict[str, tuple[float, float, str]]]:
    global _CITY_INDEX, _CITY_ONLY_INDEX
    if _CITY_INDEX is not None and _CITY_ONLY_INDEX is not None:
        return _CITY_INDEX, _CITY_ONLY_INDEX

    with _DATA_LOCK:
        if _CITY_INDEX is not None and _CITY_ONLY_INDEX is not None:
            return _CITY_INDEX, _CITY_ONLY_INDEX

        with gzip.open(_DATA_FILE, "rt", encoding="utf-8") as fh:
            city_index: dict[str, list] = json.load(fh)

        best_by_city: dict[str, tuple[float, float, int, str]] = {}
        for key, vals in city_index.items():
            city_part, state_part = key.rsplit("|", 1)
            lat, lon = float(vals[0]), float(vals[1])
            weight = int(vals[2]) if len(vals) > 2 else 1
            prev = best_by_city.get(city_part)
            if prev is None or weight > prev[2]:
                best_by_city[city_part] = (lat, lon, weight, state_part)

        city_only = {c: (v[0], v[1], v[3]) for c, v in best_by_city.items()}
        _CITY_INDEX = city_index
        _CITY_ONLY_INDEX = city_only
        return _CITY_INDEX, _CITY_ONLY_INDEX


def geocode_us_city(city: str, state: str) -> tuple[float, float] | None:
    st = state.strip().upper()
    if st not in US_STATES:
        return None
    city_index, _ = _load_city_indexes()
    norm = normalize_place(city)
    hit = city_index.get(f"{norm}|{st}") or city_index.get(f"{norm.replace(' ', '')}|{st}")
    if not hit:
        return None
    return float(hit[0]), float(hit[1])


def _is_us_coordinate(lat: float, lon: float) -> bool:
    contiguous = 24.3 <= lat <= 49.5 and -125.0 <= lon <= -66.5
    alaska = 51.0 <= lat <= 71.5 and -179.5 <= lon <= -129.0
    hawaii = 18.5 <= lat <= 22.5 and -160.5 <= lon <= -154.5
    return contiguous or alaska or hawaii


def _parse_coordinates(raw: str) -> tuple[float, float] | None:
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 2:
        return None
    try:
        lat = float(parts[0])
        lon = float(parts[1])
    except ValueError:
        return None
    return lat, lon


def _extract_state_code(token: str) -> str | None:
    cleaned = re.sub(r"[.\s]+", " ", token.strip()).strip()
    upper = cleaned.upper()
    if upper in US_STATES:
        return upper
    if upper in CANADIAN_PROVINCES:
        raise LocationValidationError(f"Location state '{upper}' is outside the USA.")
    lower = cleaned.lower()
    if lower in US_STATE_NAMES:
        return US_STATE_NAMES[lower]
    if lower in NON_US_COUNTRY_TOKENS:
        raise LocationValidationError(f"Location '{token.strip()}' is outside the USA.")
    return None


@lru_cache(maxsize=4096)
def _lookup_local_us(raw_query: str) -> GeocodedLocation | None:
    text = raw_query.strip()
    norm_full = normalize_place(text)
    if norm_full in CITY_ALIASES:
        city_key, st = CITY_ALIASES[norm_full]
        coords = geocode_us_city(city_key, st)
        if coords:
            return GeocodedLocation(text, f"{city_key.title()}, {st}", coords[0], coords[1], 0)

    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) >= 2:
        last_lower = re.sub(r"[.\s]+", " ", parts[-1]).strip().lower()
        if last_lower in ("usa", "us", "united states", "united states of america"):
            parts = parts[:-1]
        elif last_lower in NON_US_COUNTRY_TOKENS:
            raise LocationValidationError(f"Location '{text}' is outside the USA.")

    if len(parts) == 2:
        state_code = _extract_state_code(parts[1])
        if state_code:
            city_norm = normalize_place(parts[0])
            if f"{city_norm} {state_code.lower()}" in CITY_ALIASES:
                city_norm, state_code = CITY_ALIASES[f"{city_norm} {state_code.lower()}"]
            coords = geocode_us_city(city_norm, state_code)
            if coords:
                return GeocodedLocation(text, f"{parts[0].strip()}, {state_code}", coords[0], coords[1], 0)

    if len(parts) == 1:
        _, city_only = _load_city_indexes()
        hit = city_only.get(norm_full) or city_only.get(norm_full.replace(" ", ""))
        if hit:
            return GeocodedLocation(text, f"{parts[0]}, {hit[2]}", hit[0], hit[1], 0)

    return None


def _nominatim_geocode(raw_query: str) -> GeocodedLocation:
    digest = hashlib.sha256(normalize_place(raw_query).encode("utf-8")).hexdigest()
    cache_key = f"geocode:nominatim:{digest}"
    cached = cache.get(cache_key)
    if cached is not None:
        if cached.get("error"):
            raise LocationValidationError(cached["error"])
        return GeocodedLocation(
            query=raw_query,
            display_name=cached["display_name"],
            latitude=cached["latitude"],
            longitude=cached["longitude"],
            external_calls=0,
        )

    url = f"{settings.NOMINATIM_BASE_URL.rstrip('/')}/search"
    params = {
        "q": raw_query,
        "format": "jsonv2",
        "addressdetails": 1,
        "limit": 1,
    }
    headers = {"User-Agent": "FuelRouteOptimizer/1.0"}
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=10)
        resp.raise_for_status()
        results = resp.json()
    except requests.RequestException as exc:
        raise LocationValidationError(
            f"Unable to geocode location '{raw_query}': {exc}"
        ) from exc

    if not results:
        msg = f"Could not find location '{raw_query}' within the USA."
        cache.set(cache_key, {"error": msg}, timeout=3600)
        raise LocationValidationError(msg)

    item = results[0]
    address = item.get("address") or {}
    country_code = str(address.get("country_code", "")).lower()
    lat = float(item["lat"])
    lon = float(item["lon"])
    if country_code != "us" or not _is_us_coordinate(lat, lon):
        msg = f"Location '{raw_query}' must be within the USA."
        cache.set(cache_key, {"error": msg}, timeout=3600)
        raise LocationValidationError(msg)

    display_name = item.get("display_name") or raw_query
    cache.set(
        cache_key,
        {"display_name": display_name, "latitude": lat, "longitude": lon},
        timeout=86400,
    )
    return GeocodedLocation(
        query=raw_query,
        display_name=display_name,
        latitude=lat,
        longitude=lon,
        external_calls=1,
    )


def resolve_us_location(raw_input: str) -> GeocodedLocation:
    if not raw_input or not raw_input.strip():
        raise LocationValidationError("Location cannot be empty.")

    cleaned = raw_input.strip()
    coords = _parse_coordinates(cleaned)
    if coords is not None:
        lat, lon = coords
        if not _is_us_coordinate(lat, lon):
            raise LocationValidationError(f"Coordinates '{cleaned}' are outside the USA.")
        return GeocodedLocation(cleaned, cleaned, lat, lon, 0)

    for token in (p.strip().lower() for p in cleaned.split(",")):
        if token in NON_US_COUNTRY_TOKENS:
            raise LocationValidationError(f"Location '{cleaned}' is outside the USA.")

    local_hit = _lookup_local_us(cleaned)
    if local_hit is not None:
        return local_hit

    return _nominatim_geocode(cleaned)


def _format_city_display(raw_city: str) -> str:
    text = re.sub(r"\s+", " ", raw_city.strip())
    if text.isupper() or text.islower():
        text = text.title()
    text = re.sub(r"^St\.?\s+", "Saint ", text, flags=re.IGNORECASE)
    text = re.sub(r"^Ft\.?\s+", "Fort ", text, flags=re.IGNORECASE)
    text = re.sub(r"^Mt\.?\s+", "Mount ", text, flags=re.IGNORECASE)
    return text


def get_dropdown_cities(extra_cities: list[tuple[str, str]] | None = None) -> dict[str, list[str]]:
    extra_count = len(extra_cities) if extra_cities else 0
    cached = _DROPDOWN_CACHE.get(extra_count)
    if cached is not None:
        return {"popular": cached[0], "all": cached[1]}

    city_index, _ = _load_city_indexes()
    spaced_compact = {
        (key.rsplit("|", 1)[0].replace(" ", ""), key.rsplit("|", 1)[1])
        for key in city_index
        if " " in key.rsplit("|", 1)[0]
    }

    seen: dict[tuple[str, str], str] = {}
    popular_list = list(POPULAR_US_CITIES)
    for label in popular_list:
        city_part, state_part = label.rsplit(", ", 1)
        seen[(normalize_place(city_part), state_part)] = label

    for key, vals in city_index.items():
        city_part, state_part = key.rsplit("|", 1)
        if state_part in ("AK", "HI"):
            continue
        zip_count = int(vals[2]) if len(vals) > 2 else 1
        if zip_count < 2:
            continue
        if " " not in city_part and (city_part, state_part) in spaced_compact:
            continue
        dedup_key = (normalize_place(city_part), state_part)
        if dedup_key not in seen:
            seen[dedup_key] = f"{_format_city_display(city_part)}, {state_part}"

    if extra_cities:
        for raw_city, raw_state in extra_cities:
            state_part = raw_state.strip().upper()
            if state_part not in US_STATES or state_part in ("AK", "HI") or not raw_city:
                continue
            dedup_key = (normalize_place(raw_city), state_part)
            if dedup_key not in seen:
                seen[dedup_key] = f"{_format_city_display(raw_city)}, {state_part}"

    all_cities = sorted(seen.values(), key=lambda label: (label.split(", ")[0].lower(), label))
    _DROPDOWN_CACHE[extra_count] = (popular_list, all_cities)
    return {"popular": popular_list, "all": all_cities}
