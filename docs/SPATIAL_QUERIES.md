# Spatial queries

All queries live in [`project/missions/spatial.py`](../project/missions/spatial.py). Values are always passed as bound
parameters, and the metre-based PostGIS functions used by the ORM queries are defined once in
[`project/missions/pgis.py`](../project/missions/pgis.py). Geometries are stored as WGS 84 (`SRID 4326`) `geometry`; wherever a real distance or length is needed
they are cast to `geography`, so results are in **metres**.

| # | Question | PostGIS functions | Written with | Index used | Endpoint |
|---|---|---|---|---|---|
| Q1 | Which hazards/obstacles are nearest to where I clicked? | `<->` (KNN), `ST_Distance`, `ST_Centroid` | **ORM** | `feature_geom_geog_gist` (across scenarios) | `GET /api/scenarios/{id}/nearest/` |
| Q2 | How far did each agent travel *inside* hazard areas? | `ST_Intersection`, `ST_CollectionExtract`, `ST_Length`, `ST_Union` | raw SQL | `scenario_id` index on the cells | `GET /api/scenarios/{id}/metrics/` |
| Q3 | How often was each agent within radio range of the base? | `ST_DWithin` | raw SQL (same statement as Q2) | `run_id` index on the steps | `GET /api/scenarios/{id}/metrics/` |
| Q4 | When did a rover pass its point of no return? | `ST_Buffer` (geography), `ST_Covers` | raw SQL | `run_id` index on the steps | `GET /api/runs/{id}/return-range/` |
| Q5 | Which scenarios are within *r* km of a point? | `ST_DWithin`, `ST_Distance` | **ORM** | `scenario_base_geog_gist` | `GET /api/scenarios/nearby/` |
| Q6 | Which hazard cells form one danger zone, and how big is each? | `ST_ClusterDBSCAN`, `ST_Transform`, `ST_Union`, `ST_Area` | raw SQL | `scenario_id` index on the cells | `GET /api/scenarios/{id}/hazard-clusters/` |
| Q7 | How much of the radio coverage is safe, passable ground? | `ST_Buffer`, `ST_Intersection`, `ST_Difference`, `ST_Area` | raw SQL | `scenario_id` index on the cells | `GET /api/scenarios/{id}/safe-coverage/` |
| Q8 | Is this GPS position safe? | `ST_Covers`, `ST_DWithin`, `<->`, `ST_ClosestPoint`, `ST_Azimuth`, `ST_LineLocatePoint` | **ORM** | geometry GiST (`~` on cells), `feature_geom_geog_gist` | `GET /api/scenarios/{id}/location-check/` |
| Q9 | Which rover should be sent to this emergency? | `ST_Distance` on the spheroid | **ORM** | `station` indexes | `POST /api/scenarios/{id}/incidents/` |

**Why some are ORM and some raw SQL.** A query is written as a QuerySet when it is built from one or two PostGIS functions
(Q1, Q5, Q8, Q9): that is the clearest form, it stays inside Django's model layer, and `pgis.py` lets it emit native
`ST_DWithin(col::geography, ...)` and the `<->` operator, so the geography indexes still work. Q2-Q4, Q6 and Q7 remain
raw SQL because each chains several PostGIS functions in one statement that the ORM cannot express: `ST_ClusterDBSCAN`
as a window function, an `ST_Union` aggregate fed into `ST_Difference`, or a geography `ST_Buffer` built per row from that
row's battery. Doing those in Python would mean pulling every polygon out of the database. Each raw query has a comment
in the code saying this, table names come from the models, and values are bound parameters.

## Q1 - nearest hazards (proximity, KNN)

```python
here = point(lng, lat)
ScenarioFeature.objects.filter(scenario_id=sid, kind=kind)
    .annotate(distance=DistanceMetres(F("geom"), here), centre=Centroid("geom"))
    .order_by(KnnDistance(F("geom"), here), "id")[:limit]
```
which sends PostgreSQL `ST_Distance(geom::geography, :pt::geography, false)` for the reported value and
`ORDER BY geom::geography <-> :pt::geography, id`.

