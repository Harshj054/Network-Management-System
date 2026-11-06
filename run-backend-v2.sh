#!/bin/bash
# Supervisor loop for the V2 backend. Runs inside a detached screen session so
# it survives the shell that started it, and restarts uvicorn if it is killed.
cd /root/Network-Management-System/V2/backend
source venv/bin/activate
export DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/nms_db_v2"
export ALLOWED_ORIGINS="http://localhost:5000,http://127.0.0.1:5000,http://192.168.2.190:5000"
export REDIS_URL="redis://localhost:6379/1"
# The API can spawn the poller itself (POST /api/poller/start), and that
# child inherits this environment. Without these it would fall back to the
# 7-day default and quietly delete three weeks more history than intended.
export METRICS_RETENTION_DAYS=30
export POLLER_SNMP_CONCURRENCY=512
export POLLER_PING_CONCURRENCY=128
# Names this process in the audit trail. Changes made by a worker are
# attributed to "system:<this value>", so an unset component would record
# every poller-driven inventory change as "system:api" and make the trail
# lie about where it came from.
export NMS_COMPONENT="api"
# FERNET_KEY intentionally left to backend/.env — see start-v2.sh.
while true; do
  echo "=== starting uvicorn at $(date -Is) ==="
  uvicorn app.main:app --host 0.0.0.0 --port 5010
  echo "=== uvicorn exited (rc=$?) at $(date -Is), restarting in 3s ==="
  sleep 3
done
