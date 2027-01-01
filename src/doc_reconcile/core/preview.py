"""Content-addressed PDF blob storage, PNG page rendering, and citation box locator."""

import contextlib
import io
import os
import re
import shutil
from pathlib import Path
from uuid import uuid4

import pdfplumber
import pypdfium2 as pdfium
import pytesseract
from PIL import ImageOps
from pydantic import BaseModel, Field

from doc_reconcile.core.config import PROJECT_ROOT

BLOB_DIR = PROJECT_ROOT / "cache" / "blobs"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)?")


class HighlightBox(BaseModel):
    x0: float
    y0: float
    x1: float
    y1: float
    text: str = ""


class PageLocateResult(BaseModel):
    page_number: int
    page_count: int
    method: str  # pdf_native | pdf_ocr
    match_quality: str  # exact | fuzzy | value | none
    boxes: list[HighlightBox] = Field(default_factory=list)


def _valid_sha256(file_sha256: str | None) -> str | None:
    if not file_sha256:
        return None
    cleaned = file_sha256.strip().lower()
    return cleaned if _SHA256_RE.match(cleaned) else None


def resolve_pdf_blob(
    file_sha256: str | None,
    *,
    blob_dir: Path | None = None,
) -> Path | None:
    sha = _valid_sha256(file_sha256)
    if sha is None:
        return None
    root = (blob_dir or BLOB_DIR).resolve()
    candidate = (root / f"{sha}.pdf").resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def store_pdf_blob(
    file_path: Path,
    file_sha256: str,
    *,
    blob_dir: Path | None = None,
) -> Path | None:
    src = Path(file_path)
    if src.suffix.lower() != ".pdf" or not src.is_file():
        return None
    sha = _valid_sha256(file_sha256)
    if sha is None:
        return None

    root = blob_dir or BLOB_DIR
    dest = root / f"{sha}.pdf"
    if dest.is_file():
        return dest

    try:
        root.mkdir(parents=True, exist_ok=True)
        tmp = root / f"{sha}.{uuid4().hex}.tmp.pdf"
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                with contextlib.suppress(OSError):
                    tmp.unlink(missing_ok=True)
        return dest
    except OSError:
        return None


def _open_pdfium(path: Path) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError:
        return pdfium.PdfDocument(str(path), password="")


def render_pdf_page_png(
    blob_path: Path,
    page_number: int,
    *,
    max_edge: int = 1600,
) -> tuple[bytes, int]:
    if page_number < 1:
        raise ValueError("page_number must be >= 1")

    pdf = _open_pdfium(blob_path)
    page = None
    bitmap = None
    try:
        page_count = len(pdf)
        if page_number > page_count:
            raise ValueError(f"Page {page_number} exceeds document page count ({page_count})")
        page = pdf[page_number - 1]
        width, height = page.get_size()
        long_edge = max(width, height, 1.0)
        scale = min(2.2, float(max_edge) / long_edge)
        bitmap = page.render(scale=scale)
        pil_img = bitmap.to_pil()
    finally:
        if bitmap is not None:
            bitmap.close()
        if page is not None:
            page.close()
        pdf.close()

    buf = io.BytesIO()
    pil_img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), page_count


def _extract_native_words(blob_path: Path, page_number: int) -> tuple[list[dict[str, object]], int]:
    with pdfplumber.open(blob_path, password="") as pdf:
        page_count = len(pdf.pages)
        if page_number < 1 or page_number > page_count:
            raise ValueError(f"Page {page_number} exceeds document page count ({page_count})")
        page = pdf.pages[page_number - 1]
        pw = max(float(page.width or 1.0), 1.0)
        ph = max(float(page.height or 1.0), 1.0)
        raw_words = page.extract_words(keep_blank_chars=False, use_text_flow=True) or []
        words: list[dict[str, object]] = []
        for w in raw_words:
            txt = str(w.get("text") or "").strip()
            if not txt:
                continue
            words.append(
                {
                    "text": txt,
                    "x0": max(0.0, min(1.0, float(w["x0"]) / pw)),
                    "y0": max(0.0, min(1.0, float(w["top"]) / ph)),
                    "x1": max(0.0, min(1.0, float(w["x1"]) / pw)),
                    "y1": max(0.0, min(1.0, float(w["bottom"]) / ph)),
                }
            )
        return words, page_count


