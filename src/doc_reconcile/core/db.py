import os
from pathlib import Path

import psycopg

from doc_reconcile.core.config import PROJECT_ROOT, settings


def get_connection(database_url: str | None = None) -> psycopg.Connection:
    url = database_url or os.environ.get("DATABASE_URL") or settings.database_url
    return psycopg.connect(url)


def run_migrations(migrations_dir: Path | None = None) -> list[str]:
    mig_dir = migrations_dir or (PROJECT_ROOT / "migrations")
    applied_now: list[str] = []

    with get_connection() as conn:
        with conn.transaction():
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    filename TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )

        rows = conn.execute("SELECT filename FROM schema_migrations;").fetchall()
        already_applied = {row[0] for row in rows}

        for sql_file in sorted(mig_dir.glob("*.sql")):
            if sql_file.name in already_applied:
                continue
            sql = sql_file.read_text(encoding="utf-8")
            with conn.transaction():
                conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_migrations (filename) VALUES (%s);",
                    (sql_file.name,),
                )
            applied_now.append(sql_file.name)

    return applied_now


if __name__ == "__main__":
    applied = run_migrations()
    print("Applied migrations:" if applied else "Schema already up to date.", applied or "")
