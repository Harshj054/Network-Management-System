#!/bin/bash
# Supervisor for the V2 SNMP poller, mirroring run-backend-v2.sh.
# The lockfile lives under this tree, so V1's poller is never affected.
cd /root/Network-Management-System/V2/backend
source venv/bin/activate
export DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/nms_db_v2"
export REDIS_URL="redis://localhost:6379/1"
# Raw metric samples are kept this many days; the poller prunes older rows
# every 20 cycles. ~400 rows per poll per busy host, so this is the main
# lever on database size.
export METRICS_RETENTION_DAYS=30
export POLLER_SNMP_CONCURRENCY=512
export POLLER_PING_CONCURRENCY=128
# Names this process in the audit trail. Changes made by a worker are
# attributed to "system:<this value>", so an unset component would record
# every poller-driven inventory change as "system:api" and make the trail
# lie about where it came from.
export NMS_COMPONENT="poller"
while true; do
  echo "=== starting poller at $(date -Is) ==="
  python poller_worker.py --interval 30
  echo "=== poller exited (rc=$?) at $(date -Is), restarting in 5s ==="
  sleep 5
done
