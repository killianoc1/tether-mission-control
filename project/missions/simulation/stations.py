"""Where rover stations are parked and where random incidents happen (pure Python, no database).

Everything here is seeded, so the same scenario always gets the same stations, and the same
incident seed always produces the same emergency.  The Django side lives in ``missions.dispatch``.
"""
from __future__ import annotations

import random
import string

from .world import Cell, GridWorld

# The kinds of emergency a rover can be sent to.  These are the same four names as the scenario types.
INCIDENT_TYPES = ("flood", "wildfire", "industrial", "earthquake")

# One general-purpose rover, one specialist for each emergency, and a second specialist for the
# scenario's own theme (a flood map gets two water rovers), so "the closest water rover" is a real choice.
_BASE_FLEET = ("general", "water", "fire", "hazmat", "rescue")
_THEME_SPECIALIST = {"flood": "water", "wildfire": "fire", "industrial": "hazmat", "earthquake": "rescue"}


def _rover_code(rng: random.Random, taken: set[str]) -> str:
    """A short, readable rover name like ``21AB`` that no other rover in the scenario has."""
    while True:
        code = f"{rng.randrange(10, 100)}{rng.choice(string.ascii_uppercase)}{rng.choice(string.ascii_uppercase)}"
        if code not in taken:
            taken.add(code)
            return code


def plan_stations(world: GridWorld, scenario_type: str, seed: int) -> list[tuple[str, str, Cell]]:
    """Choose ``(code, specialty, cell)`` for every station on the map.

    Stations sit on safe, passable cells (not hazards, obstacles, the base or the target) and are spread
    out: each new one goes on the free cell that is farthest from all the stations already placed.
    """
    rng = random.Random(f"tether-stations:{seed}:{scenario_type}:{world.size}")
    specialties = list(_BASE_FLEET) + [_THEME_SPECIALIST.get(scenario_type, "general")]
    rng.shuffle(specialties)

    blocked = world.obstacles | world.hazards | {world.base, world.target}
    free = [(x, y) for x in range(world.size) for y in range(world.size) if (x, y) not in blocked]
    rng.shuffle(free)   # the shuffle breaks ties between equally good cells, deterministically
    placed: list[Cell] = [world.base]   # the base counts as occupied, so stations do not crowd it
    chosen: list[Cell] = []
    for _ in range(min(len(specialties), len(free))):
        best = max(free, key=lambda c: min(abs(c[0] - p[0]) + abs(c[1] - p[1]) for p in placed))
        free.remove(best)
        placed.append(best)
        chosen.append(best)

    taken: set[str] = set()
    return [(_rover_code(rng, taken), specialty, cell) for specialty, cell in zip(specialties, chosen)]


def pick_incident(
    world: GridWorld, scenario_type: str, seed: int, station_cells: set[Cell],
    incident_type: str | None = None, cell: Cell | None = None,
) -> tuple[str, Cell]:
    """An emergency: its type and the cell it happens on.  Random unless the caller fixes the type or the cell.

    An emergency of the scenario's own type (a flood on a flood map) breaks out inside the existing
    hazard zone; any other type can happen on any passable cell.  Stations are never chosen.
    The type is drawn first, so a given seed gives the same type whether or not the user chose the spot.
    """
    rng = random.Random(f"tether-incident:{seed}:{scenario_type}:{world.size}")
    kind = incident_type or rng.choice(INCIDENT_TYPES)
    if cell is not None:   # the user clicked the map: only the type is left to chance
        return kind, cell
    passable = [
        (x, y) for x in range(world.size) for y in range(world.size)
        if world.passable((x, y)) and (x, y) not in station_cells
    ]
    in_hazard = [c for c in passable if c in world.hazards]
    pool = in_hazard if kind == scenario_type and in_hazard else passable
    if not pool:
        raise ValueError("There is nowhere on this map for an incident to happen.")
    return kind, rng.choice(sorted(pool))
