"""Tell the client how long the database work took, using the standard ``Server-Timing`` response header.

Browsers show it in the Network tab (Timing), and the front end reads it to print "query took N ms" under a spatial
result.  Only the time spent inside the database driver is counted, so it shows what PostGIS cost, not Python.
"""
import time

from django.db import connection


class ServerTimingMixin:
    """Add ``Server-Timing: db;dur=<ms>;desc="<n> queries"`` to every response of the viewset."""

    def dispatch(self, request, *args, **kwargs):
        durations = []

        def timed(execute, sql, params, many, context):
            start = time.perf_counter()
            try:
                return execute(sql, params, many, context)
            finally:
                durations.append(time.perf_counter() - start)

        with connection.execute_wrapper(timed):
            response = super().dispatch(request, *args, **kwargs)
        response["Server-Timing"] = f'db;dur={sum(durations) * 1000:.1f};desc="{len(durations)} queries"'
        return response
