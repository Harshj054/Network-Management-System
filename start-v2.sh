#!/bin/bash
# Second NMS instance — frontend :5000, backend :5010, database nms_db_v2.
# Deliberately isolated from the existing deployment on :3000 / :3010 / nms_db.
# Only kills processes matching THIS instance's ports.

cd "$(dirname "$0")"
ROOT="$(pwd)"

echo "=== Stopping any previous v2-instance services ==="
BACK_PID=$(ss -ltnp 2>/dev/null | grep ':5010' | grep -oP 'pid=\K[0-9]+' | head -1)
[ -n "$BACK_PID" ] && kill "$BACK_PID" 2>/dev/null
pkill -f "vite.config.v2.js" 2>/dev/null
# The poller writes its own pid into this instance's lockfile; V1's poller uses
# a lockfile under its own tree, so this can never target the other deployment.
POLL_PID=$(cat "$(dirname "$0")/backend/storage/poller.lock" 2>/dev/null)
[ -n "$POLL_PID" ] && kill "$POLL_PID" 2>/dev/null
sleep 1

# --- Instance-specific settings (env wins over backend/.env in pydantic-settings)
export DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/nms_db_v2"
export ALLOWED_ORIGINS="http://localhost:5000,http://127.0.0.1:5000,http://192.168.2.190:5000"
export REDIS_URL="redis://localhost:6379/1"   # separate redis logical db
export METRICS_RETENTION_DAYS=30              # raw-sample retention for the poller
export POLLER_SNMP_CONCURRENCY=512
export POLLER_PING_CONCURRENCY=128
# Names this process in the audit trail. Changes made by a worker are
# attributed to "system:<this value>", so an unset component would record
# every poller-driven inventory change as "system:api" and make the trail
# lie about where it came from.
export NMS_COMPONENT="api"

# FERNET_KEY is deliberately NOT overridden here. The credentials in nms_db_v2
# decrypt under the key already in backend/.env; forcing another instance's key
# makes decrypt_value() raise, and the poller then falls back to sending the
# raw ciphertext as the community string — every SNMP poll fails auth.

echo "=== Starting backend on :5010 (db: nms_db_v2) ==="
cd "$ROOT/backend"
source venv/bin/activate
uvicorn app.main:app --host 0.0.0.0 --port 5010 > /tmp/nms_v2_backend.log 2>&1 &
BACKEND_PID=$!

echo "=== Starting SNMP poller (db: nms_db_v2) ==="
# Only devices with an SNMP credential attached are polled, so this does not
# duplicate the other deployment's load across the full 1024-device inventory.
# NMS_COMPONENT overridden per-process: this script exports "api" for
# uvicorn above, and the poller would otherwise inherit it and record its
# inventory changes as the API's.
NMS_COMPONENT=poller nohup python poller_worker.py --interval 30 > /tmp/nms_v2_poller.log 2>&1 &
POLLER_PID=$!

echo "=== Starting frontend on :5000 ==="
cd "$ROOT/frontend"
npx vite --config vite.config.v2.js > /tmp/nms_v2_frontend.log 2>&1 &
FRONTEND_PID=$!

sleep 5

echo ""
echo "=============================================="
echo "  NMS v2 instance started"
echo "=============================================="
echo "  Frontend: http://192.168.2.190:5000  (PID: $FRONTEND_PID)"
echo "            (127.0.0.1:5000 is taken by the datadog agent — use the LAN IP)"
echo "  Backend:  http://localhost:5010  (PID: $BACKEND_PID)"
echo "  Poller:   30s interval          (PID: $POLLER_PID)"
echo "  Database: nms_db_v2   Redis db: 1"
echo ""
echo "  Logs: /tmp/nms_v2_backend.log  /tmp/nms_v2_frontend.log"
echo "  Stop: pkill -f 'uvicorn.*--port 5010'; pkill -f vite.config.v2.js"
echo "=============================================="
