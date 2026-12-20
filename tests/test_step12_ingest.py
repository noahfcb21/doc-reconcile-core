import os
from pathlib import Path

import psycopg
import pytest

from doc_reconcile.core.db import get_connection, run_migrations
from doc_reconcile.core.ingest import ingest_document


def test_migrations_are_idempotent() -> None:
    run_migrations()
    assert run_migrations() == []


def test_ingest_deduplication_and_immutable_audit(tmp_path: Path) -> None:
    run_migrations()

    payload = b"%PDF-1.4\n" + os.urandom(64)
    first_file = tmp_path / "quote_original.pdf"
    renamed_copy = tmp_path / "quote_resent_copy.pdf"
    first_file.write_bytes(payload)
    renamed_copy.write_bytes(payload)

    res1 = ingest_document(first_file, actor="pytest")
    assert res1.is_duplicate is False
    assert res1.status == "INGESTED"

    res2 = ingest_document(renamed_copy, actor="pytest")
    assert res2.is_duplicate is True
    assert res2.document_id == res1.document_id

    with get_connection() as conn:
        events = conn.execute(
            """
            SELECT event_type FROM audit_events
            WHERE document_id = %s
            ORDER BY id ASC;
            """,
            (res1.document_id,),
        ).fetchall()
        assert [e[0] for e in events] == ["DOCUMENT_INGESTED", "DUPLICATE_REJECTED"]

        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute(
                "UPDATE audit_events SET event_type = 'TAMPERED' WHERE document_id = %s;",
                (res1.document_id,),
            )
        conn.rollback()

        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute(
                "DELETE FROM audit_events WHERE document_id = %s;",
                (res1.document_id,),
            )
        conn.rollback()
