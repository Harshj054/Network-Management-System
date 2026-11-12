#!/bin/bash
# Stop the NetOrbit containers. The database volume and backend/storage are kept.
set -eu
cd "$(dirname "$0")"
docker compose --profile syslog down
