#!/bin/bash
# Bring up the three V2 screen sessions, idempotently.
#
# Why this exists: nothing started them at boot. The host reboots for kernel
# updates (four times in the recorded history, most recently 2026-10-09 07:01
# for 7.0.0-34 -> 7.0.0-38), screen sessions do not survive a reboot, and
# there was no unit, cron entry or rc.local bringing them back. The NMS was
# simply down from the reboot until someone noticed -- which for a monitoring
# system means a silent hole in every metric series, no alerting, and a gap
# in the audit trail that the trail itself cannot explain.
#
# Deliberately screen-based rather than systemd units: this is how the
# deployment already works, `screen -r nms_v2_backend` is how its logs are
# read, and swapping that for journalctl would be a workflow change nobody
# asked for. Each session runs the existing run-*.sh supervisor, so the
# environment stays defined in exactly one place.
#
# Safe to run repeatedly: an existing session is left alone. Invoked from
# root's crontab via @reboot, and fine to run by hand.
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
LOG="${ROOT}/backend/storage/boot-start.log"
mkdir -p "$(dirname "$LOG")"

log() { echo "$(date -Is) $*" >> "$LOG"; }

running() { screen -ls 2>/dev/null | grep -q "[0-9]\+\.$1[[:space:]]"; }

start() {
    local name="$1"; shift
    if running "$name"; then
        log "$name already running, left alone"
        return
    fi
    screen -dmS "$name" bash -c "$*"
    log "$name started"
}

# @reboot fires before PostgreSQL is necessarily accepting connections. The
# backend would exit on its first query and the supervisor would respin it in
# a tight loop writing errors; waiting here keeps the first start clean.
for _ in $(seq 1 60); do
    pg_isready -h localhost -q 2>/dev/null && break
    sleep 2
done
pg_isready -h localhost -q 2>/dev/null || log "WARNING: postgres not ready after 120s, starting anyway"

start nms_v2_backend  "cd '${ROOT}' && bash run-backend-v2.sh"
start nms_v2_poller   "cd '${ROOT}' && bash run-poller-v2.sh"
# `npm exec -- vite`, not `npm exec vite`: without the separator npm swallows
# --config for itself and vite starts on its own defaults (localhost:5173),
# so the UI silently is not where anyone expects it.
start nms_v2_frontend "cd '${ROOT}/frontend' && npm exec -- vite --config vite.config.v2.js"
start nms_v2_compliance "cd '${ROOT}' && bash run-compliance-v2.sh"

log "start-screens-v2.sh finished"
