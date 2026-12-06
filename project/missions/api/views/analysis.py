"""Spatial analysis endpoints of a scenario (Q1, Q2/Q3, Q5, Q6, Q7, Q8).

A mixin for ``ScenarioViewSet``: each action reads and validates its parameters, then hands the work to
``missions.spatial``.  No SQL and no geometry maths lives here.
"""
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from missions import spatial
from missions.models import ScenarioFeature

from ..params import LAT, LNG, float_param, lng_lat


class SpatialAnalysisMixin:
    # ---- Q5: scenarios near a point ------------------------------------------
    @extend_schema(
        parameters=[LNG, LAT, OpenApiParameter("radius_km", OpenApiTypes.FLOAT, description="Search radius in km (default 25)")],
        responses=OpenApiTypes.OBJECT,
    )
    @action(detail=False, methods=["get"])
    def nearby(self, request):
        """``GET /api/scenarios/nearby/?lng=&lat=&radius_km=25`` - scenarios whose base is within the radius."""
        lng, lat = lng_lat(request)
        radius_km = float_param(request, "radius_km", required=False, default=25.0, minimum=0.01, maximum=20000)
        return Response(spatial.scenarios_near(lng, lat, radius_km * 1000))

    # ---- Q1: nearest features ----------------------------------------------------
    @extend_schema(
        parameters=[LNG, LAT,
                    OpenApiParameter("kind", OpenApiTypes.STR, enum=["obstacle", "hazard"], description="Only this kind"),
                    OpenApiParameter("limit", OpenApiTypes.INT, description="How many to return (1-25, default 3)")],
        responses=OpenApiTypes.OBJECT,
    )
    @action(detail=True, methods=["get"])
    def nearest(self, request, pk=None):
        """``GET /api/scenarios/{id}/nearest/?lng=&lat=&kind=hazard&limit=3``"""
        scenario = self.get_object()
        lng, lat = lng_lat(request)
        kind = request.query_params.get("kind") or None
        if kind not in (None, *ScenarioFeature.Kind.values):
            raise ValidationError({"kind": "Must be 'obstacle' or 'hazard'."})
        limit = int(float_param(request, "limit", required=False, default=3, minimum=1, maximum=25))
        return Response(spatial.nearest_features(scenario.id, lng, lat, kind, limit))

    # ---- Q6: hazard clusters ------------------------------------------------------------
    @extend_schema(
        parameters=[OpenApiParameter("gap_cells", OpenApiTypes.FLOAT,
                                     description="Hazard cells closer than this many cells join one zone (0.1-5, default 1)")],
        responses=OpenApiTypes.OBJECT,
    )
    @action(detail=True, methods=["get"], url_path="hazard-clusters")
    def hazard_clusters(self, request, pk=None):
        """``GET /api/scenarios/{id}/hazard-clusters/?gap_cells=1`` - contiguous danger zones (DBSCAN) as GeoJSON."""
        scenario = self.get_object()
        gap = float_param(request, "gap_cells", required=False, default=1.0, minimum=0.1, maximum=5)
        return Response(spatial.hazard_clusters(scenario.id, gap))

    # ---- Q7: safe coverage -----------------------------------------------------------------
    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"], url_path="safe-coverage")
    def safe_coverage(self, request, pk=None):
        """``GET /api/scenarios/{id}/safe-coverage/`` - radio coverage minus hazards and obstacles (area in m2)."""
        scenario = self.get_object()
        return Response(spatial.safe_coverage(scenario.id))

    # ---- Q8: geofence check for a GPS position ------------------------------------------------
    @extend_schema(parameters=[LNG, LAT], responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"], url_path="location-check")
    def location_check(self, request, pk=None):
        """``GET /api/scenarios/{id}/location-check/?lng=&lat=`` - is this position safe? (status, distances, bearing)"""
        scenario = self.get_object()
        lng, lat = lng_lat(request)
        return Response(spatial.location_check(scenario.id, lng, lat))

    # ---- Q2 + Q3: per-run spatial metrics ----------------------------------------------
    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"])
    def metrics(self, request, pk=None):
        """Path length, hazard exposure and communication uptime for every run (computed in PostGIS)."""
        scenario = self.get_object()
        return Response(spatial.run_metrics(scenario.id))
