#!/bin/bash
# Supervisor for the V2 compliance worker, mirroring run-poller-v2.sh.
cd /root/Network-Management-System/V2/backend
source venv/bin/activate
export DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/nms_db_v2"
export REDIS_URL="redis://localhost:6379/1"
# Names this process in the audit trail; runs it starts are attributed to
# "system:compliance" rather than to the API.
export NMS_COMPONENT="compliance"
# Hourly. The checks read one snapshot and finish in a few seconds, so the
# cost is negligible; the interval is about how fresh the posture needs to
# be, not about load.
INTERVAL="${COMPLIANCE_INTERVAL:-3600}"
while true; do
  echo "=== starting compliance worker at $(date -Is) ==="
  python compliance_worker.py --interval "$INTERVAL"
  echo "=== compliance worker exited (rc=$?) at $(date -Is), restarting in 10s ==="
  sleep 10
done
