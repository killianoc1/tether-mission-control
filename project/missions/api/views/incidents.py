"""Rover stations and emergency dispatch endpoints of a scenario (Q9).  A mixin for ``ScenarioViewSet``."""
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from missions import dispatch
from missions.simulation import persistence

from ..exceptions import NoRoverAvailable
from ..params import float_param
from ..serializers import IncidentCreateSerializer, IncidentSerializer, RoverStationSerializer


class DispatchMixin:
    @extend_schema(responses=RoverStationSerializer(many=True))
    @action(detail=True, methods=["get"])
    def stations(self, request, pk=None):
        """``GET /api/scenarios/{id}/stations/`` - where the rovers are parked, as GeoJSON points.

        Scenarios created before stations existed get theirs on the first request (see ``ensure_stations``).
        """
        scenario = self.get_object()
        return Response(RoverStationSerializer(persistence.ensure_stations(scenario), many=True).data)

    @extend_schema(
        methods=["GET"], responses=IncidentSerializer(many=True),
        parameters=[OpenApiParameter("limit", OpenApiTypes.INT, description="How many recent incidents (1-50, default 10)")],
    )
    @extend_schema(methods=["POST"], request=IncidentCreateSerializer, responses={201: IncidentSerializer})
    @extend_schema(methods=["DELETE"], responses={204: None})
    @action(detail=True, methods=["get", "post", "delete"])
    def incidents(self, request, pk=None):
        """The scenario's incidents.

        * ``GET``    - the most recent ones, newest first.
        * ``POST``   - report an emergency (random unless ``lng``/``lat`` are given) and dispatch the nearest capable rover.
          Any signed-in user may do this: it adds a record, it does not change the scenario.  400 if the spot is
          impossible, 409 if no rover can reach it.
        * ``DELETE`` - clear the scenario's incident history (owner or staff only).
        """
        if request.method == "GET":
            return self._recent_incidents(request, pk)
        if request.method == "DELETE":
            scenario = self.get_object()   # runs IsOwnerOrStaff
            scenario.incidents.all().delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        return self._report_incident(request, pk)

    def _recent_incidents(self, request, pk):
        limit = int(float_param(request, "limit", required=False, default=10, minimum=1, maximum=50))
        scenario = get_object_or_404(self.get_queryset(), pk=pk)
        recent = scenario.incidents.select_related("station")[:limit]
        return Response(IncidentSerializer(recent, many=True).data)

    def _report_incident(self, request, pk):
        scenario = get_object_or_404(self.get_queryset(), pk=pk)   # no owner check: anyone signed in may report one
        serializer = IncidentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            incident = dispatch.dispatch_incident(scenario, user=request.user, **serializer.validated_data)
        except dispatch.InvalidIncident as exc:
            raise ValidationError({"non_field_errors": [str(exc)]})
        except dispatch.NoRoverAvailable as exc:
            raise NoRoverAvailable(str(exc))
        return Response(IncidentSerializer(incident).data, status=status.HTTP_201_CREATED)
