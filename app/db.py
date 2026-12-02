import time
from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import DB_DSN

pool = ConnectionPool(
    DB_DSN,
    min_size=1,
    max_size=10,
    kwargs={"row_factory": dict_row},
    open=False,
)

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def init_db(retries: int = 30, delay: float = 2.0) -> None:
    for attempt in range(1, retries + 1):
        try:
            pool.open(wait=True, timeout=10)
            break
        except Exception as exc:
            pool.close()
            if attempt == retries:
                raise
            print(f"Esperando a PostgreSQL ({attempt}/{retries}): {exc}")
            time.sleep(delay)
    with pool.connection() as conn:
        conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))


@contextmanager
def transaction():
    with pool.connection() as conn:
        with conn.cursor() as cur:
            yield cur
