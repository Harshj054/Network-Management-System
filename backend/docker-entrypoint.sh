#!/bin/sh
# Entry point for every backend container.
#   api         migrate the database, seed it on first boot, serve on :3010
#   poller      SNMP and ping collection
#   compliance  scheduled compliance evaluation
#   syslog      syslog receiver on UDP :514
# Anything else is executed as given, e.g. `python manage.py list-users`.
set -eu

cd /app
mkdir -p storage audit_reports audit_anchors

# SECRET_KEY signs logins and FERNET_KEY encrypts stored device credentials.
# Values from the environment win. Otherwise they are generated once, on first
# boot, and kept on the storage volume so they survive rebuilds. Losing
# FERNET_KEY makes every saved credential unreadable, so back that file up.
SECRETS_FILE=storage/secrets.env
if [ -z "${SECRET_KEY:-}" ] || [ -z "${FERNET_KEY:-}" ]; then
    if [ ! -s "$SECRETS_FILE" ]; then
        if [ "${1:-api}" != "api" ]; then
            echo "Waiting for the api container to create $SECRETS_FILE" >&2
            i=0
            while [ ! -s "$SECRETS_FILE" ] && [ $i -lt 60 ]; do sleep 2; i=$((i + 1)); done
        else
            umask 077
            python - > "$SECRETS_FILE.tmp" <<'PY'
import secrets
from cryptography.fernet import Fernet
print(f"SECRET_KEY={secrets.token_urlsafe(48)}")
print(f"FERNET_KEY={Fernet.generate_key().decode()}")
PY
            mv "$SECRETS_FILE.tmp" "$SECRETS_FILE"
            echo "First boot: generated SECRET_KEY and FERNET_KEY in $SECRETS_FILE" >&2
        fi
    fi
    [ -s "$SECRETS_FILE" ] || { echo "No secrets available in $SECRETS_FILE" >&2; exit 1; }
    stored_secret=$(sed -n 's/^SECRET_KEY=//p' "$SECRETS_FILE")
    stored_fernet=$(sed -n 's/^FERNET_KEY=//p' "$SECRETS_FILE")
    export SECRET_KEY="${SECRET_KEY:-$stored_secret}"
    export FERNET_KEY="${FERNET_KEY:-$stored_fernet}"
fi

role="${1:-api}"
case "$role" in
    api)
        shift || true
        echo "Applying database migrations" >&2
        alembic upgrade head
        export NMS_COMPONENT=api
        exec uvicorn app.main:app --host 0.0.0.0 --port 3010 \
            --workers 1 --log-level "${LOG_LEVEL:-info}" "$@"
        ;;
    poller)
        shift
        export NMS_COMPONENT=poller
        exec python poller_worker.py --interval "${POLL_INTERVAL_SECONDS:-30}" "$@"
        ;;
    compliance)
        shift
        export NMS_COMPONENT=compliance
        exec python compliance_worker.py --interval "${COMPLIANCE_INTERVAL_SECONDS:-3600}" "$@"
        ;;
    syslog)
        shift
        export NMS_COMPONENT=syslog
        exec python syslog_receiver.py --port 514 "$@"
        ;;
    *)
        exec "$@"
        ;;
esac
