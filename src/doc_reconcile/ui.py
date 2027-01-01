"""Local-first, zero-build verification review UI asset loader.

All untrusted document content (vendor names, descriptions, check reasons,
citation snippets, extracted JSON) is rendered strictly via DOM textContent
and protected by a script-src 'self' Content-Security-Policy.
"""

from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent / "static"

UI_CSP_HEADER = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; "
    "img-src 'self' data:; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


def _read_static(filename: str) -> str:
    return (STATIC_DIR / filename).read_text(encoding="utf-8")


REVIEW_UI_HTML = _read_static("index.html")
REVIEW_UI_CSS = _read_static("styles.css")
REVIEW_UI_JS = _read_static("app.js")
