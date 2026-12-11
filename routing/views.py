from urllib.parse import urlencode
from django.shortcuts import render
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from routing.models import FuelStation
from routing.serializers import RoutePlanRequestSerializer
from routing.services.geocoder import LocationValidationError, get_dropdown_cities
from routing.services.optimizer import RouteNotFeasibleError
from routing.services.osrm import RouteNotFoundError, RoutingServiceError
from routing.services.planner import plan_fuel_route


def _build_map_view_url(request, start: str, finish: str, start_full_tank: bool) -> str:
    params = {"start": start, "finish": finish}
    if not start_full_tank:
        params["start_full_tank"] = "false"
    return request.build_absolute_uri(f"/api/v1/route-map/?{urlencode(params)}")


class RoutePlanAPIView(APIView):
    def get(self, request):
        return self._handle(request, request.query_params)

    def post(self, request):
        return self._handle(request, request.data)

    def _handle(self, request, raw_input):
        serializer = RoutePlanRequestSerializer(data=raw_input)
        serializer.is_valid(raise_exception=True)

        start = serializer.validated_data["start"]
        finish = serializer.validated_data["finish"]
        start_full_tank = serializer.validated_data["start_full_tank"]

        try:
            plan = plan_fuel_route(start=start, finish=finish, start_full_tank=start_full_tank)
        except (LocationValidationError, RouteNotFoundError, RouteNotFeasibleError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except RoutingServiceError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

        plan["map_view_url"] = _build_map_view_url(request, start, finish, start_full_tank)
        return Response(plan, status=status.HTTP_200_OK)


class HealthCheckAPIView(APIView):
    def get(self, request):
        return Response(
            {
                "status": "ok",
                "stations_loaded": FuelStation.objects.count(),
            },
            status=status.HTTP_200_OK,
        )


def route_map_view(request):
    start = (request.GET.get("start") or "").strip()
    finish = (request.GET.get("finish") or "").strip()
    full_tank_raw = (request.GET.get("start_full_tank") or "true").strip().lower()
    start_full_tank = full_tank_raw not in ("false", "0", "no")

    station_cities = list(FuelStation.objects.values_list("city", "state").distinct())
    context = {
        "start": start or "Los Angeles, CA",
        "finish": finish or "New York, NY",
        "start_full_tank": start_full_tank,
        "city_picker": get_dropdown_cities(station_cities),
        "plan": None,
        "error": None,
    }

    if start and finish:
        try:
            context["plan"] = plan_fuel_route(
                start=start,
                finish=finish,
                start_full_tank=start_full_tank,
            )
            return render(request, "routing/route_map.html", context)
        except (LocationValidationError, RouteNotFoundError, RouteNotFeasibleError) as exc:
            context["error"] = str(exc)
            return render(request, "routing/route_map.html", context, status=400)
        except RoutingServiceError as exc:
            context["error"] = str(exc)
            return render(request, "routing/route_map.html", context, status=502)

    if start or finish:
        context["error"] = "Both start and finish query parameters are required."
        return render(request, "routing/route_map.html", context, status=400)

    return render(request, "routing/route_map.html", context)