def _extract_ocr_words(blob_path: Path, page_number: int) -> tuple[list[dict[str, object]], int]:
    pdf = _open_pdfium(blob_path)
    page = None
    bitmap = None
    try:
        page_count = len(pdf)
        if page_number < 1 or page_number > page_count:
            raise ValueError(f"Page {page_number} exceeds document page count ({page_count})")
        page = pdf[page_number - 1]
        width, height = page.get_size()
        long_edge = max(width, height, 1.0)
        scale = min(2.2, 2400.0 / long_edge)
        bitmap = page.render(scale=scale)
        pil_img = bitmap.to_pil()
    finally:
        if bitmap is not None:
            bitmap.close()
        if page is not None:
            page.close()
        pdf.close()

    img_w = max(float(pil_img.width), 1.0)
    img_h = max(float(pil_img.height), 1.0)
    gray = ImageOps.autocontrast(ImageOps.grayscale(pil_img))
    data = pytesseract.image_to_data(gray, config="--psm 3", output_type=pytesseract.Output.DICT)

    words: list[dict[str, object]] = []
    for raw_txt, left, top, w_px, h_px in zip(
        data.get("text", []),
        data.get("left", []),
        data.get("top", []),
        data.get("width", []),
        data.get("height", []),
        strict=False,
    ):
        txt = str(raw_txt).strip()
        if not txt or int(w_px) <= 0 or int(h_px) <= 0:
            continue
        words.append(
            {
                "text": txt,
                "x0": max(0.0, min(1.0, float(left) / img_w)),
                "y0": max(0.0, min(1.0, float(top) / img_h)),
                "x1": max(0.0, min(1.0, float(left + w_px) / img_w)),
                "y1": max(0.0, min(1.0, float(top + h_px) / img_h)),
            }
        )
    return words, page_count


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _merge_word_boxes(words: list[dict[str, object]], indices: list[int]) -> list[HighlightBox]:
    if not indices:
        return []
    uniq = sorted(set(indices))
    selected = [words[i] for i in uniq]
    selected.sort(key=lambda w: (round(float(w["y0"]), 2), float(w["x0"])))

    merged: list[dict[str, object]] = []
    for w in selected:
        if not merged:
            merged.append(dict(w))
            continue
        prev = merged[-1]
        same_line = abs(float(w["y0"]) - float(prev["y0"])) <= 0.018
        close_x = float(w["x0"]) - float(prev["x1"]) <= 0.045
        if same_line and close_x:
            prev["x0"] = min(float(prev["x0"]), float(w["x0"]))
            prev["y0"] = min(float(prev["y0"]), float(w["y0"]))
            prev["x1"] = max(float(prev["x1"]), float(w["x1"]))
            prev["y1"] = max(float(prev["y1"]), float(w["y1"]))
            prev["text"] = f"{prev['text']} {w['text']}"
        else:
            merged.append(dict(w))

    pad = 0.004
    return [
        HighlightBox(
            x0=round(max(0.0, float(m["x0"]) - pad), 4),
            y0=round(max(0.0, float(m["y0"]) - pad), 4),
            x1=round(min(1.0, float(m["x1"]) + pad), 4),
            y1=round(min(1.0, float(m["y1"]) + pad), 4),
            text=str(m["text"]),
        )
        for m in merged
    ]


def _match_query_indices(
    words: list[dict[str, object]],
    query_tokens: list[str],
) -> tuple[str, list[int]]:
    if not words or not query_tokens:
        return "none", []

    flat_tokens: list[tuple[str, int]] = []
    for w_idx, w in enumerate(words):
        for tok in _tokenize(str(w["text"])):
            flat_tokens.append((tok, w_idx))

    if not flat_tokens:
        return "none", []

    q_len = len(query_tokens)
    f_len = len(flat_tokens)

    # 1. Exact contiguous token match
    if q_len <= f_len:
        for start in range(f_len - q_len + 1):
            if all(flat_tokens[start + j][0] == query_tokens[j] for j in range(q_len)):
                matched = [flat_tokens[start + j][1] for j in range(q_len)]
                return "exact", matched

    # 2. Best sliding-window token overlap
    q_set = set(query_tokens)
    q_nums = {t for t in q_set if any(ch.isdigit() for ch in t)}
    win_size = min(f_len, max(q_len + 5, 6))
    best_score = 0.0
    best_indices: list[int] = []

    for start in range(max(1, f_len - win_size + 1)):
        chunk = flat_tokens[start : start + win_size]
        hit_positions = [pos for pos, (tok, _) in enumerate(chunk) if tok in q_set]
        if not hit_positions:
            continue
        hit_toks = {chunk[pos][0] for pos in hit_positions}
        coverage = len(hit_toks) / len(q_set)
        num_bonus = 0.15 if (q_nums and (hit_toks & q_nums)) else 0.0
        span = hit_positions[-1] - hit_positions[0] + 1
        density = len(hit_positions) / max(span, 1)
        score = coverage + num_bonus + 0.1 * density
        if score > best_score:
            best_score = score
            lo, hi = hit_positions[0], hit_positions[-1]
            best_indices = [chunk[p][1] for p in range(lo, hi + 1)]

    min_needed = 0.50 if len(q_set) > 1 else 0.99
    if best_score >= min_needed and best_indices:
        return "fuzzy", best_indices

    return "none", []


def locate_snippet_boxes(
    blob_path: Path,
    page_number: int,
    *,
    snippet: str = "",
    actual: str | None = None,
) -> PageLocateResult:
    words, page_count = _extract_native_words(blob_path, page_number)
    method = "pdf_native"
    native_alnum = sum(ch.isalnum() for w in words for ch in str(w["text"]))
    if native_alnum < 40:
        words, page_count = _extract_ocr_words(blob_path, page_number)
        method = "pdf_ocr"

    snippet_tokens = _tokenize(snippet)
    quality, indices = _match_query_indices(words, snippet_tokens)

    if not indices and actual:
        actual_tokens = _tokenize(actual)
        val_quality, val_indices = _match_query_indices(words, actual_tokens)
        if val_indices:
            quality = "value" if val_quality != "none" else "none"
            indices = val_indices

    boxes = _merge_word_boxes(words, indices)
    return PageLocateResult(
        page_number=page_number,
        page_count=page_count,
        method=method,
        match_quality=quality if boxes else "none",
        boxes=boxes,
    )
