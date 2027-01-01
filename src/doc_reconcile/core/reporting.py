import os
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")
_FORMULA_LEADING_TRIGGERS = ("=", "+", "-", "@")
_INVALID_SHEET_CHARS_RE = re.compile(r"[\\/*?:\[\]]")

_HEADER_FILL = PatternFill(fill_type="solid", start_color="1F4E78", end_color="1F4E78")
_HEADER_FONT = Font(bold=True, color="FFFFFF")

_STATUS_STYLES: dict[str, tuple[PatternFill, Font]] = {
    "PASS": (
        PatternFill(fill_type="solid", start_color="E2EFDA", end_color="E2EFDA"),
        Font(bold=True, color="274E13"),
    ),
    "NEEDS_REVIEW": (
        PatternFill(fill_type="solid", start_color="FFF2CC", end_color="FFF2CC"),
        Font(bold=True, color="7F6000"),
    ),
    "FAIL": (
        PatternFill(fill_type="solid", start_color="FCE4D6", end_color="FCE4D6"),
        Font(bold=True, color="9C0006"),
    ),
    "APPROVED": (
        PatternFill(fill_type="solid", start_color="E2EFDA", end_color="E2EFDA"),
        Font(bold=True, color="274E13"),
    ),
    "OVERRIDDEN": (
        PatternFill(fill_type="solid", start_color="FFF2CC", end_color="FFF2CC"),
        Font(bold=True, color="7F6000"),
    ),
    "REJECTED": (
        PatternFill(fill_type="solid", start_color="FCE4D6", end_color="FCE4D6"),
        Font(bold=True, color="9C0006"),
    ),
}


class ReportSheet(BaseModel):
    title: str
    headers: list[str]
    rows: list[list[object]] = Field(default_factory=list)
    status_col_index: int | None = None


def sanitize_excel_value(val: object) -> object:
    if isinstance(val, datetime) and val.tzinfo is not None:
        return val.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    if val is None or isinstance(val, (int, float, Decimal, bool, date, datetime)):
        return val
    text = str(val)
    if text and (
        text[0] in _FORMULA_PREFIXES
        or text.lstrip(" \t\r\n")[:1] in _FORMULA_LEADING_TRIGGERS
    ):
        return f"'{text}"
    return text


def _safe_sheet_title(title: str, used: set[str]) -> str:
    base = _INVALID_SHEET_CHARS_RE.sub("_", title).strip() or "Sheet"
    candidate = base[:31]
    idx = 2
    while candidate.lower() in used:
        suffix = f"_{idx}"
        candidate = f"{base[: 31 - len(suffix)]}{suffix}"
        idx += 1
    used.add(candidate.lower())
    return candidate


def _apply_status_style(cell: object, raw_val: object) -> None:
    if not isinstance(raw_val, str):
        return
    style = _STATUS_STYLES.get(raw_val.strip().upper())
    if style is None:
        return
    fill, font = style
    cell.fill = fill  # type: ignore[attr-defined]
    cell.font = font  # type: ignore[attr-defined]


def _autosize_columns(ws: object) -> None:
    for col_idx, col_cells in enumerate(ws.columns, start=1):  # type: ignore[attr-defined]
        max_len = 10
        for cell in col_cells:
            val_str = "" if cell.value is None else str(cell.value)
            max_len = max(max_len, min(len(val_str) + 3, 48))
        letter = get_column_letter(col_idx)
        ws.column_dimensions[letter].width = max_len  # type: ignore[attr-defined]


