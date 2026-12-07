# Alembic environment (Phase 5).
#
# The URL comes from the app's own config (app/config.py:
# DATABASE_URL), not from alembic.ini — one source of truth, so
# `alembic upgrade head` migrates exactly the database the app
# would use. SQLite is the local default; point DATABASE_URL at
# Postgres and the same migration runs there.
#
# target_metadata is the app's Base.metadata, so `alembic
# revision --autogenerate` diffs the models against the live DB.
# render_as_batch=True makes SQLite ALTERs work (SQLite cannot
# ADD a non-nullable column without a batch rebuild; the
# Phase 5 migration adds columns with server defaults, but
# batch mode keeps future migrations safe too).
import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import DATABASE_URL  # noqa: E402
from app.database import Base  # noqa: E402
from app import models  # noqa: E402,F401  (import registers all tables)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

config.set_main_option("sqlalchemy.url", DATABASE_URL)
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
