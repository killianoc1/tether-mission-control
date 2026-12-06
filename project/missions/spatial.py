"""PostGIS spatial queries.

Eight queries, each one answering a real question about a mission.  They are split by what the question needs:

* **ORM (GeoDjango QuerySets)** - Q1, Q5, Q8.  One or two PostGIS functions each, so the QuerySet is the clearest
  form.  Metre-based geography functions come from ``pgis.py`` as ORM expressions (``ST_DWithin``, ``ST_Distance``,
  ``ST_Covers``, ``ST_Azimuth`` ...), plus GeoDjango's own ``Centroid``, ``ClosestPoint`` and ``LineLocatePoint``.
* **Raw PostGIS SQL** - Q2/Q3, Q4, Q6, Q7 and the coverage buffer.  These compose PostGIS functions that the ORM has
  no expression for or cannot nest as one statement (``ST_ClusterDBSCAN`` as a window function, ``ST_Union`` fed into
  ``ST_Difference``, a ``geography`` buffer used as a per-row predicate), so each one carries a comment saying why.
  Table names come from the models and every value is a bound parameter, so there is no string-built SQL.

Distances are in metres: geometries are stored as WGS 84 ``geometry`` and cast to ``geography`` wherever a
real-world distance or length is needed.

Index usage (see docs/SPATIAL_QUERIES.md for EXPLAIN output):
  Q1  ``ST_Distance`` on geography; the functional GiST index ``feature_geom_geog_gist`` serves nearest-first
      ordering across scenarios (with the per-scenario filter the planner prefers the ``scenario_id`` index)
  Q2  ``ST_Intersection`` of a trajectory with the union of hazard polygons
  Q3  ``ST_DWithin`` against the base point
  Q4  ``ST_Buffer`` / ``ST_Covers`` for the "return range" of each step
  Q5  ``ST_DWithin`` on the functional geography index ``scenario_base_geog_gist``
  Q6  ``ST_ClusterDBSCAN`` + ``ST_Union`` on hazard cells, in a metric UTM projection
  Q7  ``ST_Buffer`` - ``ST_Intersection`` - ``ST_Difference`` spatial algebra, areas in m2
  Q8  geofence: ``ST_Covers`` / ``ST_DWithin`` / ``ST_Azimuth`` / ``ST_LineLocatePoint`` for a GPS point
"""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.contrib.gis.db.models.functions import Centroid, ClosestPoint, LineLocatePoint
from django.contrib.gis.geos import Point
from django.db import connection
from django.db.models import F

from .models import Run, RunStep, Scenario, ScenarioFeature
from .pgis import BearingDegrees, Covers, DistanceMetres, DWithinMetres, KnnDistance, point


def _round(value: float | None, places: int) -> Decimal | None:
    """Round like PostgreSQL's ``ROUND(x::numeric, n)`` (half away from zero); NULL stays None."""
    if value is None:
        return None
    return Decimal(str(value)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _rows(cursor) -> list[dict[str, Any]]:
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, row)) for row in cursor.fetchall()]


# Table names are read from the models, so renaming a table in ``models.py`` can never break the SQL below.
# They are fixed constants (never user input).  Every user-supplied *value* is passed as a bound %(name)s parameter.
TABLES = {
    "scenario": Scenario._meta.db_table,
    "feature": ScenarioFeature._meta.db_table,
    "run": Run._meta.db_table,
    "step": RunStep._meta.db_table,
}


