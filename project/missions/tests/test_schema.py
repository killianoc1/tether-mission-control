"""Database design tests: the rules the schema enforces itself, even if the Python code is bypassed.

Each test goes around Django's form/serializer validation (``bulk_create`` or a direct ``create``) and checks that
PostgreSQL still refuses the bad row.  That is what a CHECK constraint is for.
"""
from django.contrib.gis.geos import LineString, Point
from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from missions.models import Incident, Run, RunStep, Scenario, ScenarioFeature
from missions.simulation import persistence
from missions.simulation.agents import AGENTS
from missions.simulation.stations import INCIDENT_TYPES


def make_scenario(**overrides):
    return persistence.create_scenario(
        **{"name": "Schema", "scenario_type": "flood", "seed": 3, "lng": -6.3, "lat": 53.1, **overrides}
    )


class TableNameTests(TestCase):
    """Every table uses the same ``rover_`` naming style."""

    def test_all_tables_are_named_consistently(self):
        names = {m._meta.db_table for m in (Scenario, ScenarioFeature, Run, RunStep, Incident)}
        self.assertEqual(names, {"rover_scenario", "rover_hazards", "rover_route", "rover_route_step", "rover_incident"})

    def test_tables_exist_in_postgres(self):
        with connection.cursor() as c:
            c.execute("SELECT tablename FROM pg_tables WHERE tablename LIKE 'rover\\_%%'")
            found = {row[0] for row in c.fetchall()}
        self.assertTrue({"rover_scenario", "rover_route_step"} <= found)
        self.assertNotIn("missions_runstep", found)
        self.assertNotIn("base_location", found)


class DerivedCellTests(TestCase):
    """The base and target are stored once, as points; the grid cell is worked out from the point."""

    def test_cell_columns_are_gone(self):
        columns = {f.name for f in Scenario._meta.get_fields()}
        for name in ("base_x", "base_y", "target_x", "target_y"):
            self.assertNotIn(name, columns)

    def test_derived_cell_matches_the_generated_world(self):
        # Every seed, disaster type and grid size must round-trip exactly (point -> cell gives the cell we started with).
        for scenario_type in ("earthquake", "wildfire", "flood", "industrial"):
            for seed, size in ((1, 10), (7, 15), (42, 25)):
                world = persistence.generate_world(seed, scenario_type, size, 120.0)
                scenario = make_scenario(scenario_type=scenario_type, seed=seed, grid_size=size)
                self.assertEqual(scenario.base_cell, world.base, (scenario_type, seed, size))
                self.assertEqual(scenario.target_cell, world.target, (scenario_type, seed, size))

    def test_world_rebuilt_from_database_equals_the_generated_one(self):
        scenario = make_scenario(seed=11, scenario_type="wildfire")
        rebuilt = persistence.world_from_scenario(scenario)
        original = persistence.generate_world(11, "wildfire", scenario.grid_size, scenario.initial_battery)
        self.assertEqual((rebuilt.base, rebuilt.target, rebuilt.obstacles, rebuilt.hazards),
                         (original.base, original.target, original.obstacles, original.hazards))


class ConstraintTests(TestCase):
    """PostgreSQL itself rejects values the application should never produce."""

    @classmethod
    def setUpTestData(cls):
        cls.scenario = make_scenario()
        cls.route = persistence.simulate_builtin(cls.scenario)[0]

    def assertRejected(self, action):
        with self.assertRaises(IntegrityError), transaction.atomic():
            action()

    def test_scenario_settings_must_stay_in_range(self):
        for field, bad in (("initial_battery", 5), ("comm_radius_cells", 0), ("max_steps", 3), ("cell_size_m", 500)):
            with self.subTest(field=field):
                self.assertRejected(lambda: Scenario.objects.filter(pk=self.scenario.pk).update(**{field: bad}))

    def test_route_battery_cannot_be_negative(self):
        self.assertRejected(lambda: Run.objects.filter(pk=self.route.pk).update(battery_remaining=-1))
        self.assertRejected(lambda: RunStep.objects.filter(run=self.route, step_index=0).update(battery=-0.5))

    def test_success_flag_and_outcome_must_agree(self):
        self.assertRejected(lambda: Run.objects.filter(pk=self.route.pk).update(success=True, outcome="timeout"))
        self.assertRejected(lambda: Run.objects.filter(pk=self.route.pk).update(success=False, outcome="success"))

    def test_success_needs_the_full_round_trip(self):
        self.assertEqual(self.route.outcome, "success")
        self.assertRejected(lambda: Run.objects.filter(pk=self.route.pk).update(returned_to_base=False))

    def test_hazard_cost_must_be_positive(self):
        self.assertRejected(lambda: ScenarioFeature.objects.filter(scenario=self.scenario).update(cost_multiplier=0))

    def test_agent_choices_match_the_simulation(self):
        self.assertEqual(set(Run.Agent.values), set(AGENTS))


class IncidentConstraintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = make_scenario(scenario_type="flood")
        cls.station = cls.scenario.stations.first()

    def make(self, **overrides):
        values = dict(
            scenario=self.scenario, incident_type="flood", required_specialty="water", seed=1, cell_x=1, cell_y=1,
            location=Point(-6.3, 53.1, srid=4326), station=self.station, distance_m=10, route_length_m=50,
            battery_cost=5, eta_s=20, route=LineString((-6.3, 53.1), (-6.31, 53.11), srid=4326),
        )
        return Incident.objects.create(**{**values, **overrides})

    def test_a_consistent_incident_is_accepted(self):
        self.assertEqual(self.make().required_specialty, "water")

    def test_specialty_must_match_the_incident_type(self):
        for kind in INCIDENT_TYPES:
            with self.subTest(kind=kind), self.assertRaises(IntegrityError), transaction.atomic():
                self.make(incident_type=kind, required_specialty="general")

    def test_measurements_cannot_be_negative(self):
        for field in ("distance_m", "route_length_m", "battery_cost", "eta_s"):
            with self.subTest(field=field), self.assertRaises(IntegrityError), transaction.atomic():
                self.make(**{field: -1})
