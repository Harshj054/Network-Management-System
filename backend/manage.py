#!/usr/bin/env python
"""Local user administration.

This application has no user-management API -- the only account is the one
app.main seeds -- so these are the operations that previously required a SQL
prompt. Routed through the ORM on purpose: User is an audited model, so every
change made here lands in the trail with the local operator named, which a
hand-written UPDATE would not.

    ./venv/bin/python manage.py list-users
    ./venv/bin/python manage.py set-password admin
    ./venv/bin/python manage.py create-user jane --role auditor
    ./venv/bin/python manage.py set-role jane --role operator
    ./venv/bin/python manage.py deactivate jane

Passwords are always prompted, never taken as an argument: an argument is
visible in `ps` to every user on the box and is kept in shell history.
"""
import argparse
import asyncio
import getpass
import os
import sys

from sqlalchemy import select

from app import audit
from app.core.database import AsyncSessionLocal, engine
from app.core.security import hash_password
from app.models.user import User

ROLES = ("admin", "operator", "auditor")

ROLE_HELP = """\
admin      full access, including credentials and the audit section
operator   may change devices and acknowledge alerts, may open SSH sessions
auditor    read-only everywhere, plus full audit and compliance access
"""


def _local_actor() -> audit.AuditActor:
    """Attributed to the host, not to an application identity.

    Nobody authenticated to the application to run this, so claiming a user
    actor would be a false entry. The OS account is recorded because that is
    the real accountability for a local command.
    """
    try:
        who = os.getlogin()
    except OSError:
        who = os.environ.get("SUDO_USER") or os.environ.get("USER") or "unknown"
    return audit.AuditActor(
        type=audit.ACTOR_SYSTEM, id=None, name=f"system:manage[{who}]"[:100],
    )


def _prompt_password(username: str) -> str:
    first = getpass.getpass(f"New password for {username}: ")
    if len(first) < 8:
        sys.exit("Refusing: password must be at least 8 characters.")
    if first != getpass.getpass("Repeat: "):
        sys.exit("Passwords did not match.")
    return first


async def _get(db, username: str) -> User:
    user = (
        await db.execute(select(User).where(User.username == username))
    ).scalar_one_or_none()
    if user is None:
        sys.exit(f"No such user: {username}")
    return user


async def cmd_list(args, db):
    rows = (await db.execute(select(User).order_by(User.username))).scalars().all()
    if not rows:
        print("no users")
        return
    width = max(len(u.username) for u in rows)
    for u in rows:
        state = "active" if u.is_active else "disabled"
        print(f"{u.username:<{width}}  {u.role:<10}  {state}")


async def cmd_set_password(args, db):
    user = await _get(db, args.username)
    user.hashed_password = hash_password(_prompt_password(user.username))
    await db.commit()
    print(f"Password updated for {user.username}.")


async def cmd_create_user(args, db):
    existing = (
        await db.execute(select(User).where(User.username == args.username))
    ).scalar_one_or_none()
    if existing is not None:
        sys.exit(f"User already exists: {args.username}")
    db.add(User(
        username=args.username,
        hashed_password=hash_password(_prompt_password(args.username)),
        role=args.role,
        is_active=True,
    ))
    await db.commit()
    print(f"Created {args.username} with role {args.role}.")


async def cmd_set_role(args, db):
    user = await _get(db, args.username)
    before = user.role
    user.role = args.role
    await db.commit()
    print(f"{user.username}: {before} -> {args.role}")


async def cmd_activate(args, db):
    user = await _get(db, args.username)
    user.is_active = args.active
    await db.commit()
    print(f"{user.username} is now {'active' if args.active else 'disabled'}.")


def _target() -> str:
    """Host and database, with any password stripped.

    Printed on every run because these commands change credentials, and this
    server hosts more than one application's database.
    """
    from app.core.config import settings

    url = settings.DATABASE_URL
    tail = url.rsplit("@", 1)[-1]
    return tail


async def main(args) -> None:
    print(f"database: {_target()}\n", file=sys.stderr)
    try:
        with audit.use_actor(_local_actor()):
            async with AsyncSessionLocal() as db:
                await args.func(args, db)
    finally:
        # Same loop as the work, so asyncpg is not torn down from a dead one.
        await engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=ROLE_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-users").set_defaults(func=cmd_list)

    p = sub.add_parser("set-password")
    p.add_argument("username")
    p.set_defaults(func=cmd_set_password)

    p = sub.add_parser("create-user")
    p.add_argument("username")
    p.add_argument("--role", choices=ROLES, default="auditor")
    p.set_defaults(func=cmd_create_user)

    p = sub.add_parser("set-role")
    p.add_argument("username")
    p.add_argument("--role", choices=ROLES, required=True)
    p.set_defaults(func=cmd_set_role)

    p = sub.add_parser("deactivate")
    p.add_argument("username")
    p.set_defaults(func=cmd_activate, active=False)

    p = sub.add_parser("activate")
    p.add_argument("username")
    p.set_defaults(func=cmd_activate, active=True)

    return parser


if __name__ == "__main__":
    opts = build_parser().parse_args()
    asyncio.run(main(opts))
