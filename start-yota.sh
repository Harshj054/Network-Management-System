#!/bin/bash
# Start the YOTA NMS instance: frontend :3000, backend :3010, Docker DB :5433, Redis :6380.
# Only touches nms_yota_* screen sessions and containers, so the original NMS is unaffected.
# Safe to run repeatedly: a session that is already running is left alone.
set -eu

ROOT="$(cd "$(dirname "$0")" && pwd)"
BACKEND="$ROOT/backend"

docker compose -f "$ROOT/docker-compose.yota.yml" up -d --wait

# The database, Redis and CORS settings come from backend/.env. The workers read these
# directly from the process environment, not .env. Without the retention value the poller
# falls back to 7 days and deletes older metrics.
export METRICS_RETENTION_DAYS=30
export POLLER_SNMP_CONCURRENCY=512
export POLLER_PING_CONCURRENCY=128

supervise() {
    local name="$1" dir="$2" command="$3"
    if screen -ls 2>/dev/null | grep -q "[0-9]\+\.${name}[[:space:]]"; then
        echo "$name already running"
        return
    fi
    screen -dmS "$name" bash -c "cd '$dir' && while true; do $command; echo \"exited rc=\$?, restarting in 5s\"; sleep 5; done"
    echo "$name started"
}

supervise nms_yota_backend "$BACKEND" \
    "NMS_COMPONENT=api venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 3010 >> /tmp/nms_yota_backend.log 2>&1"
supervise nms_yota_poller "$BACKEND" \
    "NMS_COMPONENT=poller venv/bin/python poller_worker.py --interval 30 >> /tmp/nms_yota_poller.log 2>&1"
supervise nms_yota_compliance "$BACKEND" \
    "NMS_COMPONENT=compliance venv/bin/python compliance_worker.py --interval 3600 >> /tmp/nms_yota_compliance.log 2>&1"
supervise nms_yota_frontend "$ROOT/frontend" \
    "npx vite --config vite.config.js --strictPort >> /tmp/nms_yota_frontend.log 2>&1"

echo "Frontend http://192.168.2.190:3000   Backend http://192.168.2.190:3010"
echo "Logs: /tmp/nms_yota_{backend,poller,compliance,frontend}.log"
