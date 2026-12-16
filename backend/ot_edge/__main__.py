"""python -m ot_edge --bundle edge.bundle.json --trust central.pub --state /data/state"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="NMS OT edge collector (one-way, through a data diode)")
    p.add_argument("--bundle", default=os.environ.get("OT_EDGE_BUNDLE", "/ot/bundle.json"))
    p.add_argument("--trust", default=os.environ.get("OT_EDGE_TRUST", "/ot/central.pub"))
    p.add_argument("--state", default=os.environ.get("OT_EDGE_STATE", "/ot/state"))
    p.add_argument("--check", action="store_true", help="verify the bundle and exit")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    log = logging.getLogger("ot_edge")

    from ot_edge import bundle
    try:
        with open(args.trust, "rb") as fh:
            trusted = bundle.load_public_key(fh.read())
        with open(args.bundle) as fh:
            doc = json.load(fh)
        payload = bundle.accept(doc, trusted, args.state)
    except (OSError, ValueError) as e:
        log.error(f"Refusing to start: {e}")
        return 2
    log.info(f"Bundle serial {payload['serial']} for node {payload['node']} verified")
    if args.check:
        return 0

    from ot_edge.collector import OtEdge, env_defaults
    env_defaults(payload)
    edge = OtEdge(payload)
    try:
        asyncio.run(edge.run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
