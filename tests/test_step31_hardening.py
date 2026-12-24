import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest

from doc_reconcile.core.config import PROJECT_ROOT, resolve_project_root
from doc_reconcile.core.db import get_connection, run_migrations


def _build_app_role_url(owner_url: str) -> str:
    parts = urlsplit(owner_url)
    host = parts.hostname or "127.0.0.1"
    port = f":{parts.port}" if parts.port else ""
    netloc = f"reconcile_app:reconcile_app_local_dev@{host}{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def test_least_privilege_app_role_cannot_mutate_or_bypass_audit_trigger() -> None:
    sql = (PROJECT_ROOT / "scripts" / "harden_app_role.sql").read_text(encoding="utf-8")
    with get_connection() as owner_conn, owner_conn.transaction():
        owner_conn.execute(sql)

    app_url = _build_app_role_url(os.environ["DATABASE_URL"])
    # Least-privilege runtime role must pass startup migration check without DDL
    assert run_migrations(database_url=app_url) == []

    with psycopg.connect(app_url) as app_conn:
        with app_conn.transaction():
            doc_row = app_conn.execute(
                """
                INSERT INTO documents (file_sha256, original_filename, byte_size, status)
                VALUES ('abc123rolecheck', 'role_test.pdf', 128, 'INGESTED')
                RETURNING id;
                """
            ).fetchone()
            assert doc_row is not None
            doc_id = doc_row[0]

            app_conn.execute(
                """
                INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
                VALUES (%s, 'ROLE_CHECK_INSERT', 'ingest', 'reconcile_app', '{}'::jsonb);
                """,
                (doc_id,),
            )

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_conn.execute(
                "UPDATE audit_events SET event_type = 'TAMPERED' WHERE document_id = %s;",
                (doc_id,),
            )
        app_conn.rollback()

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_conn.execute(
                "DELETE FROM audit_events WHERE document_id = %s;",
                (doc_id,),
            )
        app_conn.rollback()

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_conn.execute("ALTER TABLE audit_events DISABLE TRIGGER ALL;")
        app_conn.rollback()


def test_ci_workflow_containerfile_and_readme_guardrails() -> None:
    ci_text = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "postgres:18" in ci_text
    assert "tesseract-ocr" in ci_text
    assert "ruff check ." in ci_text
    assert "pytest -v" in ci_text
    assert "doc-reconcile eval --mode offline" in ci_text

    container_text = (PROJECT_ROOT / "Containerfile").read_text(encoding="utf-8")
    assert "USER appuser" in container_text
    assert "tesseract-ocr" in container_text
    assert "DOC_RECONCILE_ROOT=/app" in container_text

    compose_text = (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "127.0.0.1:8000:8000" in compose_text

    readme_text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert "NOT FDA 21 CFR Part 11" in readme_text


def test_resolve_project_root_respects_env_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_root = tmp_path / "app_root"
    custom_root.mkdir()
    monkeypatch.setenv("DOC_RECONCILE_ROOT", str(custom_root))
    assert resolve_project_root() == custom_root.resolve()
