#!/usr/bin/env python
"""Move every account with the retired read-only role to auditor.

    ./venv/bin/python scripts/move_read_only_to_auditor.py --dry-run
    ./venv/bin/python scripts/move_read_only_to_auditor.py

Only the role changes. Passwords, group grants and `device_scope` stay as they
are, so an account limited to its groups remains limited to them. Through the ORM
rather than a migration's UPDATE so each change lands in the audit trail, attributed
to this script. Safe to run again: it finds nothing the second time.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app import audit  # noqa: E402
from app.core.database import AsyncSessionLocal, engine  # noqa: E402
from app.models.user import User  # noqa: E402


async def main(dry_run: bool) -> None:
    print(f"Database: {engine.url.database}")
    actor = audit.AuditActor(type=audit.ACTOR_SYSTEM, id=None, name="system:move_read_only_to_auditor")
    with audit.use_actor(actor):
        async with AsyncSessionLocal() as db:
            users = (await db.execute(
                select(User).where(User.role == "read-only").order_by(User.username)
            )).scalars().all()
            for user in users:
                print(f"  {user.username}: read-only -> auditor (sees: {user.device_scope})")
                if not dry_run:
                    user.role = "auditor"
            if not dry_run:
                await db.commit()
    print(f"{'Would move' if dry_run else 'Moved'} {len(users)} account(s).")
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    asyncio.run(main(parser.parse_args().dry_run))
