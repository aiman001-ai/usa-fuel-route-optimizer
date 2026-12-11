import csv
from decimal import Decimal
import json
from pathlib import Path
import time
from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from routing.models import FuelStation
from routing.services.geocoder import US_STATES, geocode_us_city
from routing.services.spatial import invalidate_station_index


class Command(BaseCommand):
    help = "Load US fuel stations from CSV, deduplicate by OPIS ID, and populate coordinates."

    def add_arguments(self, parser):
        parser.add_argument(
            "--csv",
            type=str,
            default=str(settings.FUEL_CSV_PATH),
            help="Path to the fuel prices CSV file.",
        )
        parser.add_argument(
            "--cache",
            type=str,
            default=str(settings.GEOCODED_STATIONS_PATH),
            help="Path to the pre-geocoded stations JSON cache.",
        )

    def handle(self, *args, **options):
        started = time.perf_counter()
        csv_path = Path(options["csv"])
        cache_path = Path(options["cache"])

        if not csv_path.exists():
            raise CommandError(f"CSV file not found: {csv_path}")

        geocoded_cache: dict[str, list[float]] = {}
        if cache_path.exists():
            with cache_path.open("r", encoding="utf-8") as fh:
                geocoded_cache = json.load(fh)

        deduped: dict[str, dict] = {}
        total_rows = 0
        non_us_rows = 0

        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                total_rows += 1
                state = (row.get("State") or "").strip().upper()
                if state not in US_STATES:
                    non_us_rows += 1
                    continue

                opis_raw = (row.get("OPIS Truckstop ID") or "").strip()
                price_raw = (row.get("Retail Price") or "").strip()
                if not opis_raw or not price_raw:
                    continue

                price = Decimal(price_raw)
                existing = deduped.get(opis_raw)
                if existing is None or price < existing["retail_price"]:
                    deduped[opis_raw] = {
                        "opis_id": int(opis_raw),
                        "name": (row.get("Truckstop Name") or "").strip(),
                        "address": (row.get("Address") or "").strip(),
                        "city": (row.get("City") or "").strip(),
                        "state": state,
                        "retail_price": price,
                    }

        stations_to_create: list[FuelStation] = []
        unresolved = 0

        for opis_key, data in deduped.items():
            coords = geocoded_cache.get(opis_key)
            if not coords:
                coords = geocode_us_city(data["city"], data["state"])
            if not coords:
                unresolved += 1
                continue

            stations_to_create.append(
                FuelStation(
                    opis_id=data["opis_id"],
                    name=data["name"],
                    address=data["address"],
                    city=data["city"],
                    state=data["state"],
                    retail_price=data["retail_price"],
                    latitude=float(coords[0]),
                    longitude=float(coords[1]),
                )
            )

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations_to_create, batch_size=500)

        invalidate_station_index()
        cache.clear()

        elapsed = time.perf_counter() - started
        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded {len(stations_to_create)} US fuel stations from {total_rows} rows "
                f"({non_us_rows} non-US rows filtered, {unresolved} unresolved) in {elapsed:.2f}s."
            )
        )
