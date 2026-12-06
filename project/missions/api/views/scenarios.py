"""Scenario CRUD plus the map-drawing and simulation endpoints.

The spatial analysis actions live in ``analysis.py`` and the dispatch actions in ``incidents.py``; this class only
composes them.  Validation lives in serializers, business logic in ``missions.simulation``.
"""
import json

from django.db.models import Count, Q
from django.http import HttpResponse
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from missions import spatial, thumbnails
from missions.models import Run, RunStep, Scenario
from missions.simulation import persistence

from ..filters import ScenarioFilter
from ..pagination import Pagination
from ..permissions import IsOwnerOrStaff
from ..serializers import (
    RunSerializer, ScenarioCreateSerializer, ScenarioSerializer, ScenarioUpdateSerializer, SimulateSerializer,
)
from ..timing import ServerTimingMixin
from .analysis import SpatialAnalysisMixin
from .incidents import DispatchMixin


@extend_schema_view(
    create=extend_schema(request=ScenarioCreateSerializer, responses={201: ScenarioSerializer}),
    partial_update=extend_schema(request=ScenarioUpdateSerializer, responses=ScenarioSerializer),
)
class ScenarioViewSet(ServerTimingMixin, SpatialAnalysisMixin, DispatchMixin, viewsets.ModelViewSet):
    """CRUD for scenarios, map layers, replay data and the A* simulation."""

    permission_classes = [permissions.IsAuthenticatedOrReadOnly, IsOwnerOrStaff]
    pagination_class = Pagination
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    filter_backends = [DjangoFilterBackend]
    filterset_class = ScenarioFilter

    def get_queryset(self):
        """Scenarios with run/obstacle/hazard counts added (the URL filters are applied by ``ScenarioFilter``)."""
        return Scenario.objects.select_related("owner").annotate(
            run_count=Count("runs", distinct=True),
            obstacle_count=Count("features", filter=Q(features__kind="obstacle"), distinct=True),
            hazard_count=Count("features", filter=Q(features__kind="hazard"), distinct=True),
        ).order_by("-created_at", "-id")  # explicit: aggregation drops Meta.ordering

    def get_serializer_class(self):
        """Pick the serializer per action: write models for create and update, the GeoJSON one for reads."""
        if self.action == "create":
            return ScenarioCreateSerializer
        if self.action == "partial_update":
            return ScenarioUpdateSerializer
        return ScenarioSerializer

    def create(self, request, *args, **kwargs):
        serializer = ScenarioCreateSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        scenario = serializer.save()
        read = ScenarioSerializer(self.get_queryset().get(pk=scenario.pk), context={"request": request})
        return Response(read.data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = ScenarioUpdateSerializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        read = ScenarioSerializer(self.get_queryset().get(pk=instance.pk), context={"request": request})
        return Response(read.data)

    # ---- dashboard preview image -----------------------------------------------
    @extend_schema(responses={(200, "image/svg+xml"): OpenApiTypes.BINARY})
    @action(detail=True, methods=["get"])
    def thumbnail(self, request, pk=None):
        """``GET /api/scenarios/{id}/thumbnail/`` - a small SVG of the grid with its hazards, obstacles and route."""
        scenario = self.get_object()
        cells = {"obstacle": [], "hazard": []}
        for kind, x, y in scenario.features.values_list("kind", "cell_x", "cell_y"):
            cells[kind].append((x, y))
        first_run = scenario.runs.order_by("id").values_list("id", flat=True).first()
        route = list(RunStep.objects.filter(run_id=first_run).order_by("step_index").values_list("cell_x", "cell_y")) if first_run else []
        svg = thumbnails.build_svg(
            scenario.grid_size, cells["obstacle"], cells["hazard"], route,
            scenario.base_cell, scenario.target_cell,
            title=f"{scenario.name}: hazards, obstacles and rover route",
        )
        response = HttpResponse(svg, content_type="image/svg+xml")
        response["Cache-Control"] = "public, max-age=60"
        return response

    # ---- map layers ------------------------------------------------------------
    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"])
    def layers(self, request, pk=None):
        """All geometry needed to draw a scenario: grid, base, target, obstacles, hazards, coverage zone."""
        scenario = self.get_object()
        collections = {"obstacle": [], "hazard": []}
        for f in scenario.features.all():
            collections[f.kind].append({
                "type": "Feature", "geometry": json.loads(f.geom.geojson),
                "properties": {"id": f.id, "kind": f.kind, "cell_x": f.cell_x, "cell_y": f.cell_y,
                               "cost_multiplier": f.cost_multiplier},
            })
        return Response({
            "scenario": {
                "id": scenario.id, "name": scenario.name, "scenario_type": scenario.scenario_type,
                "seed": scenario.seed, "grid_size": scenario.grid_size, "cell_size_m": scenario.cell_size_m,
                "initial_battery": scenario.initial_battery, "comm_radius_cells": scenario.comm_radius_cells,
                "max_steps": scenario.max_steps, "description": scenario.description,
            },
            "extent": json.loads(scenario.extent.geojson),
            "base": json.loads(scenario.base.geojson),
            "target": json.loads(scenario.target.geojson),
            "obstacles": {"type": "FeatureCollection", "features": collections["obstacle"]},
            "hazards": {"type": "FeatureCollection", "features": collections["hazard"]},
            "coverage": spatial.coverage_zone(scenario.id),
        })

    # ---- replay data ------------------------------------------------------------------
    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"])
    def replay(self, request, pk=None):
        """Compact per-step positions for every run, for the map's replay slider."""
        scenario = self.get_object()
        out = []
        for run in scenario.runs.all():
            positions = [
                [round(s.position.x, 7), round(s.position.y, 7), s.battery, s.cell_x, s.cell_y]
                for s in run.step_set.all()
            ]
            out.append({"run_id": run.id, "agent": run.agent, "success": run.success,
                        "outcome": run.outcome, "positions": positions})
        return Response(out)

    # ---- run the built-in rover ---------------------------------------------------------
    @extend_schema(request=SimulateSerializer, responses={201: RunSerializer(many=True)})
    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated, IsOwnerOrStaff])
    def simulate(self, request, pk=None):
        """``POST /api/scenarios/{id}/simulate/`` - run the A* rover on this scenario."""
        scenario = self.get_object()
        serializer = SimulateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data["replace"]:
            scenario.runs.filter(source=Run.Source.BUILTIN, agent__in=data["agents"]).delete()
        runs = persistence.simulate_builtin(
            scenario, agents=data["agents"], user=request.user, episode_seed=data.get("episode_seed"),
        )
        return Response(RunSerializer(runs, many=True).data, status=status.HTTP_201_CREATED)
