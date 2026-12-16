"""Remote / regional poller (Task 10.1).

    POLLER_UPSTREAM_URL=https://nms.example:5010  POLLER_NODE=site-a \\
    POLLER_TOKEN_FILE=/run/secrets/poller_token  python remote_poller.py

Needs no database and none of the central secrets: it polls the devices the
central server assigns it and sends the results upstream (see
app/remote/node.py). One instance per node per host is enforced with a
lockfile; across hosts the central lease refuses a second instance.
"""
import asyncio
import fcntl
import logging
import os
import secrets
import sys

# The app package's settings module insists on these; a remote poller never
# signs a login or decrypts a stored credential, so throwaway values do.
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(32))
if not os.environ.get("FERNET_KEY"):
    from cryptography.fernet import Fernet
    os.environ["FERNET_KEY"] = Fernet.generate_key().decode()
os.environ.setdefault("NMS_COMPONENT", "remote_poller")

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                    format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("remote_poller")


def lock(storage: str, node: str):
    os.makedirs(storage, exist_ok=True)
    f = open(os.path.join(storage, f"poller-{node}.lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.error(f"Another poller for node {node} is already running on this host -- exiting")
        sys.exit(1)
    return f


def main() -> None:
    from app.remote.node import RemoteNode, Settings
    import app.collection.core  # noqa: F401  registers the K2 collectors

    s = Settings.from_env()
    if not s.token and not s.client_cert:
        log.error("Set POLLER_TOKEN / POLLER_TOKEN_FILE, or a client certificate for mTLS")
        sys.exit(2)
    _lock = lock(s.storage, s.node)  # noqa: F841  held for the process lifetime
    asyncio.run(RemoteNode(s).run())


if __name__ == "__main__":
    main()
