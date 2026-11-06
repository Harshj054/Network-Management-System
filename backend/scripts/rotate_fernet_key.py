"""
One-off maintenance script: re-encrypt all credential secrets under a new
FERNET_KEY.

Usage:
    cd backend && source venv/bin/activate
    python scripts/rotate_fernet_key.py --old-key <old_fernet_key> --new-key <new_fernet_key>

Decrypts credentials.password / credentials.community_string with the old
key and re-encrypts with the new key, one row per transaction. Run this
BEFORE updating FERNET_KEY in .env, then update .env, then restart the
backend/poller so they pick up the new key.
"""

import argparse
import asyncio
import sys

from cryptography.fernet import Fernet
from sqlalchemy import select

sys.path.insert(0, ".")

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models.credential import Credential  # noqa: E402


async def rotate(old_key: str, new_key: str, dry_run: bool):
    old_fernet = Fernet(old_key.encode())
    new_fernet = Fernet(new_key.encode())

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Credential))
        creds = result.scalars().all()

        print(f"Found {len(creds)} credential row(s).")
        for cred in creds:
            changed = False
            for field in ("password", "community_string"):
                val = getattr(cred, field)
                if not val:
                    continue
                try:
                    plain = old_fernet.decrypt(val.encode()).decode()
                except Exception as e:
                    print(f"  [{cred.id}:{cred.name}] {field}: FAILED to decrypt with old key ({e}) — skipping")
                    continue
                new_val = new_fernet.encrypt(plain.encode()).decode()
                if not dry_run:
                    setattr(cred, field, new_val)
                changed = True
                print(f"  [{cred.id}:{cred.name}] {field}: re-encrypted ({'dry-run' if dry_run else 'applied'})")
            if not changed:
                print(f"  [{cred.id}:{cred.name}] no encrypted fields set — skipped")

        if dry_run:
            print("\nDry run — no changes written. Re-run without --dry-run to apply.")
            await session.rollback()
        else:
            await session.commit()
            print("\nDone. All rows committed with the new key.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--old-key", required=True)
    parser.add_argument("--new-key", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    asyncio.run(rotate(args.old_key, args.new_key, args.dry_run))
