"""Spatial data model (the "Model" in MVC).

Geometry types used (all SRID 4326 / WGS 84):

* ``Scenario.base`` / ``Scenario.target``  -> Point
* ``Scenario.extent``                       -> Polygon  (the georeferenced grid)
* ``ScenarioFeature.geom``                  -> Polygon  (one square per obstacle/hazard cell)
* ``Run.trajectory``                        -> LineString
* ``RunStep.position``                      -> Point
* ``RoverStation.position``                 -> Point    (where a rover is parked)
* ``Incident.location`` / ``Incident.route`` -> Point / LineString  (a reported emergency and the dispatched route)

Every geometry column has a GiST spatial index (GeoDjango's default,
``spatial_index=True``).  ``Scenario.base`` additionally gets a *geography*
functional index in migration 0002, used by the proximity search.
"""
from django.conf import settings
from django.contrib.gis.db import models
from django.core.validators import MaxValueValidator, MinValueValidator

from .simulation import geo


class Scenario(models.Model):
    """A georeferenced disaster-response scenario on a square grid of cells."""

    class Type(models.TextChoices):
        EARTHQUAKE = "earthquake", "Earthquake"
        WILDFIRE = "wildfire", "Wildfire"
        FLOOD = "flood", "Flood"
        INDUSTRIAL = "industrial", "Industrial accident"

    class HazardSource(models.TextChoices):
        SIMULATED = "simulated", "Seeded simulation"
        OSM = "osm", "OpenStreetMap (Overpass)"

    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    # Where the obstacle/hazard cells came from: a random-but-reproducible generator, or real OSM features.
    hazard_source = models.CharField(max_length=10, choices=HazardSource.choices, default=HazardSource.SIMULATED)
    scenario_type = models.CharField(max_length=20, choices=Type.choices, default=Type.EARTHQUAKE)

    # Reproducibility: (seed, scenario_type, grid_size, initial_battery) always
    # regenerates the same grid.
    seed = models.PositiveIntegerField()
    grid_size = models.PositiveSmallIntegerField(
        default=15, validators=[MinValueValidator(5), MaxValueValidator(40)]
    )
    cell_size_m = models.FloatField(
        default=25.0, validators=[MinValueValidator(5.0), MaxValueValidator(200.0)]
    )
    initial_battery = models.FloatField(
        default=120.0, validators=[MinValueValidator(20.0), MaxValueValidator(1000.0)]
    )
    comm_radius_cells = models.FloatField(
        default=8.0, validators=[MinValueValidator(1.0), MaxValueValidator(60.0)]
    )
    max_steps = models.PositiveIntegerField(
        default=250, validators=[MinValueValidator(10), MaxValueValidator(2000)]
    )

    # Where the grid sits on the Earth.  The grid itself is just cell numbers (x, y); these geometry
    # fields place it on the map.  The base and target are stored once, as points (the centre of their
    # cell); ``base_cell`` and ``target_cell`` below work the cell numbers out from them.
    origin = models.PointField(srid=4326, help_text="South-west corner of the grid")
    base = models.PointField(srid=4326)
    target = models.PointField(srid=4326)
    extent = models.PolygonField(srid=4326)

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="scenarios",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "rover_scenario"   # every table is named rover_* (Django would default to missions_scenario)
        ordering = ["-created_at", "-id"]
        # Database-level rules: bad data is rejected even if it bypasses Django's own validators.
        # One range rule per setting, the same limits as the validators above.
        constraints = [
            models.CheckConstraint(condition=models.Q(grid_size__gte=5, grid_size__lte=40), name="scenario_grid_size_range"),
            models.CheckConstraint(condition=models.Q(cell_size_m__gte=5, cell_size_m__lte=200), name="scenario_cell_size_range"),
            models.CheckConstraint(
                condition=models.Q(initial_battery__gte=20, initial_battery__lte=1000), name="scenario_battery_range"
            ),
            models.CheckConstraint(
                condition=models.Q(comm_radius_cells__gte=1, comm_radius_cells__lte=60), name="scenario_comm_radius_range"
            ),
            models.CheckConstraint(condition=models.Q(max_steps__gte=10, max_steps__lte=2000), name="scenario_max_steps_range"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.get_scenario_type_display()}, seed {self.seed})"

    def _cell_of(self, point) -> tuple[int, int]:
        """The grid cell ``(x, y)`` that contains ``point`` (the reverse of placing a cell on the map)."""
        return geo.cell_at(self.origin.x, self.origin.y, self.cell_size_m, self.grid_size, point.x, point.y)

    @property
    def base_cell(self) -> tuple[int, int]:
        """Grid cell of the base station, derived from the ``base`` point so the two can never disagree."""
        return self._cell_of(self.base)

    @property
    def target_cell(self) -> tuple[int, int]:
        """Grid cell of the target, derived from the ``target`` point."""
        return self._cell_of(self.target)