Design note: a first version used `ORDER BY geom <-> point` on plain `geometry`. A test caught that this ranks by
*degrees*, and at 53 degrees north a degree of longitude is about 40 % shorter than a degree of latitude, so the
order was wrong in metres. The fix orders on `geography` (metres) and uses a functional GiST index built on the same
`geom::geography` expression. The `<->` operator measures on a sphere, so the reported distance uses the sphere too
(`use_spheroid = false`) to stay consistent; it differs from the spheroid by under half a percent.

## Q2 - hazard exposure (intersection)

```sql
WITH hz AS (
  SELECT ST_Union(geom) AS g FROM rover_hazards
  WHERE scenario_id = :sid AND kind = 'hazard')
SELECT r.id,
       ST_Length(r.trajectory::geography)                         AS path_length_m,
       COALESCE(ST_Length(
         ST_CollectionExtract(ST_Intersection(r.trajectory, hz.g), 2)::geography), 0) AS hazard_exposure_m
FROM rover_route r LEFT JOIN hz ON TRUE
WHERE r.scenario_id = :sid;
```

The hazard cells are merged with `ST_Union`; the route (a `LineString`) is intersected with them, the line parts are
extracted (`ST_CollectionExtract(..., 2)`) and measured. This answers "how much of its journey did the agent spend in
the danger zone?", which is a direct safety metric for judging how safe a route is.

## Q3 - communication uptime (containment)

```sql
SELECT 100.0 * COUNT(*) FILTER (
         WHERE ST_DWithin(s.position::geography, sc.base::geography, sc.comm_radius_cells * sc.cell_size_m))
       / COUNT(*) AS comm_uptime_pct
FROM rover_route_step s WHERE s.run_id = :rid;
```

The share of steps at which the rover was within radio range of the base. It is computed in the same statement as Q2
(see `run_metrics`). The coverage polygon drawn on the map is `ST_Buffer(base::geography, radius)::geometry`
(`coverage_zone`).

## Q4 - point of no return (buffering)

```sql
SELECT s.step_index, s.battery,
       ST_Distance(s.position::geography, sc.base::geography)                AS dist_to_base_m,
       s.battery / :cost * sc.cell_size_m                                    AS return_range_m,
       ST_Covers(ST_Buffer(sc.base::geography, s.battery / :cost * sc.cell_size_m),
                 s.position::geography)                                      AS within_return_range
FROM rover_route_step s
JOIN rover_route r ON r.id = s.run_id
JOIN rover_scenario sc ON sc.id = r.scenario_id
WHERE s.run_id = :rid ORDER BY s.step_index;
```

At each step the remaining battery can buy at most `battery / cost` cells of travel, so the *return range* is a circle
around the base of that radius. The first step where the rover is **outside** that circle is its point of no return:
from there it cannot afford the trip home at the assumed per-step cost (default 1.5, the hazard cost, i.e. a
conservative estimate; pass `cost_per_step=1.0` for the optimistic bound). This is the geometric form of the central
trade-off in the TETHER project: *is the target worth the energy needed to get back?*

## Q5 - scenarios near a point (radius search)

```python
here = point(lng, lat)
Scenario.objects.filter(DWithinMetres(F("base"), here, radius_m))
    .annotate(distance=DistanceMetres(F("base"), here, spheroid=True))
    .order_by("distance", "id")[:limit]
```
which sends `WHERE ST_DWithin(base::geography, :pt::geography, :radius_m)`, the exact expression the functional index
`scenario_base_geog_gist` is built on.

## Q6 - hazard clusters (density-based clustering)

