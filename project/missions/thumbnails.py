"""Tiny SVG preview of a scenario's grid (hazards, obstacles, base, target and the rover's route).

The dashboard shows one per scenario card.  It is drawn on the server from the cell numbers, so the
browser only downloads a ~2 kB image instead of the full GeoJSON layers for every scenario.
"""
from xml.sax.saxutils import escape

PALETTE = {
    "background": "#0c1a24", "obstacle": "#56626f", "hazard": "#e0742a",
    "route": "#36d6e7", "base": "#ffffff", "target": "#ff5d6c",
}


def build_svg(size: int, obstacles, hazards, route, base, target, title: str = "") -> str:
    """Return an SVG string.  ``obstacles``/``hazards``/``route`` are iterables of ``(x, y)`` cells.

    Grid y grows north, SVG y grows down, so every row is flipped (``size - 1 - y``) to keep north at the top.
    """
    def flip(y: int) -> int:
        return size - 1 - y

    cells = []
    for colour, group in ((PALETTE["obstacle"], obstacles), (PALETTE["hazard"], hazards)):
        cells.extend(f'<rect x="{x}" y="{flip(y)}" width="1.02" height="1.02" fill="{colour}"/>' for x, y in group)
    route_pts = " ".join(f"{x + 0.5:.1f},{flip(y) + 0.5:.1f}" for x, y in route)
    line = (f'<polyline points="{route_pts}" fill="none" stroke="{PALETTE["route"]}" stroke-width="0.32" '
            'stroke-linejoin="round" stroke-linecap="round" opacity="0.95"/>') if route_pts else ""
    marks = (
        f'<rect x="{base[0] + 0.1}" y="{flip(base[1]) + 0.1}" width="0.8" height="0.8" fill="{PALETTE["base"]}"/>'
        f'<circle cx="{target[0] + 0.5}" cy="{flip(target[1]) + 0.5}" r="0.55" fill="{PALETTE["target"]}"/>'
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" role="img" '
        f'aria-label="{escape(title or "Scenario grid preview")}" shape-rendering="crispEdges">'
        f'<rect width="{size}" height="{size}" fill="{PALETTE["background"]}"/>'
        f'{"".join(cells)}{line}{marks}</svg>'
    )
