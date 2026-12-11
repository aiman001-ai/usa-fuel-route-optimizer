from django.urls import path
from routing.views import HealthCheckAPIView, RoutePlanAPIView, route_map_view

urlpatterns = [
    path("route-plan/", RoutePlanAPIView.as_view(), name="route-plan"),
    path("route-map/", route_map_view, name="route-map"),
    path("health/", HealthCheckAPIView.as_view(), name="health-check"),
]
