import os

import pytest

from doc_reconcile.core.config import settings
from doc_reconcile.core.db import run_migrations

_base_url = settings.database_url.rsplit("/", 1)[0]
TEST_DATABASE_URL = f"{_base_url}/doc_reconcile_test"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL


@pytest.fixture(scope="session", autouse=True)
def _init_test_db() -> None:
    run_migrations()
