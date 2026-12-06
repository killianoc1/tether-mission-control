"""Rover stations and incident dispatch: the pure planning code, then the API against PostGIS."""
import math
from unittest import mock

from django.test import SimpleTestCase

from missions.models import Incident, RoverStation
from missions.simulation import geo, persistence, stations
from missions.simulation.world import generate_world

from .test_api import BASE_LAT, BASE_LNG, ApiTestBase


def haversine_m(lng1, lat1, lng2, lat2):
    """Great-circle distance in metres, computed in Python so the tests do not trust PostGIS blindly."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 2 * 6371008.8 * math.asin(math.sqrt(a))


class StationPlanningTests(SimpleTestCase):
    """The seeded placement of stations and incidents (no database)."""

    def setUp(self):
        self.world = generate_world(2, "flood", 15, 120.0)

    def test_plan_is_deterministic(self):
        self.assertEqual(stations.plan_stations(self.world, "flood", 2), stations.plan_stations(self.world, "flood", 2))
        self.assertNotEqual(stations.plan_stations(self.world, "flood", 2), stations.plan_stations(self.world, "flood", 3))

    def test_fleet_has_every_specialty_and_a_second_theme_rover(self):
        plan = stations.plan_stations(self.world, "flood", 2)
        specialties = [s for _, s, _ in plan]
        self.assertEqual(len(plan), 6)
        for needed in ("general", "water", "fire", "hazmat", "rescue"):
            self.assertIn(needed, specialties)
        self.assertEqual(specialties.count("water"), 2)   # a flood map has two water rovers to choose between

    def test_stations_are_on_safe_free_unique_cells(self):
        plan = stations.plan_stations(self.world, "flood", 2)
        cells = [c for _, _, c in plan]
        self.assertEqual(len(set(cells)), len(cells))
        self.assertEqual(len({code for code, _, _ in plan}), len(plan))
        for cell in cells:
            self.assertNotIn(cell, self.world.obstacles | self.world.hazards | {self.world.base, self.world.target})

    def test_stations_are_spread_out(self):
        cells = [c for _, _, c in stations.plan_stations(self.world, "flood", 2)]
        closest = min(abs(a[0] - b[0]) + abs(a[1] - b[1]) for i, a in enumerate(cells) for b in cells[i + 1:])
        self.assertGreaterEqual(closest, 3)

    def test_incident_is_reproducible_and_never_on_a_station(self):
        taken = {c for _, _, c in stations.plan_stations(self.world, "flood", 2)}
        first = stations.pick_incident(self.world, "flood", 7, taken)
        self.assertEqual(first, stations.pick_incident(self.world, "flood", 7, taken))
        for seed in range(40):
            kind, cell = stations.pick_incident(self.world, "flood", seed, taken)
            self.assertIn(kind, stations.INCIDENT_TYPES)
            self.assertTrue(self.world.passable(cell))
            self.assertNotIn(cell, taken)

    def test_own_type_breaks_out_inside_the_hazard_zone(self):
        for seed in range(25):
            kind, cell = stations.pick_incident(self.world, "flood", seed, set(), incident_type="flood")
            self.assertIn(cell, self.world.hazards)

    def test_a_chosen_cell_is_kept_and_only_the_type_is_random(self):
        kind, cell = stations.pick_incident(self.world, "flood", 7, set(), cell=(4, 4))
        self.assertEqual(cell, (4, 4))
        self.assertEqual(kind, stations.pick_incident(self.world, "flood", 7, set())[0])

    def test_cell_at_reverses_cell_centre(self):
        o_lng, o_lat = geo.origin_for_base(BASE_LNG, BASE_LAT, 25.0, 3, 4)
        for x, y in [(0, 0), (3, 4), (14, 14), (7, 0)]:
            p = geo.cell_centre(o_lng, o_lat, 25.0, x, y)
            self.assertEqual(geo.cell_at(o_lng, o_lat, 25.0, 15, p.x, p.y), (x, y))
        self.assertIsNone(geo.cell_at(o_lng, o_lat, 25.0, 15, o_lng - 0.01, o_lat))   # west of the grid
        self.assertIsNone(geo.cell_at(o_lng, o_lat, 25.0, 15, o_lng, o_lat + 0.01))   # north of the grid


class DispatchApiTests(ApiTestBase):
    """POST /api/scenarios/{id}/incidents/ and friends."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.world = persistence.world_from_scenario(cls.scenario)

    def url(self, suffix=""):
        return f"/api/scenarios/{self.scenario.id}/{suffix}"

    def free_point(self, cell):
        o = self.scenario.origin
        return geo.cell_centre(o.x, o.y, self.scenario.cell_size_m, *cell)

    def free_cell_next_to(self, station):
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            cell = (station.cell_x + dx, station.cell_y + dy)
            if self.world.passable(cell) and not self.scenario.stations.filter(cell_x=cell[0], cell_y=cell[1]).exists():
                return cell
        self.fail("no free neighbour cell")

    # ---- stations --------------------------------------------------------------------------
    def test_creating_a_scenario_parks_its_rovers(self):
        self.assertEqual(self.scenario.stations.count(), 6)
        body = self.client.get(self.url("stations/")).json()
        self.assertEqual(body["type"], "FeatureCollection")
        self.assertEqual(len(body["features"]), 6)
        props = body["features"][0]["properties"]
        for key in ("code", "label", "specialty", "specialty_label", "cell_x", "cell_y"):
            self.assertIn(key, props)
        self.assertEqual(body["features"][0]["geometry"]["type"], "Point")

    def test_old_scenarios_get_their_stations_on_first_request(self):
        before = sorted(self.scenario.stations.values_list("code", "specialty", "cell_x", "cell_y"))
        self.scenario.stations.all().delete()
        r = self.client.get(self.url("stations/"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sorted(self.scenario.stations.values_list("code", "specialty", "cell_x", "cell_y")), before)

    def test_station_geometry_is_indexed(self):
        from django.db import connection
        with connection.cursor() as c:
            c.execute("SELECT indexname FROM pg_indexes WHERE tablename IN ('rover_station', 'rover_incident')")
            names = " ".join(r[0] for r in c.fetchall())
        # Django names a GiST index <table>_<column>_<hash>_id
        for needle in ("rover_station_position", "rover_incident_location", "rover_incident_route"):
            self.assertIn(needle, names)

    # ---- dispatching -----------------------------------------------------------------------
    def test_dispatch_requires_sign_in(self):
        self.assertEqual(self.client.post(self.url("incidents/"), {}, format="json").status_code, 401)

    def test_random_incident_dispatches_a_rover_with_a_consistent_route(self):
        self.login(self.other)   # not the owner: any signed-in user may report an incident
        r = self.client.post(self.url("incidents/"), {"seed": 5}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        feature = r.json()
        p = feature["properties"]
        self.assertEqual(feature["geometry"]["type"], "Point")
        self.assertIn(p["incident_type"], stations.INCIDENT_TYPES)
        self.assertTrue(p["reason"])
        self.assertEqual(p["station"]["specialty"] == p["required_specialty"], not p["used_fallback"])
        coords = p["route"]["coordinates"]
        # starts at the dispatched rover and ends at the emergency
        self.assertEqual(coords[0], [p["station"]["lng"], p["station"]["lat"]])
        self.assertAlmostEqual(coords[-1][0], feature["geometry"]["coordinates"][0], places=7)
        self.assertAlmostEqual(coords[-1][1], feature["geometry"]["coordinates"][1], places=7)
        self.assertEqual(p["route_length_m"], (len(coords) - 1) * self.scenario.cell_size_m)
        self.assertGreaterEqual(p["battery_cost"], len(coords) - 1)   # at least 1.0 per step
        self.assertAlmostEqual(p["eta_s"], p["route_length_m"] / 2.5, places=1)
        self.assertEqual(Incident.objects.get(pk=feature["id"]).created_by, self.other)

    def test_nearest_specialist_is_chosen_and_measured_correctly(self):
        self.login(self.owner)
        for station in self.scenario.stations.exclude(specialty="water"):
            cell = self.free_cell_next_to(station)   # right beside a non-water rover
            point = self.free_point(cell)
            r = self.client.post(self.url("incidents/"), {"incident_type": "flood", "lng": point.x, "lat": point.y}, format="json")
            self.assertEqual(r.status_code, 201, r.content)
            p = r.json()["properties"]
            # The expected answer, worked out in Python: the closest of the two water rovers.
            water = {s.id: haversine_m(s.position.x, s.position.y, point.x, point.y)
                     for s in self.scenario.stations.filter(specialty="water")}
            expected = min(water, key=water.get)
            self.assertEqual(p["station"]["id"], expected)
            self.assertFalse(p["used_fallback"])
            self.assertAlmostEqual(p["distance_m"], water[expected], delta=water[expected] * 0.01 + 0.5)
            self.assertIn("closest station overall was", p["reason"])   # the nearby non-water rover was passed over
            self.assertIn(station.label, p["reason"])

    def test_falls_back_to_a_general_rover_when_no_specialist_exists(self):
        self.login(self.owner)
        self.scenario.stations.filter(specialty="water").delete()
        point = self.free_point(next(c for c in [(1, 1), (2, 2), (5, 5), (8, 8)] if self.world.passable(c)
                                    and not self.scenario.stations.filter(cell_x=c[0], cell_y=c[1]).exists()))
        r = self.client.post(self.url("incidents/"), {"incident_type": "flood", "lng": point.x, "lat": point.y}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        p = r.json()["properties"]
        self.assertTrue(p["used_fallback"])
        self.assertEqual(p["station"]["specialty"], "general")
        self.assertIn("general-purpose", p["reason"])

    def test_conflict_when_no_rover_can_reach_the_incident(self):
        self.login(self.owner)
        with mock.patch("missions.dispatch.shortest_path", return_value=None):
            r = self.client.post(self.url("incidents/"), {"seed": 1}, format="json")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["error"]["status"], 409)
        self.assertEqual(Incident.objects.count(), 0)   # nothing half-saved

    def test_rover_whose_battery_would_not_last_is_skipped(self):
        self.login(self.owner)
        too_costly = ([(0, 0)], 10_000.0)
        with mock.patch("missions.dispatch.shortest_path", return_value=too_costly):
            r = self.client.post(self.url("incidents/"), {"seed": 1}, format="json")
        self.assertEqual(r.status_code, 409)

    def test_same_seed_gives_the_same_incident_and_rover(self):
        self.login(self.owner)
        a = self.client.post(self.url("incidents/"), {"seed": 99}, format="json").json()["properties"]
        b = self.client.post(self.url("incidents/"), {"seed": 99}, format="json").json()["properties"]
        for key in ("incident_type", "cell_x", "cell_y", "required_specialty", "route", "reason"):
            self.assertEqual(a[key], b[key])
        self.assertEqual(a["station"]["id"], b["station"]["id"])

    def test_bad_requests_are_rejected_with_the_error_envelope(self):
        self.login(self.owner)
        obstacle = self.scenario.features.filter(kind="obstacle").first().geom.centroid
        station = self.scenario.stations.first().position
        far = {"lng": BASE_LNG + 1, "lat": BASE_LAT}
        cases = {
            "only lng": {"lng": BASE_LNG},
            "only lat": {"lat": BASE_LAT},
            "outside the map": far,
            "on an obstacle": {"lng": obstacle.x, "lat": obstacle.y},
            "on a station": {"lng": station.x, "lat": station.y},
            "unknown type": {"incident_type": "meteor"},
            "latitude out of range": {"lng": 0, "lat": 99},
            "negative seed": {"seed": -1},
        }
        for label, body in cases.items():
            with self.subTest(label):
                r = self.client.post(self.url("incidents/"), body, format="json")
                self.assertEqual(r.status_code, 400, r.content)
                self.assertEqual(r.json()["error"]["status"], 400)
        self.assertEqual(Incident.objects.count(), 0)

    def test_unknown_scenario_is_404(self):
        self.login(self.owner)
        self.assertEqual(self.client.post("/api/scenarios/999999/incidents/", {}, format="json").status_code, 404)

    # ---- history ---------------------------------------------------------------------------
    def test_history_is_newest_first_and_limited(self):
        self.login(self.owner)
        ids = [self.client.post(self.url("incidents/"), {"seed": s}, format="json").json()["id"] for s in (1, 2, 3)]
        body = self.client.get(self.url("incidents/?limit=2")).json()
        self.assertEqual([f["id"] for f in body["features"]], ids[::-1][:2])
        self.assertEqual(self.client.get(self.url("incidents/?limit=0")).status_code, 400)

    def test_only_the_owner_can_clear_the_history(self):
        self.login(self.owner)
        self.client.post(self.url("incidents/"), {"seed": 1}, format="json")
        self.login(self.other)
        self.assertEqual(self.client.delete(self.url("incidents/")).status_code, 403)
        self.assertEqual(Incident.objects.count(), 1)
        self.login(self.owner)
        self.assertEqual(self.client.delete(self.url("incidents/")).status_code, 204)
        self.assertEqual(Incident.objects.count(), 0)

    def test_deleting_a_scenario_removes_its_stations_and_incidents(self):
        self.login(self.owner)
        self.client.post(self.url("incidents/"), {"seed": 1}, format="json")
        self.assertEqual(self.client.delete(f"/api/scenarios/{self.scenario.id}/").status_code, 204)
        self.assertEqual(RoverStation.objects.count(), 0)
        self.assertEqual(Incident.objects.count(), 0)


class DispatchPageTests(ApiTestBase):
    """The HTML page and the offline shell carry the dispatch feature."""

    def test_signed_out_visitors_see_the_fleet_but_a_sign_in_prompt(self):
        html = self.client.get(f"/scenarios/{self.scenario.id}/").content.decode()
        self.assertIn("dispatch-card", html)
        self.assertIn("js/dispatch.js", html)
        self.assertIn("to report an incident", html)
        self.assertNotIn('id="incident-btn"', html)

    def test_signed_in_users_get_the_report_buttons(self):
        self.client.force_login(self.other)
        html = self.client.get(f"/scenarios/{self.scenario.id}/").content.decode()
        self.assertIn('id="incident-btn"', html)
        self.assertIn('id="place-btn"', html)

    def test_service_worker_precaches_the_dispatch_script(self):
        self.assertIn("js/dispatch.js", self.client.get("/sw.js").content.decode())