```sql
WITH sc AS (
  SELECT id, base, cell_size_m,
         (CASE WHEN ST_Y(base) >= 0 THEN 32600 ELSE 32700 END + FLOOR((ST_X(base) + 180) / 6)::int + 1) AS utm
  FROM rover_scenario WHERE id = :sid),
cells AS (
  SELECT f.geom, sc.utm, sc.base,
         ST_ClusterDBSCAN(ST_Transform(f.geom, sc.utm), eps := :gap * sc.cell_size_m, minpoints := 1) OVER () AS cluster_id
  FROM rover_hazards f JOIN sc ON sc.id = f.scenario_id WHERE f.kind = 'hazard')
SELECT cluster_id, COUNT(*) AS cells,
       ST_Area(ST_Transform(ST_Union(geom), utm))           AS area_m2,
       ST_Distance(ST_Union(geom)::geography, base::geography) AS distance_to_base_m,
       ST_AsGeoJSON(ST_Union(geom))
FROM cells GROUP BY cluster_id, utm, base ORDER BY area_m2 DESC;
```

`ST_ClusterDBSCAN` is a window function: two hazard cells land in the same cluster when they are within `eps` of
each other, so `gap_cells = 1` joins cells separated by a one-cell gap. DBSCAN needs a distance in metres, and
EPSG:4326 is in degrees, so the cells are first transformed to the UTM zone of the base (computed from its
longitude, so the query works anywhere in the world, not only in Ireland). Each cluster is merged with `ST_Union`
into one polygon, measured in the projected CRS, and drawn on the map as a danger zone.

## Q7 - safe coverage (spatial algebra)

```sql
WITH cov AS (
  SELECT ST_Intersection(ST_Buffer(base::geography, :comm_m)::geometry, extent) AS g FROM rover_scenario WHERE id = :sid),
blocked AS (SELECT ST_Union(geom) AS g FROM rover_hazards WHERE scenario_id = :sid)
SELECT ST_Area(cov.g::geography)                                AS coverage_area_m2,
       ST_Area(ST_Intersection(cov.g, blocked.g)::geography)    AS blocked_area_m2,
       ST_Area(ST_Difference(cov.g, blocked.g)::geography)      AS safe_area_m2
FROM cov, blocked;
```

Builds the radio-coverage disc (`ST_Buffer` on geography), clips it to the grid (`ST_Intersection`) and subtracts
every hazard and obstacle cell (`ST_Difference`). What remains is ground that is both in radio contact and passable.
Areas are measured in square metres with `ST_Area` on geography. The result is a GeoJSON polygon plus the three areas
and the safe percentage.

## Q8 - location check (geofence for a GPS point)

Four small QuerySets answer six questions about the phone's position (`lng`, `lat`):

| Field | PostGIS |
|---|---|
| `inside_grid` | `ST_Covers(extent, point)` |
| `in_hazard`, `in_obstacle` | `cells.filter(geom__covers=point)` (`ST_Covers`), served by the GiST index |
| `in_comm_range` | `ST_DWithin(point::geography, base::geography, metres)` |
| `nearest_hazard_m`, `nearest_hazard_bearing_deg` | cells ordered by the KNN operator (`<->`), with `ST_ClosestPoint` and `ST_Azimuth` on geography (`pgis.BearingDegrees`) |
| `distance_to_route_m`, `route_progress_pct` | `ST_Distance` to the route, and `ST_LineLocatePoint` (linear referencing: how far along the route the closest point is) |

