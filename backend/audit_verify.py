#!/usr/bin/env python
"""Verify the audit chain from the command line.

Deliberately runnable without the API: if the question is whether the trail
has been tampered with, the application that writes it is not the thing you
want to ask. This talks to PostgreSQL directly and recomputes every hash.

    ./venv/bin/python audit_verify.py
    ./venv/bin/python audit_verify.py --anchor      # also publish the head
    ./venv/bin/python audit_verify.py --quiet       # exit code only

Exit codes: 0 verified, 1 chain broken, 2 anchors do not match, 3 error.
Suitable for cron or a monitoring check.
"""
import argparse
import asyncio
import sys

from app import audit
from app.core.database import AsyncSessionLocal, engine


async def main(args) -> int:
    try:
        return await _run(args)
    finally:
        # Disposed inside this loop. Doing it in a second asyncio.run() after
        # this one has closed leaves asyncpg's connections bound to a dead
        # loop and prints a page of tracebacks over a correct result.
        await engine.dispose()


async def _run(args) -> int:
    async with AsyncSessionLocal() as db:
        head = await audit.verify.chain_head(db)
        result = await audit.verify.verify_chain(db)
        anchors = await audit.anchor.check_anchors(db)

        if args.anchor:
            record = await audit.anchor.write_anchor(db, verify=False)
            await audit.record(
                db, "audit.chain.anchored",
                actor=audit.system_actor("audit_verify"),
                detail={k: v for k, v in record.items() if k != "head_hash"},
            )
            await db.commit()

    if not args.quiet:
        from app.core.config import settings
        print(f"database      : {settings.DATABASE_URL.rsplit('@', 1)[-1]}")
        print(f"events        : {head['event_count']}")
        print(f"head          : seq {head['head_seq']}  {head['head_hash']}")
        print(f"chain         : {'VERIFIED' if result.ok else 'BROKEN'} "
              f"({result.events_checked} rehashed)")
        if not result.ok:
            print(f"first break   : seq {result.first_break_seq}")
            print(f"reason        : {result.first_break_reason}")
        state = {True: "match", False: "MISMATCH", None: "none recorded"}[anchors["ok"]]
        print(f"anchors       : {anchors['anchors']} ({state})")
        protection = anchors.get("protection") or {}
        print(f"anchor signing: {'on' if protection.get('signing') else 'off'}")
        print(f"off-host copy : "
              f"{', '.join(protection.get('sinks') or []) or 'none configured'}")
        for f in anchors["failures"]:
            print(f"  ! seq {f['head_seq']}: {f['reason']}")
        if args.anchor:
            print(f"anchor written: {record['file']}")
        print()
        # Printed every time, because a bare "VERIFIED" invites exactly the
        # overclaim this check cannot support.
        print("Verified means: every row present is unmodified and in its")
        print("original order, with nothing removed from the middle.")
        print("It does not mean no rows are missing from the end -- that is")
        print("what the anchors above are for.")
        if anchors.get("protection", {}).get("summary"):
            print()
            print(anchors["protection"]["summary"])

    if not result.ok:
        return 1
    if anchors["ok"] is False:
        return 2
    return 0


def _init_key() -> int:
    from app.audit import anchor_sinks

    try:
        out = anchor_sinks.generate_key()
    except FileExistsError as exc:
        print(exc, file=sys.stderr)
        return 3
    print(f"private key : {out['key']}  (mode 0600 — back this up somewhere "
          f"this host cannot reach)")
    print(f"public key  : {out['public_key_file']}")
    print(f"              {out['public_key']}")
    print()
    print("Anchors written from now on are signed. Someone who can write the")
    print("anchor file but cannot read this key can no longer forge an entry.")
    print("If the key stays on this host, root here still can — move it to a")
    print("token or an external path, and set AUDIT_ANCHOR_KEY to point at it.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anchor", action="store_true",
                        help="publish the current head to the anchor log")
    parser.add_argument("--init-key", action="store_true",
                        help="generate an Ed25519 key for signing anchors, then exit")
    parser.add_argument("--quiet", action="store_true", help="exit code only")
    opts = parser.parse_args()
    if opts.init_key:
        sys.exit(_init_key())
    try:
        code = asyncio.run(main(opts))
    except Exception as exc:
        print(f"audit_verify: {exc}", file=sys.stderr)
        code = 3
    sys.exit(code)
