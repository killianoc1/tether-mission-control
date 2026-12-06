"""Health endpoints for Docker, nginx and the cloud host.

* ``/health/live/``  - is the process up?  No dependencies, so it answers even when the database is down.
* ``/health/ready/`` - can it do its job?  Asks PostgreSQL for the PostGIS version, which proves the database is
  reachable, the extension is installed and the connection works.  Returns 503 until then, so a start-up order
  problem shows up as "not ready" instead of as errors on the first real request.

Both are excluded from the HTTPS redirect (``SECURE_REDIRECT_EXEMPT`` in settings): the probes run over plain HTTP
inside the container network.
"""
from django.db import DatabaseError, connection
from django.http import HttpResponse, JsonResponse


def live(_request):
    return HttpResponse("ok", content_type="text/plain")


def ready(_request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT PostGIS_Version()")
            postgis = cursor.fetchone()[0]
    except DatabaseError as exc:
        return JsonResponse({"status": "unavailable", "database": "down", "detail": type(exc).__name__}, status=503)
    return JsonResponse({"status": "ok", "database": "up", "postgis": postgis.split()[0]})
