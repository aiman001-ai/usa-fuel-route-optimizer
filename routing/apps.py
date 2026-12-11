import os
import sys
import threading
import time
from django.apps import AppConfig, apps
from django.db import OperationalError, connections


class RoutingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "routing"

    def ready(self):
        skip_commands = {"makemigrations", "migrate", "collectstatic", "flush", "load_fuel_stations", "check"}
        if any(cmd in sys.argv for cmd in skip_commands):
            return

        from routing.services.geocoder import _load_city_indexes

        _load_city_indexes()

        if "runserver" not in sys.argv:
            return
        if os.environ.get("RUN_MAIN") != "true" and "--noreload" not in sys.argv:
            return

        def _warm_spatial_index():
            while not apps.ready:
                time.sleep(0.02)
            try:
                from routing.services.spatial import get_station_index

                get_station_index()
            except OperationalError:
                pass
            finally:
                connections.close_all()

        threading.Thread(target=_warm_spatial_index, daemon=True).start()
