from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import settings

SCHEMA = Path(__file__).with_name("schema.sql")
_SCHEMA_LOCK = 7_201_501  # arbitrary; stops the API and worker migrating at the same time

pool = ConnectionPool(
    settings.database_url,
    min_size=1,
    max_size=10,
    open=False,
    check=ConnectionPool.check_connection,  # survive a database restart
    kwargs={"row_factory": dict_row},
)


def init_schema() -> None:
    # ponytail: CREATE IF NOT EXISTS cannot alter tables; use Alembic once real data must survive changes
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK,))
        conn.execute(SCHEMA.read_text())
