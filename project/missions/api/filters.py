"""List filters, declared once with django-filter.

A ``FilterSet`` replaces the hand-written ``if params.get(...)`` blocks: each filter validates its own input (a bad
value is a 400 with the field named, never a silent empty list) and drf-spectacular reads them to document the query
parameters in Swagger.
"""
import django_filters
from django.contrib.gis.geos import Polygon
from rest_framework.exceptions import ValidationError

from missions.models import Run, Scenario


class ScenarioFilter(django_filters.FilterSet):
    type = django_filters.ChoiceFilter(field_name="scenario_type", choices=Scenario.Type.choices,
                                       help_text="earthquake, wildfire, flood or industrial")
    seed = django_filters.NumberFilter(field_name="seed", help_text="Exact seed")
    q = django_filters.CharFilter(field_name="name", lookup_expr="icontains", help_text="Name contains (case-insensitive)")
    bbox = django_filters.CharFilter(method="filter_bbox",
                                     help_text="minLng,minLat,maxLng,maxLat - scenarios whose grid intersects the box (ST_Intersects)")

    class Meta:
        model = Scenario
        fields = []

    def filter_bbox(self, queryset, name, value):
        try:
            min_x, min_y, max_x, max_y = (float(v) for v in value.split(","))
        except ValueError:
            raise ValidationError({"bbox": "Use bbox=minLng,minLat,maxLng,maxLat."})
        if not (-180 <= min_x <= max_x <= 180 and -90 <= min_y <= max_y <= 90):
            raise ValidationError({"bbox": "Longitudes must be within -180..180, latitudes within -90..90, and min <= max."})
        return queryset.filter(extent__intersects=Polygon.from_bbox((min_x, min_y, max_x, max_y)))


class RunFilter(django_filters.FilterSet):
    scenario = django_filters.NumberFilter(field_name="scenario_id", help_text="Only runs of this scenario id")
    agent = django_filters.ChoiceFilter(choices=Run.Agent.choices, help_text="Only runs by this agent (astar)")

    class Meta:
        model = Run
        fields = []
