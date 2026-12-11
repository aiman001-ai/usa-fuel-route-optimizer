import os
from django.core.wsgi import get_wsgi_application
from django.db import OperationalError

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()

try:
    from routing.services.geocoder import _load_city_indexes
    from routing.services.spatial import get_station_index

    _load_city_indexes()
    get_station_index()
except OperationalError:
    pass
