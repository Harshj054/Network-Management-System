#!/bin/bash
# Supervisor loop for the V2 vite dev server, mirroring run-backend-v2.sh.
# 127.0.0.1:5000 belongs to the datadog agent, so this binds the LAN address.
cd /root/Network-Management-System/V2/frontend
while true; do
  echo "=== starting vite at $(date -Is) ==="
  npx vite --config vite.config.v2.js
  echo "=== vite exited (rc=$?) at $(date -Is), restarting in 3s ==="
  sleep 3
done
