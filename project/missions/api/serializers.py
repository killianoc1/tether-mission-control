"""Serializers: validation on the way in, GeoJSON on the way out."""
import json

from django.db import transaction
from rest_framework import serializers
from rest_framework_gis.serializers import GeoFeatureModelSerializer

from missions.models import Incident, RoverStation, Run, Scenario
from missions.simulation import persistence
from missions.simulation.agents import AGENTS
from missions.simulation.osm import OverpassError

from .exceptions import UpstreamUnavailable


class ScenarioSerializer(GeoFeatureModelSerializer):
    """Read serializer: a GeoJSON Feature whose geometry is the base station."""

    run_count = serializers.IntegerField(read_only=True, default=0)
    obstacle_count = serializers.IntegerField(read_only=True, default=0)
    hazard_count = serializers.IntegerField(read_only=True, default=0)
    owner = serializers.StringRelatedField()
    base_cell = serializers.ListField(child=serializers.IntegerField(), read_only=True)      # [x, y], worked out from the base point
    target_cell = serializers.ListField(child=serializers.IntegerField(), read_only=True)
    scenario_type_label = serializers.CharField(source="get_scenario_type_display", read_only=True)

    class Meta:
        model = Scenario
        geo_field = "base"
        fields = (
            "id", "name", "description", "scenario_type", "scenario_type_label", "hazard_source", "seed",
            "grid_size", "cell_size_m", "initial_battery", "comm_radius_cells", "max_steps",
            "base_cell", "target_cell", "owner", "created_at",
            "run_count", "obstacle_count", "hazard_count",
        )


class ScenarioCreateSerializer(serializers.Serializer):
    """Write serializer: generates a seeded world centred on (lng, lat)."""

    name = serializers.CharField(max_length=120)
    description = serializers.CharField(required=False, allow_blank=True, max_length=2000, default="")
    scenario_type = serializers.ChoiceField(choices=Scenario.Type.choices)
    seed = serializers.IntegerField(min_value=0, max_value=2**31 - 1, required=False)
    lng = serializers.FloatField(min_value=-180, max_value=180)
    lat = serializers.FloatField(min_value=-85, max_value=85)
    grid_size = serializers.IntegerField(min_value=5, max_value=40, default=15)
    cell_size_m = serializers.FloatField(min_value=5, max_value=200, default=25.0)
    initial_battery = serializers.FloatField(min_value=20, max_value=1000, default=120.0)
    comm_radius_cells = serializers.FloatField(min_value=1, max_value=60, default=8.0)
    max_steps = serializers.IntegerField(min_value=10, max_value=2000, default=250)
    run_baselines = serializers.BooleanField(default=True, write_only=True)
    use_osm = serializers.BooleanField(
        default=False, write_only=True,
        help_text="Derive obstacles and hazards from real OpenStreetMap features (Overpass API) instead of the seeded generator.",
    )

    def validate_name(self, value):
        """Field-level validation (runs automatically for the ``name`` field): reject blank names."""
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name cannot be blank.")
        return value

    def create(self, validated_data):
        """Generate the scenario (and optionally run the baselines) in one database transaction.

        If the settings are infeasible, ``generate_world`` raises ``ValueError``; it is turned into
        a 400 response, and the transaction rolls back so no half-built scenario is saved.
        """
        run_baselines = validated_data.pop("run_baselines")
        validated_data.setdefault("seed", persistence.random_seed())
        user = self.context["request"].user
        try:
            with transaction.atomic():
                scenario = persistence.create_scenario(owner=user, **validated_data)
                if run_baselines:
                    persistence.simulate_builtin(scenario, user=user)
        except ValueError as exc:  # infeasible settings
            raise serializers.ValidationError({"non_field_errors": [str(exc)]})
        except OverpassError as exc:  # OpenStreetMap unreachable: the user's input was fine, the upstream was not
            raise UpstreamUnavailable(str(exc))
        return scenario


class ScenarioUpdateSerializer(serializers.ModelSerializer):
    """Only descriptive fields may change - geometry is derived from the seed."""

    class Meta:
        model = Scenario
        fields = ("name", "description")


class RunSerializer(GeoFeatureModelSerializer):
    """Read serializer: a GeoJSON Feature whose geometry is the trajectory LineString."""

    agent_label = serializers.CharField(source="get_agent_display", read_only=True)

    class Meta:
        model = Run
        geo_field = "trajectory"
        fields = (
            "id", "scenario", "agent", "agent_label", "source", "outcome", "success",
            "target_found", "returned_to_base", "steps", "collisions", "battery_remaining",
            "created_at",
        )


class SimulateSerializer(serializers.Serializer):
    """Options for POST /api/scenarios/{id}/simulate/: which agents to run and whether to replace old runs."""

    agents = serializers.ListField(
        child=serializers.ChoiceField(choices=AGENTS), allow_empty=False, default=list(AGENTS),
    )
    episode_seed = serializers.IntegerField(min_value=0, max_value=2**31 - 1, required=False)
    replace = serializers.BooleanField(default=False)


class RoverStationSerializer(GeoFeatureModelSerializer):
    """Read serializer: a GeoJSON Feature (a Point) for one parked rover."""

    specialty_label = serializers.CharField(source="get_specialty_display", read_only=True)
    label = serializers.CharField(read_only=True)

    class Meta:
        model = RoverStation
        geo_field = "position"
        fields = ("id", "code", "label", "specialty", "specialty_label", "cell_x", "cell_y")


class IncidentSerializer(GeoFeatureModelSerializer):
    """Read serializer: a GeoJSON Feature whose geometry is where the emergency is.

    The dispatched route rides along as a second GeoJSON geometry in ``properties.route``, and the
    chosen rover's position is in ``properties.station``, so a client can animate the dispatch without more requests.
    """

    incident_type_label = serializers.CharField(source="get_incident_type_display", read_only=True)
    station = serializers.SerializerMethodField()
    route = serializers.SerializerMethodField()

    class Meta:
        model = Incident
        geo_field = "location"
        fields = (
            "id", "scenario", "incident_type", "incident_type_label", "required_specialty", "seed",
            "cell_x", "cell_y", "station", "used_fallback", "distance_m", "route", "route_length_m",
            "battery_cost", "eta_s", "reason", "created_at",
        )

    def get_station(self, obj) -> dict | None:
        """The rover that was sent (code, specialty, cell and position), or null if it has since been removed."""
        s = obj.station
        if s is None:
            return None
        return {"id": s.id, "code": s.code, "label": s.label, "specialty": s.specialty,
                "specialty_label": s.get_specialty_display(), "lng": s.position.x, "lat": s.position.y}

    def get_route(self, obj) -> dict:
        """The A* route from the station to the incident as a GeoJSON LineString."""
        return json.loads(obj.route.geojson)


class IncidentCreateSerializer(serializers.Serializer):
    """Options for POST /api/scenarios/{id}/incidents/.  Everything is optional: no body means a random incident."""

    incident_type = serializers.ChoiceField(choices=Scenario.Type.choices, required=False)
    seed = serializers.IntegerField(min_value=0, max_value=2**31 - 1, required=False)
    lng = serializers.FloatField(min_value=-180, max_value=180, required=False)
    lat = serializers.FloatField(min_value=-85, max_value=85, required=False)

    def validate(self, attrs):
        """lng and lat only make sense together."""
        if ("lng" in attrs) != ("lat" in attrs):
            raise serializers.ValidationError("Give both lng and lat, or neither (neither means a random spot).")
        return attrs
