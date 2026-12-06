"""Real-world hazards from OpenStreetMap, via the Overpass API.

``fetch_elements`` downloads the OSM features inside a scenario's grid; ``rasterise`` turns them into the
same ``(obstacles, hazards)`` cell sets that the seeded generator produces, so everything after this
point (A*, PostGIS storage, replay, spatial queries) works unchanged.

What counts as what (the rover is a disaster-response vehicle, so the mapping is by scenario type):

========== ====================================================== ==============================
type       hazard cells (passable, 1.5x battery)                  obstacle cells (impassable)
========== ====================================================== ==============================
flood      rivers, streams, lakes, wetland                        buildings
wildfire   forest, woodland, scrub, heath                         buildings, open water
industrial industrial land, works, storage tanks, power plants    buildings
earthquake motorways, bridges (infrastructure that may collapse)  buildings
========== ====================================================== ==============================

Nothing here needs a third-party library: Overpass is plain HTTPS + JSON (``urllib``) and the geometry
work uses GEOS through GeoDjango, which is already a dependency.
"""
from __future__ import annotations

import concurrent.futures
import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.contrib.gis.geos import GEOSException, LineString, MultiLineString, Polygon
from django.utils import timezone

from . import geo

logger = logging.getLogger(__name__)

USER_AGENT = "TETHER-Mission-Control/1.0 (TU Dublin student project; contact via GitHub)"
# Public Overpass instances, tried in order.  Override with the OVERPASS_URLS setting (comma separated env var).
DEFAULT_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
)

# Fraction of a cell a polygon must cover before the whole cell counts.  Buildings are small and
# dense, so they need to cover half a cell; hazards (water, forest) are broad, so a fifth is enough.
HAZARD_COVERAGE = 0.20
OBSTACLE_COVERAGE = 0.50
LINE_HALF_WIDTH_M = 12.0     # rivers and roads are lines: widen them to a ribbon this far each side


class OverpassError(RuntimeError):
    """OpenStreetMap could not be reached or returned something unusable (shown to the user as a 502)."""


# ---------------------------------------------------------------------------------------------- query
# Each rule is (role, Overpass filter).  ``hazard`` / ``obstacle`` is what the matching cells become.
RULES: dict[str, list[tuple[str, str]]] = {
    "flood": [
        ("hazard", '["natural"="water"]'),
        ("hazard", '["waterway"~"^(river|stream|canal|drain)$"]'),
        ("hazard", '["natural"="wetland"]'),
        ("obstacle", '["building"]'),
    ],
    "wildfire": [
        ("hazard", '["landuse"="forest"]'),
        ("hazard", '["natural"~"^(wood|scrub|heath)$"]'),
        ("obstacle", '["natural"="water"]'),
        ("obstacle", '["building"]'),
    ],
    "industrial": [
        ("hazard", '["landuse"="industrial"]'),
        ("hazard", '["man_made"~"^(works|storage_tank|chimney)$"]'),
        ("hazard", '["power"~"^(plant|substation)$"]'),
        ("obstacle", '["building"]'),
    ],
    "earthquake": [
        ("hazard", '["highway"~"^(motorway|trunk)$"]'),
        ("hazard", '["bridge"="yes"]'),
        ("obstacle", '["building"]'),
    ],
}


# Tag filters worth a relation query: big areas (lakes, forest, industrial land) are often multipolygon relations.
# Buildings, roads and bridges are ways, so asking for their relations only makes Overpass work harder.
AREA_TAGS = ('"natural"="water"', '"natural"="wetland"', '"landuse"="forest"', '"natural"~"^(wood|scrub|heath)$"', '"landuse"="industrial"')


def build_query(scenario_type: str, south: float, west: float, north: float, east: float) -> str:
    """Overpass QL: every way (and, for large areas, multipolygon relation) matching this type's rules in the bounding box."""
    bbox = f"({south:.6f},{west:.6f},{north:.6f},{east:.6f})"
    rules = RULES.get(scenario_type, RULES["earthquake"])
    parts = []
    for _, tag_filter in rules:
        parts.append(f"  way{tag_filter}{bbox};")
        if any(tag in tag_filter for tag in AREA_TAGS):
            parts.append(f"  relation{tag_filter}[\"type\"=\"multipolygon\"]{bbox};")
    # [maxsize] makes Overpass refuse absurdly large answers instead of timing out our request.
    return "[out:json][timeout:20][maxsize:30000000];\n(\n" + "\n".join(parts) + "\n);\nout geom qt;"


