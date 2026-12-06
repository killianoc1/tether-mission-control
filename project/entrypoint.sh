#!/bin/sh
# Container entry point.  It only hands over to the command (Gunicorn for "web").
#
# One-off release work (migrations, collecting static files, demo data) is deliberately NOT done here: with several
# replicas or restarts it would run every time, and a slow migration would delay every start.  It runs once per deploy
# in the separate "release" service in docker-compose.yml, and "web" starts only after that has succeeded.
set -e
exec "$@"
