from __future__ import annotations

from dataclasses import dataclass
from routing.services.spatial import CorridorStation


VEHICLE_MPG = 10.0
MAX_RANGE_MILES = 500.0
TANK_CAPACITY_GALLONS = MAX_RANGE_MILES / VEHICLE_MPG

# Practical thresholds to avoid micro-stops for trivial savings.
MIN_PRICE_SAVINGS = 0.08
LOW_FUEL_MILES = 150.0
MIN_FILL_MILES = 100.0  # 10 gallons at 10 MPG


class RouteNotFeasibleError(ValueError):
    pass


@dataclass(frozen=True)
class FuelStopPlan:
    stop_number: int
    station: CorridorStation
    gallons_filled: float
    stop_cost_usd: float


@dataclass(frozen=True)
class OptimizationResult:
    stops: list[FuelStopPlan]
    total_gallons_used: float
    total_gallons_purchased: float
    total_fuel_cost_usd: float


def _collapse_same_mile_stations(candidates: list[CorridorStation]) -> list[CorridorStation]:
    if not candidates:
        return []

    ordered = sorted(candidates, key=lambda c: (c.mile_marker, c.station.price, c.detour_miles))
    collapsed: list[CorridorStation] = []
    for item in ordered:
        if collapsed and abs(item.mile_marker - collapsed[-1].mile_marker) < 1e-4:
            if item.station.price < collapsed[-1].station.price:
                collapsed[-1] = item
        else:
            collapsed.append(item)
    return collapsed


def _find_reachable(
    stations: list[CorridorStation],
    start_idx: int,
    curr_mile: float,
    max_reach_mile: float,
) -> list[int]:
    reachable: list[int] = []
    for idx in range(start_idx, len(stations)):
        mile = stations[idx].mile_marker
        if mile > max_reach_mile:
            break
        if mile > curr_mile:
            reachable.append(idx)
    return reachable


def _pick_initial_stop(
    stations: list[CorridorStation],
    max_range_miles: float,
    start_full_tank: bool,
) -> tuple[int, float]:
    if not start_full_tank:
        origin_candidates = [i for i, s in enumerate(stations) if s.mile_marker <= 50.0]
        if not origin_candidates:
            origin_candidates = [0] if stations[0].mile_marker <= max_range_miles else []
        if not origin_candidates:
            raise RouteNotFeasibleError(
                "No fuel station near origin to start trip with an empty tank."
            )
        first_idx = min(
            origin_candidates,
            key=lambda i: (stations[i].station.price, stations[i].mile_marker),
        )
        return first_idx, -stations[first_idx].mile_marker

    reachable = _find_reachable(stations, 0, 0.0, max_range_miles)
    if not reachable:
        raise RouteNotFeasibleError("No fuel stations found within the initial 500-mile range.")

    low_fuel_start = max_range_miles - LOW_FUEL_MILES
    late_window = [i for i in reachable if stations[i].mile_marker >= low_fuel_start]
    early_window = [i for i in reachable if MIN_FILL_MILES <= stations[i].mile_marker < low_fuel_start]

    best_late_price = min((stations[i].station.price for i in late_window), default=float("inf"))
    meaningful_early = [
        i for i in early_window if stations[i].station.price <= best_late_price - MIN_PRICE_SAVINGS
    ]

    if meaningful_early:
        first_idx = min(
            meaningful_early,
            key=lambda i: (stations[i].station.price, -stations[i].mile_marker),
        )
    elif late_window:
        first_idx = min(
            late_window,
            key=lambda i: (stations[i].station.price, -stations[i].mile_marker),
        )
    else:
        first_idx = min(
            reachable,
            key=lambda i: (stations[i].station.price, -stations[i].mile_marker),
        )

    return first_idx, max_range_miles - stations[first_idx].mile_marker


def _find_cheaper_target(
    stations: list[CorridorStation],
    curr_idx: int,
    curr_mile: float,
    curr_price: float,
    rem_miles: float,
    max_range_miles: float,
    total_distance_miles: float,
) -> int | None:
    cheaper_all = [
        j
        for j in range(curr_idx + 1, len(stations))
        if stations[j].mile_marker - curr_mile <= max_range_miles
        and stations[j].station.price <= curr_price - MIN_PRICE_SAVINGS
    ]
    if not cheaper_all:
        return None

    rem_to_finish = total_distance_miles - curr_mile
    cheaper_meaningful = [
        j
        for j in cheaper_all
        if (stations[j].mile_marker - curr_mile) <= rem_miles
        or (stations[j].mile_marker - curr_mile) - rem_miles >= MIN_FILL_MILES
    ]
    if rem_to_finish <= max_range_miles and not cheaper_meaningful:
        return None

    target_idx = cheaper_meaningful[0] if cheaper_meaningful else cheaper_all[0]

    for k in range(target_idx + 1, len(stations)):
        if stations[k].mile_marker - curr_mile > max_range_miles:
            break
        if stations[k].mile_marker - stations[target_idx].mile_marker < MIN_FILL_MILES:
            if stations[k].station.price <= stations[target_idx].station.price:
                target_idx = k
        else:
            break

    return target_idx


