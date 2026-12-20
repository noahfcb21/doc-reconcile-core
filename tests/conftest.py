import os
from collections.abc import Iterator

import pytest

from doc_reconcile.core.config import settings
from doc_reconcile.core.db import close_pools, get_connection, run_migrations

_base_url = settings.database_url.rsplit("/", 1)[0]
TEST_DATABASE_URL = f"{_base_url}/doc_reconcile_test"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL


@pytest.fixture(scope="session", autouse=True)
def _init_test_db() -> Iterator[None]:
    run_migrations()
    yield
    close_pools()


@pytest.fixture(autouse=True)
def _clean_test_db() -> None:
    db_url = os.environ.get("DATABASE_URL", "")
    if not db_url.endswith("/doc_reconcile_test"):
        raise RuntimeError(f"Refusing to truncate non-test database: {db_url}")
    with get_connection() as conn, conn.transaction():
        conn.execute(
            """
            TRUNCATE TABLE verifications, audit_events, extractions, jobs,
                document_segments, documents
            RESTART IDENTITY CASCADE;
            """
        )