The API turns those facts into a `status`: `danger` (inside a hazard or obstacle), `caution` (a hazard within one cell),
`no_contact` (outside radio range), `outside` (not on this scenario's grid) or `safe`. The mission page calls it with the
browser's GPS position.

## Q9 - dispatch: the closest capable rover (GeoDjango ORM)

Q1 to Q8 are hand-written SQL because they use functions the ORM does not offer (`ST_ClusterDBSCAN`, `ST_LineLocatePoint`,
`LATERAL` joins). The dispatch question is simple enough to be written with GeoDjango's own query API, so it is,
in [`project/missions/dispatch.py`](../project/missions/dispatch.py):

```python
ranked = scenario.stations.annotate(
    distance=Distance("position", where, spheroid=True)      # ST_DistanceSpheroid, in metres
).order_by("distance", "code")

candidates = [*ranked.filter(specialty=required),             # equipped for this emergency, nearest first
              *ranked.filter(specialty="general")]            # general-purpose rovers are the fallback
nearest_overall = ranked.first()                              # used only to explain who was passed over
```

Django turns the annotation into `ST_DistanceSpheroid(position, <point>, <WGS 84 spheroid>)`. The first candidate that has
an A* route and enough battery for it is sent; the others are skipped (this is what gives the `409` when none can go).
`rover_station.position` is GiST-indexed like every other geometry, and the incident's own point and route
(`rover_incident.location`, `.route`) are indexed too.

## Indexes

Every geometry column has a GiST index (created automatically by GeoDjango). Two additional functional indexes are
created in migration `0002_geography_index`, because PostgreSQL can only use an index for an expression if the index
is built on the same expression:

```sql
CREATE INDEX scenario_base_geog_gist   ON rover_scenario        USING GIST ((base::geography));
CREATE INDEX feature_geom_geog_gist    ON rover_hazards USING GIST ((geom::geography));
```

Plans from the running database (`EXPLAIN (ANALYZE)` on PostgreSQL 16 / PostGIS 3.4 with the five demo scenarios loaded;
`SET enable_seqscan = off` so the small demo tables still show index use, since with a few hundred rows PostgreSQL would
otherwise prefer a sequential scan, which is correct for tiny tables):

```
-- Q1 as the API runs it (filtered to one scenario, about 60 rows):
-- the planner narrows with the scenario_id index and sorts the few rows, which is cheaper than a KNN scan here
Limit
  ->  Sort   (Sort Key: (geom)::geography <-> '...'::geography, id)
        ->  Index Scan using missions_scenariofeature_scenario_id_... on rover_hazards
              Index Cond: (scenario_id = 5)

-- Q1 without the scenario filter and without the id tiebreaker (nearest hazard in ANY scenario),
-- the same QuerySet minus .filter() and "id": the geography KNN index does the ordering
Limit
  ->  Index Scan using feature_geom_geog_gist on rover_hazards
        Order By: ((geom)::geography <-> '...'::geography)

-- Q5 (the ORM version produces the same plan as the hand-written SQL did)
Sort  (Sort Key: distance, id)
  ->  Index Scan using scenario_base_geog_gist on rover_scenario
        Index Cond: ((base)::geography && _st_expand('...'::geography, '25000'::double precision))
        Filter: st_dwithin((base)::geography, '...'::geography, '25000'::double precision, true)

-- Q8 hazard containment (ST_Covers on the geometry GiST index)
Index Scan using missions_scenariofeature_geom_..._id on rover_hazards f
  Index Cond: (geom ~ '...'::geometry)
  Filter: ((scenario_id = 5) AND (kind = 'hazard') AND st_covers(geom, '...'::geometry))
```

Reproduce with `docker compose exec db psql -U tether -d tether` and `EXPLAIN` in front of any raw query above, or call `.explain()` on any QuerySet
(`missions/tests/test_pgis.py` does this and asserts that the two geography indexes are chosen).

| Geometry column | Type | Index |
|---|---|---|
| `scenario.base`, `target`, `origin` | Point | GiST; `base` also has the geography index |
| `scenario.extent` | Polygon | GiST (used by the `?bbox=` filter) |
| `scenariofeature.geom` | Polygon | GiST + geography GiST |
| `run.trajectory` | LineString | GiST |
| `runstep.position` | Point | GiST |
| `roverstation.position` | Point | GiST |
| `incident.location`, `incident.route` | Point, LineString | GiST |

Run `python manage.py test missions` to verify that all of these indexes exist (`test_spatial_indexes_exist`).
