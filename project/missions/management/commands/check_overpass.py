"""Diagnose the OpenStreetMap (Overpass) connection from inside the running container.

    docker compose exec web python manage.py check_overpass --lat 53.21 --lng -6.36 --type flood

For every Overpass server it shows: the IP addresses the name resolves to, whether a TCP connection opens,
and how long the real scenario query takes (or the exact error).  Use it before a demo to confirm that
"Use real OpenStreetMap hazards" will work from the machine that runs the app.
"""
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse

from django.core.management.base import BaseCommand

from missions.simulation import geo, osm


class Command(BaseCommand):
    help = "Test the connection to each Overpass server with the real scenario query."

    def add_arguments(self, parser):
        parser.add_argument("--lat", type=float, default=53.0106)
        parser.add_argument("--lng", type=float, default=-6.329)
        parser.add_argument("--type", default="flood", choices=sorted(osm.RULES))
        parser.add_argument("--timeout", type=float, default=40.0)

    def handle(self, *args, **opts):
        o_lng, o_lat = geo.origin_for_centre(opts["lng"], opts["lat"], 25.0, 15)
        w, s, e, n = geo.grid_extent(o_lng, o_lat, 25.0, 15).extent
        body = urllib.parse.urlencode({"data": osm.build_query(opts["type"], s, w, n, e)}).encode()
        self.stdout.write(f"Query: {opts['type']} around ({opts['lat']}, {opts['lng']}), {len(body)} bytes\n")

        for url in osm._endpoints():
            host = urlparse(url).hostname
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{host}"))
            try:
                addrs = sorted({(a[0].name, a[4][0]) for a in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})
            except OSError as exc:
                self.stdout.write(self.style.ERROR(f"  DNS lookup failed: {exc}"))
                continue
            for family, ip in addrs:
                t = time.monotonic()
                try:
                    socket.create_connection((ip, 443), timeout=5).close()
                    self.stdout.write(f"  TCP {family:<9} {ip:<40} opens in {time.monotonic() - t:.2f}s")
                except OSError as exc:
                    self.stdout.write(self.style.WARNING(f"  TCP {family:<9} {ip:<40} FAILED: {exc}"))

            request = urllib.request.Request(url, data=body, headers={"User-Agent": osm.USER_AGENT, "Accept": "application/json"})
            t = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=opts["timeout"]) as response:
                    raw = response.read()
                self.stdout.write(self.style.SUCCESS(
                    f"  Query: HTTP {response.status}, {len(raw):,} bytes in {time.monotonic() - t:.1f}s"))
            except urllib.error.HTTPError as exc:
                self.stdout.write(self.style.ERROR(f"  Query: HTTP {exc.code} {exc.reason} after {time.monotonic() - t:.1f}s"))
            except Exception as exc:   # noqa: BLE001 - this is a diagnostic: show whatever went wrong
                self.stdout.write(self.style.ERROR(f"  Query: {type(exc).__name__}: {exc} after {time.monotonic() - t:.1f}s"))
        self.stdout.write("")
