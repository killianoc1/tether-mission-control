"""The ORM expressions in ``pgis.py`` must emit native PostGIS and use the spatial indexes."""
from django.db import connection
from django.db.models import F
from django.test import TestCase

from missions import spatial
from missions.models import Scenario, ScenarioFeature
from missions.pgis import DistanceMetres, DWithinMetres, KnnDistance, point
from missions.simulation import persistence

LNG, LAT = -6.3, 53.1


class NativePostGisTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = persistence.create_scenario(name="Pgis", scenario_type="flood", seed=2, lng=LNG, lat=LAT)

    def sql(self, queryset):
        return str(queryset.query)

    def test_dwithin_is_native_st_dwithin_on_geography(self):
        sql = self.sql(Scenario.objects.filter(DWithinMetres(F("base"), point(LNG, LAT), 1000)))
        self.assertIn("ST_DWithin((", sql)
        self.assertIn("::geography", sql)

    def test_knn_uses_the_distance_operator_in_order_by(self):
        sql = self.sql(ScenarioFeature.objects.order_by(KnnDistance(F("geom"), point(LNG, LAT))))
        self.assertIn(" <-> ", sql.split("ORDER BY")[1])

    def test_distance_is_in_metres_not_degrees(self):
        # ~0.001 degrees of latitude is ~111 m; a degrees-based distance would be ~0.001.
        d = Scenario.objects.annotate(d=DistanceMetres(F("base"), point(LNG, LAT + 0.001))).values_list("d", flat=True).first()
        self.assertGreater(d, 50)

    def test_ports_return_the_documented_shapes(self):
        near = spatial.scenarios_near(LNG, LAT, 5000)
        self.assertEqual(set(near[0]), {"id", "name", "scenario_type", "distance_m"})
        cells = spatial.nearest_features(self.scenario.id, LNG, LAT, limit=3)
        self.assertEqual(set(cells[0]), {"id", "kind", "cell_x", "cell_y", "distance_m", "lat", "lng"})
        self.assertEqual([c["distance_m"] for c in cells], sorted(c["distance_m"] for c in cells))

    def test_knn_and_radius_queries_can_use_the_geography_indexes(self):
        # With sequential scans disabled the planner must pick the functional GiST index if it can serve the query.
        with connection.cursor() as c:
            c.execute("SET LOCAL enable_seqscan = off")
        knn = ScenarioFeature.objects.order_by(KnnDistance(F("geom"), point(LNG, LAT)))[:3].explain()
        radius = Scenario.objects.filter(DWithinMetres(F("base"), point(LNG, LAT), 5000)).explain()
        self.assertIn("feature_geom_geog_gist", knn)
        self.assertIn("scenario_base_geog_gist", radius)
