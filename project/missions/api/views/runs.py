"""Runs: list, retrieve, delete, and the Q4 return-range analysis."""
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from missions import spatial
from missions.models import Run

from ..filters import RunFilter
from ..pagination import Pagination
from ..params import float_param
from ..permissions import IsOwnerOrStaff
from ..serializers import RunSerializer
from ..timing import ServerTimingMixin


class RunViewSet(
    ServerTimingMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin, viewsets.GenericViewSet,
):
    """List, retrieve and delete runs.  Runs are created by the built-in agents (POST .../simulate/), not directly."""

    permission_classes = [permissions.IsAuthenticatedOrReadOnly, IsOwnerOrStaff]
    pagination_class = Pagination
    serializer_class = RunSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_class = RunFilter
    queryset = Run.objects.select_related("scenario", "scenario__owner", "created_by")

    # ---- Q4: return range ------------------------------------------------------------------------
    @extend_schema(
        parameters=[OpenApiParameter("cost_per_step", OpenApiTypes.FLOAT, description="Battery cost per cell, 0.5-5 (default 1.5)")],
        responses=OpenApiTypes.OBJECT,
    )
    @action(detail=True, methods=["get"], url_path="return-range")
    def return_range(self, request, pk=None):
        """Per-step return-range analysis plus the first point of no return."""
        run = self.get_object()
        cost = float_param(request, "cost_per_step", required=False, default=1.5, minimum=0.5, maximum=5)
        rows = spatial.return_range(run.id, cost)
        return Response({
            "run_id": run.id, "cost_per_step": cost,
            "point_of_no_return": spatial.first_point_of_no_return(rows),
            "steps": rows,
        })
