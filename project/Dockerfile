# Two stages: dependencies are installed in a throw-away "build" stage and only the finished virtualenv is copied into the
# runtime image, so pip's caches and build state never ship.  The runtime image runs Gunicorn as an unprivileged user.

# ---- build stage ---------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
# Only requirements.txt is copied first, so this layer is rebuilt only when the dependencies change, not on every code edit.
COPY requirements.txt .
RUN pip install -r requirements.txt

# ---- runtime stage -------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    WEB_CONCURRENCY=3

# GeoDjango needs GDAL, GEOS and PROJ at runtime.  The -dev packages are kept deliberately: they provide the unversioned
# libgdal.so / libgeos_c.so names Django looks for, and that lookup is the same on Intel and Apple-silicon builds.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gdal-bin libgdal-dev libgeos-dev libproj-dev binutils \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 app
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
# --chown on COPY sets ownership as the files are written; a separate "chown -R" would duplicate the whole tree in a new layer.
COPY --chown=app:app . .
COPY --chown=app:app --chmod=0755 entrypoint.sh /app/entrypoint.sh
# STATIC_ROOT.  When a named volume is mounted here for the first time Docker copies this directory's owner onto it,
# which is what lets the unprivileged "app" user fill it in the release step.
RUN mkdir -p /app/staticfiles && chown app:app /app/staticfiles
USER app

EXPOSE 8000
ENTRYPOINT ["/app/entrypoint.sh"]
# Gunicorn reads WEB_CONCURRENCY (the number of worker processes) from the environment.  Access and error logs go to stdout/stderr
# so "docker compose logs web" shows them.  --timeout covers the slowest request (generating a large scenario).
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--timeout", "90", "--access-logfile", "-", "--error-logfile", "-"]
