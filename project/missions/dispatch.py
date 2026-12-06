"""Dispatch: choose the nearest capable rover for an emergency and plan its route.

The "which rover?" question is answered by the database using GeoDjango's ORM (``Distance`` annotation
ordered nearest-first), not by hand-written SQL.  The route is then planned with the same A* as the
rest of the app.  Raw spatial SQL is kept in ``missions.spatial`` for queries the ORM cannot express.
"""
from __future__ import annotations

from django.contrib.gis.db.models.functions import Distance
from django.contrib.gis.geos import LineString

from missions.models import Incident, RoverStation, Scenario
from missions.simulation import geo, persistence
from missions.simulation import stations as station_planner
from missions.simulation.world import shortest_path

ROVER_SPEED_MPS = 2.5   # assumed driving speed, used only to turn route length into a travel time


class InvalidIncident(ValueError):
    """The requested incident cannot happen there (outside the map, blocked, ...).  The API answers 400."""


class NoRoverAvailable(Exception):
    """Every capable rover is cut off or too far for its battery.  The API answers 409 Conflict."""


def dispatch_incident(
    scenario: Scenario, *, user=None, incident_type: str | None = None, seed: int | None = None,
    lng: float | None = None, lat: float | None = None,
) -> Incident:
    """Report an emergency on ``scenario`` and send the closest capable rover.

    With no ``lng``/``lat`` the emergency is random (but reproducible from ``seed``).  Three steps:

    1. Work out what the emergency is and where it is (``_pick_emergency``).
    2. Choose the rover: nearest first, equipped ones before general-purpose ones (``_choose_rover``).
    3. Save the incident with the route and a plain-English reason (``_explain_choice``).
    """
    all_stations = persistence.ensure_stations(scenario)
    world = persistence.world_from_scenario(scenario)
    seed = persistence.random_seed() if seed is None else seed
    kind, cell = _pick_emergency(scenario, world, all_stations, seed, incident_type, lng, lat)

    o_lng, o_lat = scenario.origin.x, scenario.origin.y
    where = geo.cell_centre(o_lng, o_lat, scenario.cell_size_m, *cell)
    required = RoverStation.SPECIALTY_FOR_INCIDENT[kind]
    station, path, cost, nearest_overall = _choose_rover(scenario, world, where, cell, kind, required)

    # The route is the station's own position followed by the centre of each cell on the A* path.
    points = [station.position] + [geo.cell_centre(o_lng, o_lat, scenario.cell_size_m, x, y) for x, y in path]
    route_length_m = len(path) * scenario.cell_size_m
    return Incident.objects.create(
        scenario=scenario, incident_type=kind, required_specialty=required, seed=seed,
        cell_x=cell[0], cell_y=cell[1], location=where, station=station, used_fallback=station.specialty != required,
        distance_m=round(station.distance.m, 1),
        route=LineString([(p.x, p.y) for p in points], srid=geo.SRID),
        route_length_m=route_length_m, battery_cost=round(cost, 2), eta_s=round(route_length_m / ROVER_SPEED_MPS, 1),
        reason=_explain_choice(station, nearest_overall, kind, required),
        created_by=user if getattr(user, "is_authenticated", False) else None,
    )


def _pick_emergency(scenario, world, all_stations, seed, incident_type, lng, lat) -> tuple[str, tuple[int, int]]:
    """Step 1: the emergency's type and grid cell.  Random unless the caller gave a spot (``lng``/``lat``) or a type."""
    if (lng is None) != (lat is None):
        raise InvalidIncident("Give both lng and lat, or neither (neither means a random spot).")
    station_cells = {(s.cell_x, s.cell_y) for s in all_stations}
    chosen_cell = None
    if lng is not None:
        chosen_cell = geo.cell_at(scenario.origin.x, scenario.origin.y, scenario.cell_size_m, scenario.grid_size, lng, lat)
        if chosen_cell is None:
            raise InvalidIncident("That spot is outside this map.")
        if not world.passable(chosen_cell):
            raise InvalidIncident("That spot is blocked by an obstacle, so no rover could reach it.")
        if chosen_cell in station_cells:
            raise InvalidIncident("There is already a rover station on that spot. Pick another.")
    try:
        return station_planner.pick_incident(world, scenario.scenario_type, seed, station_cells, incident_type, chosen_cell)
    except ValueError as exc:
        raise InvalidIncident(str(exc)) from exc


def _choose_rover(scenario, world, where, cell, kind, required):
    """Step 2: rank the stations by distance (the database does this), then take the first one that can make the trip.

    Returns ``(station, path, cost, nearest_overall)``.  ``station.distance`` is the straight-line distance in metres.
    """
    # The ORM does the spatial work: ST_DistanceSpheroid in metres, nearest first.
    ranked = scenario.stations.annotate(distance=Distance("position", where, spheroid=True)).order_by("distance", "code")
    candidates = [*ranked.filter(specialty=required), *ranked.filter(specialty=RoverStation.Specialty.GENERAL)]
    for station in candidates:
        found = shortest_path(world, (station.cell_x, station.cell_y), cell)
        if found is not None and found[1] <= scenario.initial_battery:   # a route exists and the battery lasts
            return station, found[0], found[1], ranked.first()
    specialty_name = RoverStation.Specialty(required).label.lower()
    raise NoRoverAvailable(
        f"No {specialty_name} or general-purpose rover can reach this {kind}: every route is blocked "
        "or longer than a battery lasts."
    )


def _explain_choice(station, nearest_overall, kind, required) -> str:
    """Step 3: say why this rover was sent, and mention a nearer rover that was passed over for not being equipped."""
    specialty_name = RoverStation.Specialty(required).label.lower()
    metres = round(station.distance.m)
    if station.specialty != required:
        return (f"No {specialty_name} rover could get there, so the nearest general-purpose rover, "
                f"{station.label}, was sent ({metres} m away).")
    reason = f"{station.label} is the closest {specialty_name} rover, {metres} m from the {kind}."
    if nearest_overall.pk != station.pk:
        reason += (f" The closest station overall was {nearest_overall.label} "
                   f"({nearest_overall.get_specialty_display().lower()}, {round(nearest_overall.distance.m)} m), "
                   f"but it is not equipped for a {kind}.")
    return reason
