"""Trade-agnostic external Project Spec / Finish / Equipment Schedule loader.

Supports JSON, CSV, and XLSX files in either:
- Long format: columns (Tag, Spec Section, Manufacturer, Parameter, Specified, Unit)
- Wide matrix format: one row per schedule tag (Tag, Spec Section, Manufacturer, <param1>, <param2>, ...)
"""

import csv
import json
import re
from pathlib import Path

import openpyxl
from pydantic import BaseModel, Field

SUPPORTED_SCHEDULE_EXTS = frozenset({".json", ".csv", ".xlsx"})
MAX_SCHEDULE_BYTES = 10 * 1024 * 1024
_MAX_ROWS = 5_000
_MAX_COLS = 100

_TAG_ALIASES = {"tag", "item_tag", "item tag", "mark", "code", "finish_code", "finish code", "id"}
_SECTION_ALIASES = {"spec_section", "spec section", "section", "csi", "csi_section", "csi section"}
_TRADE_ALIASES = {"trade", "division", "trade_or_division", "discipline"}
_MFR_ALIASES = {
    "manufacturer",
    "specified_manufacturer",
    "specified manufacturer",
    "basis_of_design",
    "basis of design",
    "bod",
    "mfr",
}
_SUB_ALLOWED_ALIASES = {"substitution_allowed", "substitutions_allowed", "allow_substitution", "or_equal"}
_PARAM_ALIASES = {"parameter", "attribute", "property", "requirement_name", "check", "spec_parameter"}
_SPEC_ALIASES = {"specified", "specified_value", "specified value", "requirement", "spec", "value", "target"}
_UNIT_ALIASES = {"unit", "shared_unit", "uom", "units"}
_REQ_FLAG_ALIASES = {"required", "mandatory"}
_IGNORE_WIDE_COLS = {"notes", "note", "remarks", "comments", "location", "room", "floor", "area", "description"}


class SpecRequirementItem(BaseModel):
    parameter: str
    specified_value: str
    shared_unit: str | None = None
    required: bool = True


class SpecScheduleItem(BaseModel):
    item_tag: str | None = None
    spec_section: str | None = None
    trade_or_division: str | None = None
    specified_manufacturer: str | None = None
    substitution_allowed: bool | None = None
    requirements: list[SpecRequirementItem] = Field(default_factory=list)


class SpecSchedule(BaseModel):
    project_name: str | None = None
    source_filename: str | None = None
    items: list[SpecScheduleItem] = Field(default_factory=list)


def _norm_header(val: object) -> str:
    if val is None:
        return ""
    return " ".join(re.sub(r"[_\-/]+", " ", str(val).strip().lower()).split())


def _clean_str(val: object) -> str:
    if val is None:
        return ""
    return " ".join(str(val).strip().split())


def _parse_bool_optional(val: object) -> bool | None:
    s = _clean_str(val).lower()
    if not s:
        return None
    if s in ("true", "yes", "y", "1", "allowed", "or equal"):
        return True
    if s in ("false", "no", "n", "0", "prohibited", "no substitutions", "none"):
        return False
    return None


def _parse_json_schedule(path: Path) -> SpecSchedule:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        if "items" in raw and isinstance(raw["items"], list):
            sched = SpecSchedule.model_validate(raw)
            sched.source_filename = path.name
            return sched
        if "requirements" in raw and isinstance(raw["requirements"], list):
            item = SpecScheduleItem.model_validate(raw)
            return SpecSchedule(source_filename=path.name, items=[item])
        # Flat dict: {"wet_dcof": ">= 0.42 DCOF", "water_absorption": "Max 0.5%"}
        reqs = [
            SpecRequirementItem(parameter=str(k).strip(), specified_value=_clean_str(v))
            for k, v in raw.items()
            if str(k).strip() and _clean_str(v)
        ]
        if reqs:
            return SpecSchedule(
                source_filename=path.name,
                items=[SpecScheduleItem(requirements=reqs)],
            )
    elif isinstance(raw, list):
        if raw and all(isinstance(x, dict) and "requirements" in x for x in raw):
            items = [SpecScheduleItem.model_validate(x) for x in raw]
            return SpecSchedule(source_filename=path.name, items=items)
        if raw and all(isinstance(x, dict) and "parameter" in x for x in raw):
            reqs = [SpecRequirementItem.model_validate(x) for x in raw]
            return SpecSchedule(
                source_filename=path.name,
                items=[SpecScheduleItem(requirements=reqs)],
            )
    raise ValueError(f"Unrecognized JSON spec schedule structure in {path.name}")


