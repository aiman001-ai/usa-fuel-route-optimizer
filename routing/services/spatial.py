from __future__ import annotations

from dataclasses import dataclass
import threading
import numpy as np
from django.db import connection
from scipy.spatial import KDTree
from routing.models import FuelStation
from routing.services.osrm import EARTH_RADIUS_MILES


@dataclass(frozen=True)
class StationRecord:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    price: float
    latitude: float
    longitude: float


@dataclass(frozen=True)
class CorridorStation:
    station: StationRecord
    mile_marker: float
    detour_miles: float


class StationSpatialIndex:
    def __init__(self, records: list[StationRecord], xyz: np.ndarray, tree: KDTree, signature: tuple):
        self.records = records
        self.xyz = xyz
        self.tree = tree
        self.signature = signature


_INDEX_LOCK = threading.Lock()
_CACHED_INDEX: StationSpatialIndex | None = None


def to_cartesian(latitudes: np.ndarray, longitudes: np.ndarray) -> np.ndarray:
    lat_r = np.radians(latitudes)
    lon_r = np.radians(longitudes)
    cos_lat = np.cos(lat_r)
    return np.column_stack([
        EARTH_RADIUS_MILES * cos_lat * np.cos(lon_r),
        EARTH_RADIUS_MILES * cos_lat * np.sin(lon_r),
        EARTH_RADIUS_MILES * np.sin(lat_r),
    ])


def invalidate_station_index() -> None:
    global _CACHED_INDEX
    with _INDEX_LOCK:
        _CACHED_INDEX = None


def get_station_index() -> StationSpatialIndex:
    global _CACHED_INDEX
    db_name = str(connection.settings_dict.get("NAME", ""))
    count = FuelStation.objects.count()
    sig = (db_name, count)

    if _CACHED_INDEX is not None and _CACHED_INDEX.signature == sig:
        return _CACHED_INDEX

    with _INDEX_LOCK:
        if _CACHED_INDEX is not None and _CACHED_INDEX.signature == sig:
            return _CACHED_INDEX

        rows = list(
            FuelStation.objects.values_list(
                "opis_id",
                "name",
                "address",
                "city",
                "state",
                "retail_price",
                "latitude",
                "longitude",
            )
        )
        records = [
            StationRecord(
                opis_id=row[0],
                name=row[1],
                address=row[2],
                city=row[3],
                state=row[4],
                price=float(row[5]),
                latitude=float(row[6]),
                longitude=float(row[7]),
            )
            for row in rows
        ]

        if records:
            lats = np.array([r.latitude for r in records], dtype=np.float64)
            lons = np.array([r.longitude for r in records], dtype=np.float64)
            xyz = to_cartesian(lats, lons)
        else:
            xyz = np.empty((0, 3), dtype=np.float64)

        tree = KDTree(xyz) if len(xyz) else KDTree(np.zeros((1, 3), dtype=np.float64))
        _CACHED_INDEX = StationSpatialIndex(records=records, xyz=xyz, tree=tree, signature=sig)
        return _CACHED_INDEX


def _sample_route(
    coords_lon_lat: np.ndarray,
    cum_miles: np.ndarray,
    min_step_miles: float = 0.5,
    max_step_miles: float = 2.0,
) -> tuple[np.ndarray, np.ndarray]:
    n = len(coords_lon_lat)
    if n < 2:
        return coords_lon_lat, cum_miles

    keep = [0]
    last_mile = cum_miles[0]
    for i in range(1, n - 1):
        if cum_miles[i] - last_mile >= min_step_miles:
            keep.append(i)
            last_mile = cum_miles[i]
    keep.append(n - 1)

    sampled_coords = coords_lon_lat[keep]
    sampled_miles = cum_miles[keep]

    seg_lens = np.diff(sampled_miles)
    if np.all(seg_lens <= max_step_miles):
        return sampled_coords, sampled_miles

    pts_out = [sampled_coords[0:1]]
    miles_out = [sampled_miles[0:1]]

    for i, seg_len in enumerate(seg_lens):
        if seg_len <= max_step_miles:
            pts_out.append(sampled_coords[i + 1 : i + 2])
            miles_out.append(sampled_miles[i + 1 : i + 2])
            continue

        steps = int(np.ceil(seg_len / max_step_miles))
        fracs = np.linspace(0.0, 1.0, steps + 1)[1:]
        p0 = sampled_coords[i]
        p1 = sampled_coords[i + 1]
        m0 = sampled_miles[i]
        m1 = sampled_miles[i + 1]
        pts_out.append(p0 + fracs[:, None] * (p1 - p0))
        miles_out.append(m0 + fracs * (m1 - m0))

    return np.vstack(pts_out), np.concatenate(miles_out)


def find_corridor_stations(
    coords_lon_lat: np.ndarray,
    cum_miles: np.ndarray,
    corridor_miles: float = 10.0,
) -> list[CorridorStation]:
    index = get_station_index()
    if not index.records:
        return []

    sample_coords, sample_miles = _sample_route(coords_lon_lat, cum_miles)
    route_xyz = to_cartesian(sample_coords[:, 1], sample_coords[:, 0])

    # Search slightly wider than corridor_miles on 3D chord to account for 0.5-mile
    # route sampling, then filter by exact nearest distance to the sampled route.
    hits = index.tree.query_ball_point(route_xyz, r=corridor_miles + 0.3)
    candidate_ids = sorted({idx for group in hits for idx in group})
    if not candidate_ids:
        return []

    route_tree = KDTree(route_xyz)
    cand_xyz = index.xyz[candidate_ids]
    distances, nearest_route_idx = route_tree.query(cand_xyz)

    corridor: list[CorridorStation] = []
    for pos, station_idx in enumerate(candidate_ids):
        detour = float(distances[pos])
        if detour <= corridor_miles:
            corridor.append(
                CorridorStation(
                    station=index.records[station_idx],
                    mile_marker=float(sample_miles[nearest_route_idx[pos]]),
                    detour_miles=detour,
                )
            )

    corridor.sort(key=lambda item: (item.mile_marker, item.station.price, item.station.opis_id))
    return corridor
