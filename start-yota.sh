#!/bin/bash
# Build and start the whole NetOrbit stack in Docker: frontend :3000, backend :3010,
# PostgreSQL (localhost :5433), Redis, poller, compliance worker, and the device
# web UI proxy on :3100-3149.
# Settings come from .env (see .env.example). Safe to run repeatedly.
set -eu
cd "$(dirname "$0")"
[ -f .env ] || { echo "No .env here. Copy .env.example to .env and edit it first." >&2; exit 1; }
docker compose up -d --build --wait "$@"
docker compose ps
echo "Frontend http://$(hostname -I | awk '{print $1}'):$(sed -n 's/^FRONTEND_PORT=//p' .env | grep . || echo 3000)"
echo "Device web UIs on ports $(sed -n 's/^WEBUI_PROXY_PORTS=//p' .env | grep . || echo 3100-3149) (open them in the firewall too)"
echo "Logs: docker compose logs -f backend poller compliance webproxy"
