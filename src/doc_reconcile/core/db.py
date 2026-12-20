import hashlib
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg_pool import ConnectionPool

from doc_reconcile.core.config import PROJECT_ROOT, settings

_MIGRATION_LOCK_ID = 78_421_901
_POOLS: dict[str, ConnectionPool] = {}
_POOL_LOCK = threading.Lock()


def _resolve_url(database_url: str | None = None) -> str:
    return database_url or os.environ.get("DATABASE_URL") or settings.database_url


def get_pool(database_url: str | None = None) -> ConnectionPool:
    url = _resolve_url(database_url)
    with _POOL_LOCK:
        pool = _POOLS.get(url)
        if pool is None:
            pool = ConnectionPool(conninfo=url, min_size=1, max_size=8, open=True)
            _POOLS[url] = pool
        return pool


def close_pools() -> None:
    with _POOL_LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for pool in pools:
        pool.close()


@contextmanager
def get_connection(database_url: str | None = None) -> Iterator[psycopg.Connection]:
    pool = get_pool(database_url)
    with pool.connection() as conn:
        yield conn


def run_migrations(migrations_dir: Path | None = None) -> list[str]:
    mig_dir = migrations_dir or (PROJECT_ROOT / "migrations")
    applied_now: list[str] = []

    with get_connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s);", (_MIGRATION_LOCK_ID,))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                filename TEXT PRIMARY KEY,
                checksum_sha256 TEXT,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )
        conn.execute(
            """
            ALTER TABLE schema_migrations
            ADD COLUMN IF NOT EXISTS checksum_sha256 TEXT;
            """
        )

        rows = conn.execute(
            "SELECT filename, checksum_sha256 FROM schema_migrations;"
        ).fetchall()
        already_applied = {row[0]: row[1] for row in rows}

        for sql_file in sorted(mig_dir.glob("*.sql")):
            sql = sql_file.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()

            if sql_file.name in already_applied:
                stored = already_applied[sql_file.name]
                if stored is None:
                    conn.execute(
                        """
                        UPDATE schema_migrations
                        SET checksum_sha256 = %s
                        WHERE filename = %s;
                        """,
                        (checksum, sql_file.name),
                    )
                elif stored != checksum:
                    raise RuntimeError(
                        f"Migration checksum mismatch for {sql_file.name}: "
                        "already-applied SQL file was modified."
                    )
                continue

            conn.execute(sql)
            conn.execute(
                """
                INSERT INTO schema_migrations (filename, checksum_sha256)
                VALUES (%s, %s);
                """,
                (sql_file.name, checksum),
            )
            applied_now.append(sql_file.name)

    return applied_now


if __name__ == "__main__":
    try:
        applied = run_migrations()
        print("Applied migrations:" if applied else "Schema already up to date.", applied or "")
    finally:
        close_pools()