def optimize_fuel_stops(
    corridor_stations: list[CorridorStation],
    total_distance_miles: float,
    max_range_miles: float = MAX_RANGE_MILES,
    mpg: float = VEHICLE_MPG,
    start_full_tank: bool = True,
) -> OptimizationResult:
    total_gallons_used = round(total_distance_miles / mpg, 2)

    if total_distance_miles <= 0.0:
        return OptimizationResult(
            stops=[],
            total_gallons_used=0.0,
            total_gallons_purchased=0.0,
            total_fuel_cost_usd=0.0,
        )

    if start_full_tank and total_distance_miles <= max_range_miles:
        return OptimizationResult(
            stops=[],
            total_gallons_used=total_gallons_used,
            total_gallons_purchased=0.0,
            total_fuel_cost_usd=0.0,
        )

    stations = _collapse_same_mile_stations(corridor_stations)
    if not stations:
        raise RouteNotFeasibleError(
            "No fuel stations found along the route corridor to complete this trip."
        )

    stops: list[FuelStopPlan] = []
    curr_idx, rem_miles = _pick_initial_stop(stations, max_range_miles, start_full_tank)
    curr_mile = stations[curr_idx].mile_marker

    while True:
        curr_station = stations[curr_idx]
        curr_price = curr_station.station.price
        rem_to_finish = total_distance_miles - curr_mile

        cheaper_idx = _find_cheaper_target(
            stations=stations,
            curr_idx=curr_idx,
            curr_mile=curr_mile,
            curr_price=curr_price,
            rem_miles=rem_miles,
            max_range_miles=max_range_miles,
            total_distance_miles=total_distance_miles,
        )

        if cheaper_idx is not None:
            target_mile = stations[cheaper_idx].mile_marker
            needed = max(0.0, (target_mile - curr_mile) - rem_miles)
            if needed > 1e-6:
                min_fill = min(MIN_FILL_MILES, max_range_miles - rem_miles)
                max_needed_for_trip = max(0.0, rem_to_finish - rem_miles)
                buy_miles = min(max(needed, min_fill), max_needed_for_trip)
                gallons = buy_miles / mpg
                stops.append(
                    FuelStopPlan(
                        stop_number=len(stops) + 1,
                        station=curr_station,
                        gallons_filled=round(gallons, 3),
                        stop_cost_usd=round(gallons * curr_price, 2),
                    )
                )
                rem_miles += buy_miles

            rem_miles -= target_mile - curr_mile
            curr_idx = cheaper_idx
            curr_mile = target_mile
            continue

        if rem_to_finish <= max_range_miles:
            buy_miles = max(0.0, rem_to_finish - rem_miles)
            if buy_miles > 1e-6:
                gallons = buy_miles / mpg
                stops.append(
                    FuelStopPlan(
                        stop_number=len(stops) + 1,
                        station=curr_station,
                        gallons_filled=round(gallons, 3),
                        stop_cost_usd=round(gallons * curr_price, 2),
                    )
                )
            break

        reachable_ahead = _find_reachable(
            stations,
            curr_idx + 1,
            curr_mile,
            curr_mile + max_range_miles,
        )
        if not reachable_ahead:
            raise RouteNotFeasibleError(
                f"No fuel stations available between mile {curr_mile:.1f} and "
                f"mile {curr_mile + max_range_miles:.1f}."
            )

        buy_miles = max(0.0, max_range_miles - rem_miles)
        if buy_miles > 1e-6:
            gallons = buy_miles / mpg
            stops.append(
                FuelStopPlan(
                    stop_number=len(stops) + 1,
                    station=curr_station,
                    gallons_filled=round(gallons, 3),
                    stop_cost_usd=round(gallons * curr_price, 2),
                )
            )
            rem_miles += buy_miles

        low_fuel_target = max_range_miles - LOW_FUEL_MILES
        late_window = [i for i in reachable_ahead if stations[i].mile_marker - curr_mile >= low_fuel_target]
        mid_window = [i for i in reachable_ahead if stations[i].mile_marker - curr_mile >= MIN_FILL_MILES]
        pool = late_window or mid_window or reachable_ahead
        next_idx = min(pool, key=lambda i: (stations[i].station.price, -stations[i].mile_marker))

        rem_miles -= stations[next_idx].mile_marker - curr_mile
        curr_idx = next_idx
        curr_mile = stations[next_idx].mile_marker

    total_purchased = round(sum(s.gallons_filled for s in stops), 2)
    total_cost = round(sum(s.stop_cost_usd for s in stops), 2)

    return OptimizationResult(
        stops=stops,
        total_gallons_used=total_gallons_used,
        total_gallons_purchased=total_purchased,
        total_fuel_cost_usd=total_cost,
    )