# ---------------------------------------------------------------------------------------------- fetch
def _endpoints() -> list[str]:
    configured = getattr(settings, "OVERPASS_URLS", "")
    urls = [u.strip() for u in configured.split(",") if u.strip()] if configured else []
    return urls or list(DEFAULT_ENDPOINTS)


def _query_one(url: str, body: bytes, timeout: float) -> list[dict]:
    """Ask one Overpass server.  Returns the elements, or raises (OSError, ValueError, OverpassError...)."""
    started = time.monotonic()
    request = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:   # noqa: S310 (fixed https URLs)
        payload = json.load(response)
    if "elements" not in payload:
        raise OverpassError("Unexpected reply from Overpass.")
    # An overloaded server answers 200 with a "remark" and a half-empty result: treat that as a failure, not as "no features".
    if "runtime error" in str(payload.get("remark", "")):
        raise OverpassError(f"Overpass gave up: {payload['remark']}")
    logger.info("Overpass %s answered in %.1fs with %d elements", url, time.monotonic() - started, len(payload["elements"]))
    return payload["elements"]


def fetch_elements(scenario_type: str, south: float, west: float, north: float, east: float,
                   timeout: float = 30.0) -> list[dict]:
    """Ask every Overpass server at the same time and use the first good answer.

    The public servers are free and often busy; asking them in parallel means one slow or down server costs
    nothing (the wait is the fastest server's, never the sum of them).  Raises ``OverpassError`` if all fail.
    """
    body = urllib.parse.urlencode({"data": build_query(scenario_type, south, west, north, east)}).encode()
    urls = _endpoints()
    errors: list[str] = []
    started = time.monotonic()
    for attempt in range(2):
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(urls))
        try:
            futures = {pool.submit(_query_one, url, body, max(5.0, timeout - (time.monotonic() - started))): url for url in urls}
            for done in concurrent.futures.as_completed(futures):
                try:
                    return done.result()
                # URLError/TimeoutError are OSErrors; resets and truncated replies come from http.client; bad JSON is a ValueError.
                except (OSError, http.client.HTTPException, ValueError, OverpassError) as exc:
                    reason = str(getattr(exc, "reason", exc))
                    errors.append(reason)
                    logger.warning("Overpass endpoint %s failed: %s", futures[done], reason)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)    # do not wait for the slower servers once we have an answer
        # Everyone failed.  If that happened fast (502s from a busy server) try once more; a timeout means give up.
        if attempt == 0 and time.monotonic() - started < 8:
            time.sleep(2)
            continue
        break
    raise OverpassError(
        f"OpenStreetMap (Overpass) is not responding right now ({errors[0] if errors else 'no server configured'}). "
        "Try again in a minute, or untick the option to use the seeded map instead."
    )


# ---------------------------------------------------------------------------------------- geometry
def _line(nodes: list[dict]) -> LineString | None:
    # Overpass can send null for nodes it could not load, so skip anything that is not a full lat/lon pair.
    coords = [(n["lon"], n["lat"]) for n in nodes if isinstance(n, dict) and "lon" in n and "lat" in n]
    return LineString(coords, srid=geo.SRID) if len(coords) >= 2 else None


def _polygons_and_lines(element: dict) -> tuple[list[Polygon], list[LineString]]:
    """Turn one OSM way or multipolygon relation into polygons (areas) and lines (rivers, open shorelines)."""
    polys: list[Polygon] = []
    lines: list[LineString] = []
    if element["type"] == "way":
        ln = _line(element.get("geometry") or [])
        if ln is None:
            return polys, lines
        # A closed way is an area unless it is tagged as a waterway/road (those stay lines).
        if ln.closed and len(ln) >= 4 and "waterway" not in element.get("tags", {}) and "highway" not in element.get("tags", {}):
            polys.append(Polygon(ln.coords, srid=geo.SRID))
        else:
            lines.append(ln)
    else:   # multipolygon relation: stitch the outer member ways into closed rings
        outer = [ln for m in element.get("members", []) if m.get("role") == "outer" and (ln := _line(m.get("geometry") or [])) is not None]
        if not outer:
            return polys, lines
        merged = MultiLineString(outer, srid=geo.SRID).merged
        for ring in (merged if merged.geom_type == "MultiLineString" else [merged]):
            if ring.closed and len(ring) >= 4:
                polys.append(Polygon(ring.coords, srid=geo.SRID))
            else:
                lines.append(ring)    # clipped / incomplete ring: keep the shoreline as a line
    return polys, lines


