"""OpenStreetMap hazards (Overpass) and the dashboard thumbnail.

The live Overpass API is never called: ``fetch_elements`` is replaced by a recorded-style sample so the tests
are fast, offline and deterministic.
"""
from unittest import mock

from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from missions import thumbnails
from missions.models import Scenario
from missions.simulation import geo, osm, persistence
from missions.simulation.world import world_from_cells

User = get_user_model()
CENTRE = (-6.3290, 53.0106)          # Glendalough
SIZE, CELL = 15, 25.0


def _origin():
    return geo.origin_for_centre(*CENTRE, CELL, SIZE)


def _square(lng, lat, half_m):
    """A closed OSM-style way (list of lat/lon nodes) around a point."""
    dlng, dlat = geo.deg_per_metre(lat)
    w, e, s, n = lng - half_m * dlng, lng + half_m * dlng, lat - half_m * dlat, lat + half_m * dlat
    return [{"lat": s, "lon": w}, {"lat": s, "lon": e}, {"lat": n, "lon": e}, {"lat": n, "lon": w}, {"lat": s, "lon": w}]


def sample_elements():
    """A lake (hazard for floods) covering the north-east, a river across the south, and one building."""
    o_lng, o_lat = _origin()
    dlng, dlat = geo.deg_per_metre(o_lat)
    lake = _square(o_lng + 280 * dlng, o_lat + 280 * dlat, 80)      # about 6x6 cells in the NE
    river_y = o_lat + 60 * dlat
    river = [{"lat": river_y, "lon": o_lng + x * dlng} for x in (0, 100, 200, 300, 400)]
    house = _square(o_lng + 40 * dlng, o_lat + 340 * dlat, 14)      # 28 m wide: covers most of one cell
    return [
        {"type": "way", "id": 1, "tags": {"natural": "water"}, "geometry": lake},
        {"type": "way", "id": 2, "tags": {"waterway": "river"}, "geometry": river},
        {"type": "way", "id": 3, "tags": {"building": "yes"}, "geometry": house},
    ]


class RasteriseTests(APITestCase):
    def test_flood_cells_come_from_water_and_buildings(self):
        o_lng, o_lat = _origin()
        obstacles, hazards = osm.rasterise(sample_elements(), "flood", o_lng, o_lat, CELL, SIZE)
        self.assertTrue(hazards, "the lake and river should produce hazard cells")
        self.assertTrue(obstacles, "the building should produce an obstacle cell")
        self.assertFalse(obstacles & hazards, "a cell is never both")
        # The lake sits in the north-east quadrant and the river runs along row 2.
        self.assertTrue(any(x >= 8 and y >= 8 for x, y in hazards))
        self.assertTrue(any(y in (1, 2, 3) for x, y in hazards))
        # All cells are inside the grid.
        for x, y in obstacles | hazards:
            self.assertTrue(0 <= x < SIZE and 0 <= y < SIZE)

    def test_other_scenario_types_ignore_irrelevant_tags(self):
        o_lng, o_lat = _origin()
        # Water is not a hazard for an industrial accident; only the building survives.
        obstacles, hazards = osm.rasterise(sample_elements(), "industrial", o_lng, o_lat, CELL, SIZE)
        self.assertFalse(hazards)
        self.assertTrue(obstacles)

    def test_query_mentions_the_right_tags(self):
        q = osm.build_query("flood", 53.0, -6.4, 53.1, -6.3)
        self.assertIn('"natural"="water"', q)
        self.assertIn("out geom", q)
        self.assertNotIn("landuse", q)
        self.assertIn('"landuse"="forest"', osm.build_query("wildfire", 53.0, -6.4, 53.1, -6.3))

    def test_world_from_cells_keeps_base_and_target_clear_and_feasible(self):
        o_lng, o_lat = _origin()
        obstacles, hazards = osm.rasterise(sample_elements(), "flood", o_lng, o_lat, CELL, SIZE)
        world = world_from_cells(7, "flood", SIZE, 120.0, obstacles, hazards)
        self.assertNotIn(world.base, world.obstacles)
        self.assertNotIn(world.target, world.obstacles)

    def test_fully_blocked_map_is_rejected_with_a_helpful_message(self):
        everything = {(x, y) for x in range(SIZE) for y in range(SIZE)}
        with self.assertRaisesMessage(ValueError, "too blocked"):
            world_from_cells(7, "flood", SIZE, 120.0, everything, set())