def _q(sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Run ``sql`` (with ``{scenario}``-style table placeholders and %(name)s value parameters) and return dict rows."""
    with connection.cursor() as cursor:
        cursor.execute(sql.format(**TABLES), params)
        return _rows(cursor)


# --------------------------------------------------------------------------- Q1
def nearest_features(scenario_id: int, lng: float, lat: float, kind: str | None = None, limit: int = 3):
    """Q1 - PROXIMITY: the ``limit`` obstacle/hazard cells closest to a clicked point (ORM / GeoDjango).

    A QuerySet ordered by the KNN operator ``<->`` on *geography* (metres, spherical) and annotated with the
    reported distance and the cell centroid.  For ~60 cells per scenario PostgreSQL sorts the filtered rows
    directly; without the ``scenario_id`` filter the functional GiST index ``feature_geom_geog_gist`` serves the
    same ``ORDER BY`` (see docs/SPATIAL_QUERIES.md for both plans).
    """
    here = point(lng, lat)
    features = ScenarioFeature.objects.filter(scenario_id=scenario_id)
    if kind:
        features = features.filter(kind=kind)
    rows = (
        features.annotate(distance=DistanceMetres(F("geom"), here), centre=Centroid("geom"))
        .order_by(KnnDistance(F("geom"), here), "id")
        .values("id", "kind", "cell_x", "cell_y", "distance", "centre")[:limit]
    )
    return [
        {"id": r["id"], "kind": r["kind"], "cell_x": r["cell_x"], "cell_y": r["cell_y"],
         "distance_m": _round(r["distance"], 1), "lat": r["centre"].y, "lng": r["centre"].x}
        for r in rows
    ]


# --------------------------------------------------------------- Q2 + Q3 (+ length)
def run_metrics(scenario_id: int):
    """Q2 + Q3 - INTERSECTION and CONTAINMENT metrics for every run of a scenario.

    * ``path_length_m``       - ``ST_Length`` of the trajectory (geography).
    * ``hazard_exposure_m``   - length of the trajectory that lies *inside* the union
                                of hazard polygons: ``ST_Intersection`` of a LineString
                                with a MultiPolygon, reduced to its line parts by
                                ``ST_CollectionExtract(..., 2)``.
    * ``comm_uptime_pct``     - share of steps whose position is within the
                                communication radius of the base (``ST_DWithin``).
    """
    # Raw SQL because one statement combines ST_Union, ST_Intersection + ST_CollectionExtract and a per-run
    # ST_DWithin count; the ORM cannot express the aggregate-then-clip pipeline as a single query.
    return _q(
        """
        WITH sc AS (
            SELECT id, base, comm_radius_cells * cell_size_m AS comm_m
            FROM {scenario} WHERE id = %(sid)s
        ),
        hz AS (
            SELECT ST_Union(geom) AS g
            FROM {feature}
            WHERE scenario_id = %(sid)s AND kind = 'hazard'
        )
        SELECT r.id AS run_id, r.agent, r.outcome, r.success, r.target_found,
               r.returned_to_base, r.steps, r.collisions,
               ROUND(r.battery_remaining::numeric, 1) AS battery_remaining,
               ROUND(ST_Length(r.trajectory::geography)::numeric, 1) AS path_length_m,
               ROUND(COALESCE(
                   ST_Length(ST_CollectionExtract(ST_Intersection(r.trajectory, hz.g), 2)::geography), 0
               )::numeric, 1) AS hazard_exposure_m,
               ROUND((
                   SELECT 100.0 * COUNT(*) FILTER (
                              WHERE ST_DWithin(s.position::geography, sc.base::geography, sc.comm_m))
                          / NULLIF(COUNT(*), 0)
                   FROM {step} s WHERE s.run_id = r.id
               )::numeric, 1) AS comm_uptime_pct
        FROM {run} r
        CROSS JOIN sc
        LEFT JOIN hz ON TRUE
        WHERE r.scenario_id = %(sid)s
        ORDER BY r.id
        """,
        {"sid": scenario_id},
    )


# --------------------------------------------------------------------------- Q4
def return_range(run_id: int, cost_per_step: float = 1.5):
    """Q4 - BUFFERING: the "point of no return" for a run.

    For every step we ask: *could the rover still get home?*  The battery left
    buys at most ``battery / cost_per_step`` cells of travel, so we buffer the
    base by that many metres (``ST_Buffer`` on geography) and test whether the
    rover is inside it (``ST_Covers``).  The first step that falls outside is
    the point of no return - after that, a return trip at ``cost_per_step`` is
    no longer affordable.

    ``cost_per_step`` defaults to the hazard cost (1.5), i.e. a conservative
    worst-case estimate; pass 1.0 for the optimistic bound.
    """
    # Raw SQL because ST_Buffer is built per row from that row's remaining battery (radius = battery / cost),
    # then used as a predicate with ST_Covers; the ORM has no per-row geography buffer expression.
    return _q(
        """
        SELECT s.step_index, s.cell_x, s.cell_y, ROUND(s.battery::numeric, 1) AS battery,
               ST_Y(s.position) AS lat, ST_X(s.position) AS lng,
               ROUND(ST_Distance(s.position::geography, sc.base::geography)::numeric, 1) AS dist_to_base_m,
               ROUND((s.battery / %(cost)s * sc.cell_size_m)::numeric, 1) AS return_range_m,
               ST_Covers(
                   ST_Buffer(sc.base::geography, s.battery / %(cost)s * sc.cell_size_m),
                   s.position::geography
               ) AS within_return_range
        FROM {step} s
        JOIN {run} r ON r.id = s.run_id
        JOIN {scenario} sc ON sc.id = r.scenario_id
        WHERE s.run_id = %(rid)s
        ORDER BY s.step_index
        """,
        {"rid": run_id, "cost": cost_per_step},
    )


def first_point_of_no_return(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """First step where the rover is already outside its return range (None if never)."""
    for row in rows:
        if not row["within_return_range"]:
            return row
    return None


# --------------------------------------------------------------------------- Q5
def scenarios_near(lng: float, lat: float, radius_m: float, limit: int = 50):
    """Q5 - PROXIMITY ("within radius"): scenarios whose base is within ``radius_m`` of a point (ORM / GeoDjango).

    ``ST_DWithin`` on ``base::geography`` (see ``pgis.DWithinMetres``) is served by the functional GiST
    index ``scenario_base_geog_gist`` (migration 0002).
    """
    here = point(lng, lat)
    rows = (
        Scenario.objects.filter(DWithinMetres(F("base"), here, radius_m))
        .annotate(distance=DistanceMetres(F("base"), here, spheroid=True))
        .order_by("distance", "id")
        .values("id", "name", "scenario_type", "distance")[:limit]
    )
    return [
        {"id": r["id"], "name": r["name"], "scenario_type": r["scenario_type"],
         "distance_m": _round(r["distance"], 0)}
        for r in rows
    ]


# ------------------------------------------------------------- map layer helpers
def coverage_zone(scenario_id: int) -> dict | None:
    """Communication-coverage polygon: ``ST_Buffer`` of the base by the comm radius (GeoJSON)."""
    # Raw SQL: ST_Buffer on geography (a true metre-radius circle) has no GeoDjango equivalent.
    rows = _q(
        """
        SELECT ST_AsGeoJSON(
                   ST_Buffer(base::geography, comm_radius_cells * cell_size_m)::geometry, 6
               ) AS geojson
        FROM {scenario} WHERE id = %(sid)s
        """,
        {"sid": scenario_id},
    )
    return json.loads(rows[0]["geojson"]) if rows else None


# --------------------------------------------------------------------------- Q6
def hazard_clusters(scenario_id: int, gap_cells: float = 1.0) -> dict:
    """Q6 - CLUSTERING: group hazard cells into contiguous danger zones.

    ``ST_ClusterDBSCAN`` (density-based clustering) runs as a window function over the
    hazard polygons.  Two hazard cells belong to the same zone when they are no further
    apart than ``gap_cells`` cells, so ``gap_cells = 1`` bridges a one-cell gap.

    Clustering needs a *metric* distance, and EPSG:4326 is in degrees, so the cells are
    first transformed to the UTM zone that contains the base (``32600 + zone`` in the
    northern hemisphere).  Each zone is then merged with ``ST_Union`` and reported with
    its area in square metres and its distance from the base (geography).

    Returns a GeoJSON FeatureCollection, largest zone first.
    """
    # Raw SQL: ST_ClusterDBSCAN is a window function over a UTM-transformed column; GeoDjango has no window-function
    # clustering, and doing it in Python would mean pulling every hazard polygon out of the database.
    rows = _q(
        """
        WITH sc AS (
            SELECT id, base, cell_size_m,
                   (CASE WHEN ST_Y(base) >= 0 THEN 32600 ELSE 32700 END
                    + FLOOR((ST_X(base) + 180) / 6)::int + 1) AS utm
            FROM {scenario} WHERE id = %(sid)s
        ),
        cells AS (
            SELECT f.geom, sc.utm, sc.base,
                   ST_ClusterDBSCAN(ST_Transform(f.geom, sc.utm), eps := %(gap)s * sc.cell_size_m, minpoints := 1)
                       OVER () AS cluster_id
            FROM {feature} f
            JOIN sc ON sc.id = f.scenario_id
            WHERE f.kind = 'hazard'
        )
        SELECT cluster_id,
               COUNT(*) AS cells,
               ROUND(ST_Area(ST_Transform(ST_Union(geom), utm))::numeric, 0) AS area_m2,
               ROUND(ST_Distance(ST_Union(geom)::geography, base::geography)::numeric, 0) AS distance_to_base_m,
               ST_AsGeoJSON(ST_Union(geom), 6) AS geojson
        FROM cells
        GROUP BY cluster_id, utm, base
        ORDER BY area_m2 DESC, cluster_id
        """,
        {"sid": scenario_id, "gap": gap_cells},
    )
    features = [
        {
            "type": "Feature",
            "geometry": json.loads(r["geojson"]),
            "properties": {
                "cluster_id": r["cluster_id"], "cells": r["cells"],
                "area_m2": float(r["area_m2"]), "distance_to_base_m": float(r["distance_to_base_m"]),
            },
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "gap_cells": gap_cells, "features": features}


# --------------------------------------------------------------------------- Q7
def safe_coverage(scenario_id: int) -> dict | None:
    """Q7 - SPATIAL ALGEBRA: how much of the radio coverage is actually usable ground?

    Builds the coverage disc (``ST_Buffer`` of the base on geography), clips it to the
    grid (``ST_Intersection`` with the extent) and removes every hazard and obstacle
    cell (``ST_Difference`` against ``ST_Union``).  What is left is the safe zone: ground
    that is both in radio contact and passable.  Areas are measured in square metres with
    ``ST_Area`` on geography.  Returns a GeoJSON Feature of the safe zone with the areas
    as properties.
    """
    # Raw SQL: chains ST_Buffer -> ST_Intersection -> ST_Difference against an ST_Union of every cell in one pass, so the
    # geometry never leaves PostgreSQL; the ORM cannot nest an aggregate (ST_Union) inside ST_Difference.
    rows = _q(
        """
        WITH sc AS (
            SELECT id, base, extent, comm_radius_cells * cell_size_m AS comm_m
            FROM {scenario} WHERE id = %(sid)s
        ),
        cov AS (
            SELECT ST_Intersection(ST_Buffer(sc.base::geography, sc.comm_m)::geometry, sc.extent) AS g
            FROM sc
        ),
        blocked AS (
            SELECT COALESCE(ST_Union(f.geom), ST_GeomFromText('POLYGON EMPTY', 4326)) AS g
            FROM {feature} f WHERE f.scenario_id = %(sid)s
        ),
        parts AS (
            SELECT cov.g AS coverage, ST_Intersection(cov.g, blocked.g) AS blocked_in_coverage,
                   ST_Difference(cov.g, blocked.g) AS safe
            FROM cov, blocked
        )
        SELECT ROUND(ST_Area(coverage::geography)::numeric, 0) AS coverage_area_m2,
               ROUND(ST_Area(blocked_in_coverage::geography)::numeric, 0) AS blocked_area_m2,
               ROUND(ST_Area(safe::geography)::numeric, 0) AS safe_area_m2,
               ST_AsGeoJSON(safe, 6) AS geojson
        FROM parts
        """,
        {"sid": scenario_id},
    )
    if not rows:
        return None
    r = rows[0]
    coverage = float(r["coverage_area_m2"])
    return {
        "type": "Feature",
        "geometry": json.loads(r["geojson"]),
        "properties": {
            "coverage_area_m2": coverage,
            "blocked_area_m2": float(r["blocked_area_m2"]),
            "safe_area_m2": float(r["safe_area_m2"]),
            "safe_pct": round(100.0 * float(r["safe_area_m2"]) / coverage, 1) if coverage else 0.0,
        },
    }


# --------------------------------------------------------------------------- Q8
_COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def _compass(degrees: float | None) -> str | None:
    """Turn a bearing in degrees (0 = north, clockwise) into an 8-point compass direction."""
    return None if degrees is None else _COMPASS[int(((float(degrees) % 360) + 22.5) // 45) % 8]


def location_check(scenario_id: int, lng: float, lat: float) -> dict | None:
    """Q8 - GEOFENCE: is a GPS position safe?  (the phone's location checked against a scenario) - ORM / GeoDjango.

    Four small QuerySets answer six questions about the point:

    * ``inside_grid``, ``in_comm_range``, ``distance_to_base_m`` - one query on the scenario:
      ``extent__covers`` (``ST_Covers``), ``ST_DWithin`` and ``ST_Distance`` on geography (metres)
    * ``in_hazard`` / ``in_obstacle`` - ``geom__covers`` against the scenario's cells
    * nearest hazard - ``ST_Distance`` ordering, with a compass bearing from ``ST_Azimuth`` of the
      ``ST_ClosestPoint`` on that cell
    * rover route - distance to the first route (``ST_Distance``) and how far along it the closest
      point lies (``ST_LineLocatePoint``, linear referencing)

    The ``status`` (danger, caution, no_contact, outside, safe) is worked out from those facts.
    """
    here = point(lng, lat)
    base = (
        Scenario.objects.filter(pk=scenario_id)
        .annotate(
            inside=Covers(F("extent"), here),
            in_range=DWithinMetres(F("base"), here, F("comm_radius_cells") * F("cell_size_m")),
            to_base=DistanceMetres(F("base"), here, spheroid=True),
        )
        .values("cell_size_m", "inside", "in_range", "to_base")
        .first()
    )
    if base is None:
        return None
    cells = ScenarioFeature.objects.filter(scenario_id=scenario_id)
    in_cells = set(cells.filter(geom__covers=Point(lng, lat, srid=4326)).values_list("kind", flat=True))
    nearest = (
        cells.filter(kind=ScenarioFeature.Kind.HAZARD)
        .annotate(
            dist=DistanceMetres(F("geom"), here, spheroid=True),     # reported value, on the spheroid
            bearing=BearingDegrees(here, ClosestPoint(F("geom"), here)),
        )
        .order_by(KnnDistance(F("geom"), here), "id")
        .values("dist", "bearing")
        .first()
    )
    route = (
        Run.objects.filter(scenario_id=scenario_id)
        .annotate(dist=DistanceMetres(F("trajectory"), here, spheroid=True), frac=LineLocatePoint(F("trajectory"), here))
        .order_by("id")
        .values("dist", "frac")
        .first()
    )
    r = {
        "inside_grid": base["inside"],
        "in_hazard": ScenarioFeature.Kind.HAZARD in in_cells,
        "in_obstacle": ScenarioFeature.Kind.OBSTACLE in in_cells,
        "in_comm_range": base["in_range"],
        "distance_to_base_m": _round(base["to_base"], 1),
        "nearest_hazard_m": _round(nearest["dist"], 1) if nearest else None,
        "nearest_hazard_bearing_deg": _round(nearest["bearing"], 0) if nearest else None,
        "distance_to_route_m": _round(route["dist"], 1) if route else None,
        "route_progress_pct": _round(route["frac"] * 100, 1) if route else None,
    }
    cell = float(base["cell_size_m"])
    hazard_m = float(r["nearest_hazard_m"]) if r["nearest_hazard_m"] is not None else None
    if not r["inside_grid"]:
        status, reason = "outside", "You are outside this scenario's grid."
    elif r["in_obstacle"]:
        status, reason = "danger", "You are on an impassable obstacle cell."
    elif r["in_hazard"]:
        status, reason = "danger", "You are inside a hazard cell."
    elif hazard_m is not None and hazard_m <= cell:
        status, reason = "caution", f"A hazard is only {hazard_m:.0f} m away."
    elif not r["in_comm_range"]:
        status, reason = "no_contact", "You are outside the base's radio range."
    else:
        status, reason = "safe", "Clear of hazards and inside radio range."
    r["nearest_hazard_direction"] = _compass(r["nearest_hazard_bearing_deg"])
    r.update(status=status, reason=reason, lng=lng, lat=lat)
    return r