def write_verification_workbook(
    dest: Path,
    summary_rows: list[tuple[str, object]],
    sheets: list[ReportSheet],
) -> Path:
    dest_path = Path(dest)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    summary_ws = wb.active
    if summary_ws is None:
        raise RuntimeError("Workbook missing active worksheet")
    summary_ws.title = "Summary"
    summary_ws.append(["Field", "Value"])
    for cell in summary_ws[1]:
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center")

    for label, val in summary_rows:
        safe_val = sanitize_excel_value(val)
        summary_ws.append([sanitize_excel_value(label), safe_val])
        _apply_status_style(summary_ws.cell(row=summary_ws.max_row, column=2), val)

    summary_ws.freeze_panes = "A2"
    _autosize_columns(summary_ws)

    used_titles = {"summary"}
    for sheet in sheets:
        ws = wb.create_sheet(title=_safe_sheet_title(sheet.title, used_titles))
        ws.append([sanitize_excel_value(h) for h in sheet.headers])
        for cell in ws[1]:
            cell.fill = _HEADER_FILL
            cell.font = _HEADER_FONT
            cell.alignment = Alignment(horizontal="left", vertical="center")

        for row in sheet.rows:
            safe_row = [sanitize_excel_value(v) for v in row]
            ws.append(safe_row)
            if sheet.status_col_index is not None and sheet.status_col_index < len(row):
                status_cell = ws.cell(row=ws.max_row, column=sheet.status_col_index + 1)
                _apply_status_style(status_cell, row[sheet.status_col_index])

        ws.freeze_panes = "A2"
        if sheet.headers:
            last_col = get_column_letter(len(sheet.headers))
            ws.auto_filter.ref = f"A1:{last_col}{max(ws.max_row, 1)}"
        _autosize_columns(ws)

    tmp_path = dest_path.with_name(f"{dest_path.stem}.{uuid4().hex}.tmp.xlsx")
    try:
        wb.save(tmp_path)
        os.replace(tmp_path, dest_path)
    finally:
        wb.close()
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return dest_path


def render_workbook_with_review(
    src_path: Path,
    *,
    review_status: str | None,
    reviewed_by: str | None,
    reviewed_at: datetime | None,
    review_notes: str | None,
    review_history: list[dict[str, object]],
) -> bytes:
    """Return .xlsx bytes augmented in memory with live human sign-off data.

    Leaves the original deterministic workbook on disk untouched.
    """
    wb = load_workbook(src_path, data_only=False)
    try:
        if "Summary" in wb.sheetnames:
            summary_ws = wb["Summary"]
            summary_additions = [
                ("Human Sign-Off", review_status or "PENDING"),
                ("Reviewed By", reviewed_by or ""),
                ("Reviewed At (UTC)", reviewed_at or ""),
                ("Latest Review Notes", review_notes or ""),
            ]
            for label, val in summary_additions:
                summary_ws.append([sanitize_excel_value(label), sanitize_excel_value(val)])
                _apply_status_style(summary_ws.cell(row=summary_ws.max_row, column=2), val)
            _autosize_columns(summary_ws)

        sheet_title = "Human Sign-Off"
        if sheet_title in wb.sheetnames:
            del wb[sheet_title]
        ws = wb.create_sheet(title=sheet_title)
        headers = [
            "Audit Event ID",
            "Decision",
            "Reviewer",
            "Document Status at Review",
            "Timestamp (UTC)",
            "Notes",
        ]
        ws.append(headers)
        for cell in ws[1]:
            cell.fill = _HEADER_FILL
            cell.font = _HEADER_FONT
            cell.alignment = Alignment(horizontal="left", vertical="center")

        if review_history:
            for ev in review_history:
                row_vals = [
                    ev.get("event_id", ""),
                    ev.get("decision", ""),
                    ev.get("reviewer", ""),
                    ev.get("document_status_at_review") or "",
                    ev.get("created_at") or "",
                    ev.get("notes") or "",
                ]
                ws.append([sanitize_excel_value(v) for v in row_vals])
                _apply_status_style(ws.cell(row=ws.max_row, column=2), row_vals[1])
        else:
            ws.append(["", "PENDING", "", "", "", "No human sign-off recorded yet."])

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:F{max(ws.max_row, 1)}"
        _autosize_columns(ws)

        buf = BytesIO()
        wb.save(buf)
        return buf.getvalue()
    finally:
        wb.close()