def _parse_tabular_rows(rows: list[list[object]], source_name: str) -> SpecSchedule:
    non_empty = [r for r in rows if any(_clean_str(c) for c in r)]
    if len(non_empty) < 2:
        raise ValueError(f"Spec schedule '{source_name}' must contain a header row and at least 1 data row")

    raw_headers = [_clean_str(c) for c in non_empty[0]]
    norm_headers = [_norm_header(h) for h in raw_headers]

    def _find_col(aliases: set[str]) -> int | None:
        norm_aliases = {_norm_header(a) for a in aliases}
        for idx, nh in enumerate(norm_headers):
            if nh in norm_aliases:
                return idx
        return None

    col_tag = _find_col(_TAG_ALIASES)
    col_sec = _find_col(_SECTION_ALIASES)
    col_trade = _find_col(_TRADE_ALIASES)
    col_mfr = _find_col(_MFR_ALIASES)
    col_sub_ok = _find_col(_SUB_ALLOWED_ALIASES)
    col_param = _find_col(_PARAM_ALIASES)
    col_spec = _find_col(_SPEC_ALIASES)
    col_unit = _find_col(_UNIT_ALIASES)
    col_req = _find_col(_REQ_FLAG_ALIASES)

    def _cell(row: list[object], idx: int | None) -> str:
        if idx is None or idx >= len(row):
            return ""
        return _clean_str(row[idx])

    # Mode A: Long format (Parameter + Specified columns present)
    if col_param is not None and col_spec is not None:
        grouped: dict[tuple[str, str, str], SpecScheduleItem] = {}
        order: list[tuple[str, str, str]] = []
        for row in non_empty[1:]:
            param = _cell(row, col_param)
            spec_val = _cell(row, col_spec)
            if not param or not spec_val:
                continue
            tag = _cell(row, col_tag)
            sec = _cell(row, col_sec)
            trade = _cell(row, col_trade)
            mfr = _cell(row, col_mfr)
            sub_ok = _parse_bool_optional(_cell(row, col_sub_ok))
            unit = _cell(row, col_unit) or None
            req_flag = _parse_bool_optional(_cell(row, col_req))

            key = (tag.upper(), sec.upper(), mfr.upper())
            if key not in grouped:
                grouped[key] = SpecScheduleItem(
                    item_tag=tag or None,
                    spec_section=sec or None,
                    trade_or_division=trade or None,
                    specified_manufacturer=mfr or None,
                    substitution_allowed=sub_ok,
                    requirements=[],
                )
                order.append(key)
            grouped[key].requirements.append(
                SpecRequirementItem(
                    parameter=param,
                    specified_value=spec_val,
                    shared_unit=unit,
                    required=True if req_flag is None else req_flag,
                )
            )
        items = [grouped[k] for k in order if grouped[k].requirements]
        return SpecSchedule(source_filename=source_name, items=items)

    # Mode B: Wide matrix format (e.g. Finish / Equipment Schedule)
    meta_cols = {
        c for c in (col_tag, col_sec, col_trade, col_mfr, col_sub_ok) if c is not None
    }
    param_cols = [
        idx
        for idx, (raw_h, norm_h) in enumerate(zip(raw_headers, norm_headers, strict=True))
        if idx not in meta_cols and raw_h and norm_h not in _IGNORE_WIDE_COLS
    ]
    if not param_cols:
        raise ValueError(
            f"Spec schedule '{source_name}' has no recognizable parameter columns"
        )

    items: list[SpecScheduleItem] = []
    for row in non_empty[1:]:
        reqs: list[SpecRequirementItem] = []
        for c_idx in param_cols:
            val = _cell(row, c_idx)
            if val and val.lower() not in ("-", "—", "n/a"):
                reqs.append(
                    SpecRequirementItem(
                        parameter=raw_headers[c_idx],
                        specified_value=val,
                    )
                )
        if not reqs:
            continue
        items.append(
            SpecScheduleItem(
                item_tag=_cell(row, col_tag) or None,
                spec_section=_cell(row, col_sec) or None,
                trade_or_division=_cell(row, col_trade) or None,
                specified_manufacturer=_cell(row, col_mfr) or None,
                substitution_allowed=_parse_bool_optional(_cell(row, col_sub_ok)),
                requirements=reqs,
            )
        )
    return SpecSchedule(source_filename=source_name, items=items)


def _parse_csv_schedule(path: Path) -> SpecSchedule:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        rows: list[list[object]] = []
        for idx, row in enumerate(csv.reader(f)):
            if idx >= _MAX_ROWS:
                break
            rows.append(list(row[:_MAX_COLS]))
    return _parse_tabular_rows(rows, path.name)


def _parse_xlsx_schedule(path: Path) -> SpecSchedule:
    wb = openpyxl.load_workbook(filename=path, read_only=True, data_only=True)
    try:
        all_items: list[SpecScheduleItem] = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = [
                list(r)
                for r in ws.iter_rows(max_row=_MAX_ROWS, max_col=_MAX_COLS, values_only=True)
            ]
            non_empty = [r for r in rows if any(_clean_str(c) for c in r)]
            if len(non_empty) < 2:
                continue
            try:
                sheet_sched = _parse_tabular_rows(non_empty, f"{path.name}:{sheet_name}")
            except ValueError:
                continue
            all_items.extend(sheet_sched.items)
        return SpecSchedule(source_filename=path.name, items=all_items)
    finally:
        wb.close()


def load_spec_schedule(file_path: Path) -> SpecSchedule:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Spec schedule file not found: {path}")
    ext = path.suffix.lower()
    if ext not in SUPPORTED_SCHEDULE_EXTS:
        raise ValueError(
            f"Unsupported spec schedule format '{ext}'. Expected .json, .csv, or .xlsx"
        )
    if path.stat().st_size > MAX_SCHEDULE_BYTES:
        raise ValueError(f"Spec schedule exceeds {MAX_SCHEDULE_BYTES} byte limit")

    if ext == ".json":
        sched = _parse_json_schedule(path)
    elif ext == ".csv":
        sched = _parse_csv_schedule(path)
    else:
        sched = _parse_xlsx_schedule(path)

    total_reqs = sum(len(item.requirements) for item in sched.items)
    if not sched.items or total_reqs == 0:
        raise ValueError(f"Spec schedule '{path.name}' contains no valid specification requirements")
    return sched
