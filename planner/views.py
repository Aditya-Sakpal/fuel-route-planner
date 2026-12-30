from urllib.parse import urlencode

from django.urls import reverse
from django.views.generic import TemplateView
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RouteRequestSerializer
from .services.geocoding import GeocodingUnavailable, LocationError
from .services.planner import PlanError, plan_trip
from .services.routing import NoRouteFound, RoutingError


class RoutePlanView(APIView):
    """Plan the cheapest fuel stops for a drive between two US locations.

    ``GET /api/route/?start=New York, NY&finish=Los Angeles, CA`` or ``POST``
    the same two fields as JSON. Returns the route, the fuel stops with how
    much to buy at each, and the total fuel cost.
    """

    def get(self, request):
        return self._plan(request, request.query_params)

    def post(self, request):
        return self._plan(request, request.data)

    def _plan(self, request, data):
        serializer = RouteRequestSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        start, finish = serializer.validated_data["start"], serializer.validated_data["finish"]
        try:
            plan = plan_trip(start, finish)
        except LocationError as error:
            return _error(status.HTTP_400_BAD_REQUEST, "invalid_location", error)
        except (PlanError, NoRouteFound) as error:
            return _error(status.HTTP_422_UNPROCESSABLE_ENTITY, "no_plan", error)
        except (RoutingError, GeocodingUnavailable) as error:
            return _error(status.HTTP_502_BAD_GATEWAY, "upstream_unavailable", error)

        query = urlencode({"start": start, "finish": finish})
        plan["map_url"] = request.build_absolute_uri(f"{reverse('planner:map')}?{query}")
        return Response(plan)


def _error(status_code: int, code: str, error: Exception) -> Response:
    return Response({"error": {"code": code, "message": str(error)}}, status=status_code)


class MapView(TemplateView):
    """Interactive map that draws whatever ``/api/route/`` returns."""

    template_name = "planner/map.html"