def _matches(tags: dict, tag_filter: str) -> bool:
    """Does an element's tag dictionary satisfy one of our RULES filters (e.g. ``["natural"="water"]``)?"""
    for key, op, value in re.findall(r'\["([^"]+)"(?:(=|~)"([^"]*)")?\]', tag_filter):
        if key not in tags:
            return False
        if op == "=" and tags[key] != value:
            return False
        if op == "~" and not re.search(value, tags[key]):
            return False
    return True


def rasterise(elements: list[dict], scenario_type: str, origin_lng: float, origin_lat: float,
              cell_size_m: float, size: int) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """Convert OSM elements into ``(obstacle_cells, hazard_cells)`` on the scenario grid.

    Two steps: turn each element into polygons tagged "hazard" or "obstacle" (``_collect_shapes``), then mark
    every grid cell that is covered enough by one kind of shape (``_covered_cells``).
    """
    rules = RULES.get(scenario_type, RULES["earthquake"])
    dlng, dlat = geo.deg_per_metre(origin_lat)
    ribbon = LINE_HALF_WIDTH_M * (dlat + dlng) / 2     # metres -> degrees (they differ by <1 % at these latitudes)
    shapes = _collect_shapes(elements, rules, ribbon)

    obstacles = _covered_cells(shapes["obstacle"], OBSTACLE_COVERAGE, origin_lng, origin_lat, cell_size_m, size)
    hazards = _covered_cells(shapes["hazard"], HAZARD_COVERAGE, origin_lng, origin_lat, cell_size_m, size)
    return obstacles, hazards - obstacles           # a cell cannot be both; impassable wins


def _collect_shapes(elements: list[dict], rules, ribbon: float) -> dict[str, list[Polygon]]:
    """Sort the OSM elements into ``{"hazard": [...], "obstacle": [...]}`` using this disaster type's rules."""
    shapes: dict[str, list[Polygon]] = {"hazard": [], "obstacle": []}
    for el in elements:
        role = next((r for r, f in rules if _matches(el.get("tags", {}), f)), None)
        if role is None:
            continue
        polys, lines = _polygons_and_lines(el)
        # Stitched OSM rings are often self-touching; buffer(0) repairs them (GEOS refuses to intersect invalid polygons).
        shapes[role].extend(p if p.valid else p.buffer(0) for p in polys)
        for ln in lines:
            shapes[role].append(ln.buffer(ribbon, quadsegs=2))    # a river or road becomes a thin strip
    return shapes


def _covered_cells(shapes: list[Polygon], threshold: float, origin_lng: float, origin_lat: float,
                   cell_size_m: float, size: int) -> set[tuple[int, int]]:
    """Every grid cell where the shapes together cover at least ``threshold`` (a fraction) of the cell."""
    cells: set[tuple[int, int]] = set()
    for x in range(size):
        for y in range(size):
            cell = geo.cell_polygon(origin_lng, origin_lat, cell_size_m, x, y)
            cx0, cy0, cx1, cy1 = cell.extent
            covered = 0.0
            for shape in shapes:
                sx0, sy0, sx1, sy1 = shape.extent      # cheap bounding-box test before the real intersection
                if sx1 < cx0 or sx0 > cx1 or sy1 < cy0 or sy0 > cy1:
                    continue
                try:
                    covered += cell.intersection(shape).area
                except GEOSException:      # a still-invalid shape must cost one feature, not the whole scenario
                    continue
                if covered / cell.area >= threshold:
                    cells.add((x, y))
                    break
    return cells


# ----------------------------------------------------------------------------------------------- cache
def fetch_cached(scenario_type: str, south: float, west: float, north: float, east: float, max_age_days: int = 30) -> list[dict]:
    """``fetch_elements`` with a database cache: fresh copy -> use it; download -> save it; download fails -> use any old copy."""
    from missions.models import OsmSnapshot    # imported here because this module loads before Django's models are ready

    key = f"{south:.5f},{west:.5f},{north:.5f},{east:.5f}"
    snapshot = OsmSnapshot.objects.filter(scenario_type=scenario_type, bbox_key=key).first()
    if snapshot and snapshot.fetched_at > timezone.now() - timedelta(days=max_age_days):
        logger.info("Overpass cache hit for %s %s", scenario_type, key)
        return snapshot.elements
    try:
        elements = fetch_elements(scenario_type, south, west, north, east)
    except OverpassError:
        if snapshot:
            logger.warning("Overpass unavailable: using the older saved copy of %s %s", scenario_type, key)
            return snapshot.elements
        raise
    OsmSnapshot.objects.update_or_create(scenario_type=scenario_type, bbox_key=key, defaults={"elements": elements})
    return elements