class ScenarioFeature(models.Model):
    """One grid cell that is an obstacle (impassable) or hazard (passable, costly)."""

    class Kind(models.TextChoices):
        OBSTACLE = "obstacle", "Obstacle"
        HAZARD = "hazard", "Hazard"

    scenario = models.ForeignKey(Scenario, on_delete=models.CASCADE, related_name="features")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    cell_x = models.PositiveSmallIntegerField()
    cell_y = models.PositiveSmallIntegerField()
    # The cell drawn as a square polygon on the map; also what Q1 (nearest) and Q2 (intersection) query.
    geom = models.PolygonField(srid=4326)
    cost_multiplier = models.FloatField(default=1.0)

    class Meta:
        db_table = "rover_hazards"   # holds both hazard and obstacle cells (the "kind" column says which)
        ordering = ["scenario_id", "kind", "cell_y", "cell_x"]
        constraints = [
            models.UniqueConstraint(fields=["scenario", "cell_x", "cell_y"], name="feature_unique_cell"),
            models.CheckConstraint(condition=models.Q(cost_multiplier__gt=0), name="feature_cost_positive"),
        ]
        indexes = [models.Index(fields=["scenario", "kind"], name="feature_scenario_kind_idx")]

    def __str__(self) -> str:
        return f"{self.kind} ({self.cell_x},{self.cell_y})"


