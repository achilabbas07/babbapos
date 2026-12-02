from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

import os  # noqa: E402
from pathlib import Path  # noqa: E402
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

backend_dir = Path(__file__).resolve().parent.parent
load_dotenv(backend_dir / ".env")
load_dotenv(backend_dir.parent / ".env")

database_url = (
    os.getenv("ALEMBIC_DATABASE_URL")
    or os.getenv("SUPABASE_POOLER_URL")
    or os.getenv("SUPABASE_DB_URL")
    or os.getenv("DATABASE_URL")
)
if not database_url:
    raise RuntimeError(
        "URL database belum disetel. Tambahkan ALEMBIC_DATABASE_URL atau "
        "SUPABASE_POOLER_URL ke backend/.env; DATABASE_URL tetap didukung "
        "sebagai fallback. SUPABASE_URL adalah URL API, bukan URL PostgreSQL."
    )

database_url = database_url.strip()
if database_url.startswith("postgres://"):
    database_url = "postgresql://" + database_url[len("postgres://"):]

parsed = urlsplit(database_url)
if parsed.scheme not in ("postgresql", "postgres"):
    raise RuntimeError(
        "URL database harus dimulai dengan postgresql:// atau postgres://."
    )
if parsed.hostname and "pooler.supabase.com" in parsed.hostname and parsed.port == 6543:
    raise RuntimeError(
        "Port 6543 adalah Supabase Transaction Pooler dan tidak direkomendasikan "
        "untuk Alembic. Gunakan Session Pooler pada port 5432."
    )

query = dict(parse_qsl(parsed.query, keep_blank_values=True))
query.setdefault("sslmode", "require")
database_url = urlunsplit((
    parsed.scheme,
    parsed.netloc,
    parsed.path,
    urlencode(query),
    parsed.fragment,
))

config.set_main_option(
    "sqlalchemy.url",
    database_url.replace("postgresql://", "postgresql+psycopg2://").replace("%", "%%"),
)

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
target_metadata = None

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
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        connection.exec_driver_sql(
            """
            do $alembic$
            begin
                if to_regclass('public.alembic_version') is not null then
                    alter table public.alembic_version
                      alter column version_num type varchar(255);
                end if;
            end
            $alembic$;
            """
        )
        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