class MessyRealWorldDataTests(APITestCase):
    """Things the real Overpass API does that tidy sample data never does."""

    def _grid(self, elements, kind="flood"):
        o_lng, o_lat = _origin()
        return osm.rasterise(elements, kind, o_lng, o_lat, CELL, SIZE)

    def test_multipolygon_lake_split_over_several_ways_becomes_hazard_cells(self):
        o_lng, o_lat = _origin()
        dlng, dlat = geo.deg_per_metre(o_lat)
        ring = _square(o_lng + 190 * dlng, o_lat + 190 * dlat, 90)
        # A relation lists its outer ring as separate ways in no particular order.
        members = [
            {"type": "way", "role": "outer", "geometry": ring[2:5]},
            {"type": "way", "role": "outer", "geometry": ring[0:3]},
            {"type": "way", "role": "inner", "geometry": ring[0:2]},
        ]
        _, hazards = self._grid([{"type": "relation", "id": 9, "tags": {"natural": "water", "type": "multipolygon"}, "members": members}])
        self.assertGreater(len(hazards), 10, "the stitched lake should fill many cells, not just its shoreline")

    def test_null_nodes_and_missing_geometry_are_skipped(self):
        good = _square(*_origin(), 10)
        elements = [
            {"type": "way", "id": 1, "tags": {"building": "yes"}, "geometry": [None, {"lat": 1.0}] + good},
            {"type": "way", "id": 2, "tags": {"building": "yes"}},                       # no geometry at all
            {"type": "relation", "id": 3, "tags": {"natural": "water"}, "members": [{"role": "outer", "geometry": None}]},
        ]
        self._grid(elements)       # must not raise

    def test_self_intersecting_polygon_does_not_crash(self):
        o_lng, o_lat = _origin()
        dlng, dlat = geo.deg_per_metre(o_lat)
        x, y = o_lng + 100 * dlng, o_lat + 100 * dlat
        bowtie = [{"lat": y, "lon": x}, {"lat": y + 90 * dlat, "lon": x + 90 * dlng},
                  {"lat": y, "lon": x + 90 * dlng}, {"lat": y + 90 * dlat, "lon": x}, {"lat": y, "lon": x}]
        self._grid([{"type": "way", "id": 4, "tags": {"natural": "water"}, "geometry": bowtie}])

    def test_overloaded_overpass_reply_is_an_error_not_an_empty_map(self):
        class Reply:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, *a): return b'{"elements": [], "remark": "runtime error: Query timed out in \\"query\\" at line 3"}'
        with mock.patch("urllib.request.urlopen", lambda request, timeout: Reply()):
            with self.assertRaisesMessage(osm.OverpassError, "not responding"):
                osm.fetch_elements("flood", 53.0, -6.4, 53.1, -6.3)

    def test_connection_reset_and_truncated_replies_are_handled(self):
        import http.client
        for failure in (ConnectionResetError("reset"), http.client.IncompleteRead(b"{"), http.client.RemoteDisconnected("closed")):
            with mock.patch("urllib.request.urlopen", side_effect=failure):
                with self.assertRaises(osm.OverpassError):
                    osm.fetch_elements("flood", 53.0, -6.4, 53.1, -6.3)

    def test_unexpected_parser_failure_becomes_a_502_not_a_500(self):
        user = User.objects.create_user("crash", password="pw-crash-1234")
        self.client.force_authenticate(user)
        body = {"name": "Crash", "scenario_type": "flood", "lng": CENTRE[0], "lat": CENTRE[1], "seed": 5, "use_osm": True}
        with mock.patch.object(osm, "fetch_elements", return_value=[{"type": "way"}]), \
             mock.patch.object(osm, "rasterise", side_effect=RuntimeError("boom")):
            r = self.client.post("/api/scenarios/", body, format="json")
        self.assertEqual(r.status_code, 502)
        self.assertIn("could not interpret", r.json()["error"]["message"])
        self.assertFalse(Scenario.objects.filter(name="Crash").exists())


class OverpassCacheTests(APITestCase):
    """The public Overpass servers are flaky, so every good answer is saved and reused."""

    AREA = ("flood", 53.0, -6.4, 53.1, -6.3)

    def test_second_request_uses_the_saved_copy(self):
        with mock.patch.object(osm, "fetch_elements", return_value=[{"type": "way", "id": 1}]) as fetch:
            first = osm.fetch_cached(*self.AREA)
            second = osm.fetch_cached(*self.AREA)
        self.assertEqual(first, second)
        self.assertEqual(fetch.call_count, 1)

    def test_old_copy_is_used_when_overpass_is_down(self):
        from datetime import timedelta
        from django.utils import timezone
        from missions.models import OsmSnapshot
        with mock.patch.object(osm, "fetch_elements", return_value=[{"type": "way", "id": 7}]):
            osm.fetch_cached(*self.AREA)
        OsmSnapshot.objects.update(fetched_at=timezone.now() - timedelta(days=90))       # make it stale
        with mock.patch.object(osm, "fetch_elements", side_effect=osm.OverpassError("down")) as fetch:
            self.assertEqual(osm.fetch_cached(*self.AREA), [{"type": "way", "id": 7}])
        fetch.assert_called_once()

    def test_no_copy_and_no_overpass_is_an_error(self):
        with mock.patch.object(osm, "fetch_elements", side_effect=osm.OverpassError("down")):
            with self.assertRaises(osm.OverpassError):
                osm.fetch_cached(*self.AREA)

    def test_a_fast_failure_gets_one_retry(self):
        import urllib.error
        class Reply:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, *a): return b'{"elements": [{"type": "way", "id": 5}]}'
        calls = []
        def flaky(request, timeout):
            calls.append(request.full_url)
            if len(calls) <= len(osm._endpoints()):          # every server fails in round one (e.g. 502)
                raise urllib.error.HTTPError(request.full_url, 502, "Bad Gateway", {}, None)
            return Reply()
        with mock.patch("urllib.request.urlopen", flaky), mock.patch("time.sleep"):
            self.assertEqual(osm.fetch_elements("flood", 53.0, -6.4, 53.1, -6.3), [{"type": "way", "id": 5}])

    def test_buildings_are_not_queried_as_relations(self):
        q = osm.build_query("flood", 53.0, -6.4, 53.1, -6.3)
        self.assertIn('relation["natural"="water"]', q)
        self.assertNotIn('relation["building"]', q)


class OsmScenarioApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user("osm", password="pw-osm-1234")
        self.client.force_authenticate(self.user)
        self.body = {"name": "Real flood", "scenario_type": "flood", "lng": CENTRE[0], "lat": CENTRE[1],
                     "seed": 5, "use_osm": True}

    def test_create_with_osm_hazards(self):
        with mock.patch.object(osm, "fetch_elements", return_value=sample_elements()) as fetch:
            r = self.client.post("/api/scenarios/", self.body, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        fetch.assert_called_once()
        self.assertEqual(r.json()["properties"]["hazard_source"], "osm")
        scenario = Scenario.objects.get(pk=r.json()["id"])
        self.assertTrue(scenario.features.filter(kind="hazard").exists())
        self.assertEqual(scenario.runs.count(), 1)                        # the A* route was planned over the real map
        # The grid is centred on the picked point.
        c = scenario.extent.centroid
        self.assertAlmostEqual(c.x, CENTRE[0], places=4)
        self.assertAlmostEqual(c.y, CENTRE[1], places=4)

    def test_seeded_scenarios_are_unchanged(self):
        r = self.client.post("/api/scenarios/", {**self.body, "use_osm": False}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["properties"]["hazard_source"], "simulated")

    def test_overpass_outage_is_a_502_and_saves_nothing(self):
        with mock.patch.object(osm, "fetch_elements", side_effect=osm.OverpassError("OpenStreetMap (Overpass) is not responding")):
            r = self.client.post("/api/scenarios/", self.body, format="json")
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["error"]["status"], 502)
        self.assertIn("not responding", r.json()["error"]["message"])
        self.assertFalse(Scenario.objects.filter(name="Real flood").exists())

    def test_empty_osm_area_is_a_400(self):
        with mock.patch.object(osm, "fetch_elements", return_value=[]):
            r = self.client.post("/api/scenarios/", self.body, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("no mapped hazards", str(r.json()))

    def test_one_dead_server_does_not_matter_and_the_first_answer_wins(self):
        class Reply:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, *a): return b'{"elements": [{"type": "way", "id": 1}]}'
        import urllib.error
        def fake_urlopen(request, timeout):
            if "overpass-api.de" in request.full_url:
                raise urllib.error.URLError("down")
            return Reply()
        with mock.patch("urllib.request.urlopen", fake_urlopen):
            elements = osm.fetch_elements("flood", 53.0, -6.4, 53.1, -6.3)
        self.assertEqual(elements, [{"type": "way", "id": 1}])

    def test_servers_are_asked_in_parallel_so_a_slow_one_does_not_block(self):
        import time
        class Reply:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, *a): return b'{"elements": []}'
        def fake_urlopen(request, timeout):
            if "overpass-api.de" in request.full_url:      # the first server hangs for a long time
                time.sleep(5)
            return Reply()
        with mock.patch("urllib.request.urlopen", fake_urlopen):
            started = time.monotonic()
            osm.fetch_elements("flood", 53.0, -6.4, 53.1, -6.3)
        self.assertLess(time.monotonic() - started, 3, "must not wait for the slow server")


class ThumbnailTests(APITestCase):
    def test_svg_has_cells_route_and_markers(self):
        svg = thumbnails.build_svg(5, [(1, 1)], [(2, 2), (3, 3)], [(0, 0), (1, 0), (2, 0)], (0, 0), (4, 4), "T <&>")
        self.assertTrue(svg.startswith("<svg"))
        self.assertEqual(svg.count("<rect"), 1 + 3 + 1)       # background + 3 cells + base marker
        self.assertIn("<polyline", svg)
        self.assertIn("T &lt;&amp;&gt;", svg)                  # the title is escaped

    def test_endpoint_serves_svg_to_anonymous_users(self):
        scenario = persistence.create_scenario(name="Thumb", scenario_type="wildfire", seed=3, lng=CENTRE[0], lat=CENTRE[1])
        persistence.simulate_builtin(scenario)
        r = self.client.get(f"/api/scenarios/{scenario.id}/thumbnail/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "image/svg+xml")
        self.assertIn("max-age", r["Cache-Control"])
        self.assertIn(b"<polyline", r.content)
        self.assertEqual(self.client.get("/api/scenarios/999999/thumbnail/").status_code, 404)
