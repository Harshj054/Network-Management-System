import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

from app.core.config import settings
from app.core.database import Base
import app.models  # noqa: F401 — registers all models with Base.metadata

target_metadata = Base.metadata

# The application's own configuration wins over alembic.ini.
#
# Load-bearing: alembic.ini ships `sqlalchemy.url = .../nms_db`, but this
# application runs against nms_db_v2 (run-backend-v2.sh, start-v2.sh and
# run-poller-v2.sh all export DATABASE_URL), and nms_db belongs to a
# different product whose alembic_version is a revision that exists in no
# tree here. `alembic upgrade head` with the file's own URL therefore either
# fails on an unknown revision or, worse, migrates a database this
# application does not own. Reading settings.DATABASE_URL makes alembic and
# the app agree by construction, and makes DATABASE_URL the one way to point
# a migration at a database.
config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
    )

    with context.begin_transaction():
        context.run_migrations()


def include_object(object_, name, type_, reflected, compare_to):
    """Keep autogenerate inside this application's own schema.

    nms_db_v2 is shared with another product, which owns ~15 populated tables
    (audit_sessions, login_logs, operation_logs, access_groups, ad_*, web_*
    and more) that are absent from Base.metadata. Without this filter
    `alembic revision --autogenerate` proposes dropping every one of them,
    and the drop looks entirely routine in the generated script. That is why
    the recent migrations in this tree are hand-written.

    Reflected objects that this application does not declare are ignored.
    Anything declared in Base.metadata is still compared normally, so
    autogenerate keeps working for our own tables.
    """
    if type_ == "table" and reflected and name not in target_metadata.tables:
        return False
    return True


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=include_object,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """In this scenario we need to create an Engine
    and associate a connection with the context.

    """

    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""

    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
