#!/bin/bash
# Build and start the whole NetOrbit stack in Docker: frontend :3000, backend :3010,
# PostgreSQL (localhost :5433), Redis, poller and compliance worker.
# Settings come from .env (see .env.example). Safe to run repeatedly.
set -eu
cd "$(dirname "$0")"
[ -f .env ] || { echo "No .env here. Copy .env.example to .env and edit it first." >&2; exit 1; }
docker compose up -d --build --wait "$@"
docker compose ps
echo "Frontend http://$(hostname -I | awk '{print $1}'):$(sed -n 's/^FRONTEND_PORT=//p' .env | grep . || echo 3000)"
echo "Logs: docker compose logs -f backend poller compliance"