class Run(models.Model):
    """One episode of one agent on one scenario."""

    class Outcome(models.TextChoices):
        SUCCESS = "success", "Mission success"
        BATTERY_DEPLETED = "battery_depleted", "Battery depleted"
        TIMEOUT = "timeout", "Timed out"
        INCOMPLETE = "incomplete", "Incomplete"

    class Agent(models.TextChoices):
        ASTAR = "astar", "A*"      # the only agent today; add a member here (and in simulation/agents.py) to add another

    class Source(models.TextChoices):
        BUILTIN = "builtin", "Built-in baseline"   # the only source today: runs are always made by our own A* agent

    scenario = models.ForeignKey(Scenario, on_delete=models.CASCADE, related_name="runs")
    agent = models.CharField(max_length=20, choices=Agent.choices, help_text="Which agent drove this route")
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.BUILTIN)
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    # Convenience flags derived from the route; stored as columns so SQL can filter and count them.
    success = models.BooleanField(default=False)
    target_found = models.BooleanField(default=False)
    returned_to_base = models.BooleanField(default=False)
    steps = models.PositiveIntegerField()
    collisions = models.PositiveIntegerField(default=0)
    battery_remaining = models.FloatField()
    # The whole route as one LineString: used by ST_Length and ST_Intersection (Q2).
    # The individual points live in RunStep.
    trajectory = models.LineStringField(srid=4326)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="runs",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "rover_route"   # one row per route the rover drove (Django would default to missions_run)
        ordering = ["scenario_id", "id"]
        indexes = [models.Index(fields=["scenario", "agent"], name="run_scenario_agent_idx")]
        constraints = [
            models.CheckConstraint(condition=models.Q(battery_remaining__gte=0), name="run_battery_not_negative"),
            # The flag column and the outcome column must always tell the same story.
            models.CheckConstraint(
                condition=models.Q(success=True, outcome="success") | (models.Q(success=False) & ~models.Q(outcome="success")),
                name="run_success_matches_outcome",
            ),
            # A mission only succeeds by finding the target and getting back to base.
            models.CheckConstraint(
                condition=models.Q(success=False) | models.Q(target_found=True, returned_to_base=True),
                name="run_success_needs_round_trip",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.agent} on scenario {self.scenario_id}: {self.outcome}"


class RunStep(models.Model):
    """The rover's position and battery after each step (step 0 = at base)."""

    run = models.ForeignKey(Run, on_delete=models.CASCADE, related_name="step_set")
    step_index = models.PositiveIntegerField()
    cell_x = models.PositiveSmallIntegerField()
    cell_y = models.PositiveSmallIntegerField()
    # One Point per step: used for the per-step queries, comm uptime (Q3) and return range (Q4).
    position = models.PointField(srid=4326)
    battery = models.FloatField()
    action = models.CharField(max_length=1, blank=True, help_text="N/S/E/W; blank for step 0")

    class Meta:
        db_table = "rover_route_step"   # one row per step of a route
        ordering = ["run_id", "step_index"]
        constraints = [
            models.UniqueConstraint(fields=["run", "step_index"], name="runstep_unique_index"),
            models.CheckConstraint(condition=models.Q(battery__gte=0), name="runstep_battery_not_negative"),
        ]

    def __str__(self) -> str:
        return f"run {self.run_id} step {self.step_index}"


class OsmSnapshot(models.Model):
    """A saved Overpass answer for one disaster type and grid area.

    The public Overpass servers are free and sometimes overloaded.  Every successful download is kept here, so
    creating a scenario at a place you have used before is instant, and still works when the servers are down.
    """

    scenario_type = models.CharField(max_length=20)
    bbox_key = models.CharField(max_length=80, help_text="south,west,north,east rounded to 5 decimals")
    elements = models.JSONField()
    fetched_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "osm_snapshot"
        constraints = [models.UniqueConstraint(fields=["scenario_type", "bbox_key"], name="osm_snapshot_unique_area")]

    def __str__(self) -> str:
        return f"{self.scenario_type} @ {self.bbox_key} ({len(self.elements)} elements)"


class RoverStation(models.Model):
    """A parked rover.  Each scenario has several, and each one is equipped for one kind of emergency."""

    class Specialty(models.TextChoices):
        GENERAL = "general", "General purpose"
        WATER = "water", "Water rescue"
        FIRE = "fire", "Fire response"
        HAZMAT = "hazmat", "Hazmat"
        RESCUE = "rescue", "Search and rescue"

    # Which kind of rover an incident calls for.  A rover with the matching specialty is preferred;
    # a general-purpose rover is the fallback.
    SPECIALTY_FOR_INCIDENT = {
        "flood": Specialty.WATER,
        "wildfire": Specialty.FIRE,
        "industrial": Specialty.HAZMAT,
        "earthquake": Specialty.RESCUE,
    }

    scenario = models.ForeignKey(Scenario, on_delete=models.CASCADE, related_name="stations")
    code = models.CharField(max_length=8, help_text="Short rover name such as 21AB")
    specialty = models.CharField(max_length=10, choices=Specialty.choices)
    cell_x = models.PositiveSmallIntegerField()
    cell_y = models.PositiveSmallIntegerField()
    # Where the rover is parked.  Has a GiST index (GeoDjango default) and is what the dispatch query measures from.
    position = models.PointField(srid=4326)

    class Meta:
        db_table = "rover_station"
        ordering = ["scenario_id", "code"]
        constraints = [
            models.UniqueConstraint(fields=["scenario", "code"], name="station_unique_code"),
            models.UniqueConstraint(fields=["scenario", "cell_x", "cell_y"], name="station_unique_cell"),
        ]

    @property
    def label(self) -> str:
        """Display name used in messages: ``Rover 21AB``."""
        return f"Rover {self.code}"

    def __str__(self) -> str:
        return f"{self.label} ({self.get_specialty_display()})"


class Incident(models.Model):
    """An emergency reported on the map, and the rover that was dispatched to it."""

    scenario = models.ForeignKey(Scenario, on_delete=models.CASCADE, related_name="incidents")
    incident_type = models.CharField(max_length=20, choices=Scenario.Type.choices)
    required_specialty = models.CharField(max_length=10, choices=RoverStation.Specialty.choices)
    seed = models.PositiveIntegerField(help_text="Same seed on the same scenario gives the same random incident")
    cell_x = models.PositiveSmallIntegerField()
    cell_y = models.PositiveSmallIntegerField()
    location = models.PointField(srid=4326)

    # The outcome of the dispatch.  The station is kept (SET_NULL) even if it is later removed.
    station = models.ForeignKey(RoverStation, null=True, on_delete=models.SET_NULL, related_name="dispatches")
    used_fallback = models.BooleanField(default=False, help_text="No matching specialist could reach it, so a general rover went")
    distance_m = models.FloatField(help_text="Straight-line distance from the station to the incident")
    route = models.LineStringField(srid=4326, help_text="A* route from the station to the incident")
    route_length_m = models.FloatField()
    battery_cost = models.FloatField()
    eta_s = models.FloatField()
    reason = models.TextField(blank=True, help_text="Plain-English explanation of why this rover was chosen")

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="incidents",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "rover_incident"
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["scenario", "-created_at"], name="incident_scenario_created_idx")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(distance_m__gte=0, route_length_m__gte=0, battery_cost__gte=0, eta_s__gte=0),
                name="incident_measurements_not_negative",
            ),
            # required_specialty is worked out from incident_type; the database checks the two agree.
            models.CheckConstraint(
                condition=models.Q(*[
                    models.Q(incident_type=kind, required_specialty=specialty.value)
                    for kind, specialty in RoverStation.SPECIALTY_FOR_INCIDENT.items()
                ], _connector=models.Q.OR),
                name="incident_specialty_matches_type",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_incident_type_display()} at ({self.cell_x}, {self.cell_y}) on scenario {self.scenario_id}"
