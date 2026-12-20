from pathlib import Path

import pypdfium2 as pdfium
from openpyxl import Workbook
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from doc_reconcile.core.config import PROJECT_ROOT


def _write_text_pdf(dest: Path, pages: list[list[str]]) -> Path:
    c = canvas.Canvas(str(dest), pagesize=letter, invariant=1)
    _, height = letter
    for lines in pages:
        y = height - 54
        for idx, line in enumerate(lines):
            font = "Helvetica-Bold" if idx == 0 else "Helvetica"
            size = 13 if idx == 0 else 10
            c.setFont(font, size)
            c.drawString(54, y, line)
            y -= 18 if idx == 0 else 14
        c.showPage()
    c.save()
    return dest


def _render_rotated_scan(src_pdf: Path, dest_pdf: Path, angle: float = 2.5) -> Path:
    pdf = pdfium.PdfDocument(str(src_pdf))
    page = pdf[0]
    bitmap = page.render(scale=2.0)
    pil_img = bitmap.to_pil().convert("RGB").rotate(angle, expand=True, fillcolor="white")
    pil_img.save(str(dest_pdf), "PDF", resolution=150.0)
    page.close()
    pdf.close()
    return dest_pdf


def _write_quote_xlsx(dest: Path) -> Path:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Vendor Quote"
    ws.append(["SKU", "Description", "Qty", "UOM", "Unit Price", "Line Total"])
    ws.append(["EMT-075", "3/4 in EMT Conduit 10ft", 200, "FT", 0.88, 176.00])
    ws.append(["THHN-12", "12 AWG Copper Wire 500ft", 4, "RL", 91.00, 364.00])
    ws.append(["BOX-4SQ", "4in Square Steel Box 2-1/8", 50, "EA", 2.30, 115.00])
    wb.save(dest)
    wb.close()
    return dest


def generate_starter_samples(out_dir: Path | None = None) -> dict[str, Path]:
    target = out_dir or (PROJECT_ROOT / "samples" / "raw")
    target.mkdir(parents=True, exist_ok=True)
    generated: dict[str, Path] = {}

    generated["coa_clean"] = _write_text_pdf(
        target / "coa_clean_pbs_buffer.pdf",
        [
            [
                "CERTIFICATE OF ANALYSIS — BIOGENIC REAGENTS INC.",
                "Product: 10X PBS Buffer, Molecular Biology Grade",
                "Catalog No: BG-1044   Lot No: BG-2026-0418",
                "Release Date: 2026-04-20   Expiration Date: 2028-04-20",
                "------------------------------------------------------------",
                "Test Parameter       | Specification      | Measured Result",
                "pH (at 25C)          | 7.30 - 7.50        | 7.41",
                "Purity (HPLC)        | >= 99.0%           | 99.6%",
                "Endotoxin (LAL)      | < 0.05 EU/mL       | 0.012 EU/mL",
                "DNase / RNase        | None Detected      | None Detected",
                "QA Sign-Off: Dr. M. Vance (Synthetic Portfolio Sample)",
            ]
        ],
    )

    generated["coa_oos"] = _write_text_pdf(
        target / "coa_oos_reagent.pdf",
        [
            [
                "CERTIFICATE OF ANALYSIS — BIOGENIC REAGENTS INC.",
                "Product: Tris-HCl 1M Stock Solution",
                "Catalog No: BG-2091   Lot No: BG-2024-0082",
                "Release Date: 2024-02-01   Expiration Date: 2026-02-01",
                "------------------------------------------------------------",
                "Test Parameter       | Specification      | Measured Result",
                "pH (at 25C)          | 7.90 - 8.10        | 8.34",
                "Purity (HPLC)        | >= 99.5%           | 98.1%",
                "Endotoxin (LAL)      | < 0.05 EU/mL       | 0.140 EU/mL",
                "Status Note: Synthetic OOS + Expired Test Fixture",
            ]
        ],
    )

    generated["coa_scanned_rotated"] = _render_rotated_scan(
        generated["coa_clean"],
        target / "coa_scanned_rotated.pdf",
        angle=2.5,
    )

    generated["quote_clean"] = _write_text_pdf(
        target / "quote_clean_vendor_a.pdf",
        [
            [
                "VENDOR QUOTE — APEX INDUSTRIAL SUPPLY",
                "Quote No: Q-8841   Date: 2026-11-12   Valid Until: 2026-12-31",
                "Lead Time: 5 Business Days   FOB: Destination",
                "------------------------------------------------------------",
                "SKU      | Description                  | Qty | UOM | Unit $  | Line Total",
                "EMT-075  | 3/4 in EMT Conduit 10ft      | 200 | FT  | $0.85   | $170.00",
                "THHN-12  | 12 AWG Copper Wire 500ft     |   4 | RL  | $92.50  | $370.00",
                "BOX-4SQ  | 4in Square Steel Box 2-1/8   |  50 | EA  | $2.40   | $120.00",
                "------------------------------------------------------------",
                "Subtotal: $660.00   Sales Tax (6%): $39.60   Total: $699.60",
            ]
        ],
    )

    generated["quote_math_error"] = _write_text_pdf(
        target / "quote_math_error_vendor_b.pdf",
        [
            [
                "QUOTATION — MID-ATLANTIC WHOLESALE DIST.",
                "Quote Ref: MAW-44210   Date: 2026-11-14",
                "Lead Time: 10-14 Business Days   FOB: Origin",
                "------------------------------------------------------------",
                "Item No  | Description                  | Qty | UOM | Unit $  | Extended",
                "CON-75   | 0.75in Conduit Steel (100ft) |   2 | C   | $82.00  | $184.00",
                "WR-12C   | #12 THHN Stranded Spool      |   4 | EA  | $90.00  | $360.00",
                "JB-400   | 4x4 Junction Box Deep        |  50 | EA  | $2.25   | $112.50",
                "------------------------------------------------------------",
                "Subtotal: $656.50   Sales Tax (6%): $39.39   Total: $695.89",
                "Notes: Excludes liftgate delivery ($145) and 4% copper surcharge.",
            ]
        ],
    )

    generated["quote_xlsx_clean"] = _write_quote_xlsx(target / "quote_clean_vendor_c.xlsx")

    generated["bundle_mixed"] = _write_text_pdf(
        target / "bundle_mixed_docs.pdf",
        [
            [
                "VENDOR QUOTE — APEX INDUSTRIAL SUPPLY",
                "Quote No: Q-9012   Page 1 of 2   Date: 2026-12-01",
                "Item: 1 in EMT Conduit 10ft | Qty: 100 FT | Unit: $1.35 | Total: $135.00",
            ],
            [
                "VENDOR QUOTE — APEX INDUSTRIAL SUPPLY (CONTINUED)",
                "Quote No: Q-9012   Page 2 of 2",
                "Subtotal: $135.00   Tax: $8.10   Grand Total: $143.10",
            ],
            [
                "CERTIFICATE OF ANALYSIS — BIOGENIC REAGENTS INC.",
                "Product: Nuclease-Free Water   Lot No: BG-2026-091",
                "Endotoxin: < 0.005 EU/mL   Measured: 0.001 EU/mL   Exp: 2028-09-01",
            ],
            [
                "STANDARD TERMS AND CONDITIONS OF SALE",
                "1. Payment terms Net 30 unless otherwise stated in writing.",
                "2. Restocking fee of 15% applies to all non-defective returns.",
            ],
        ],
    )

    owner_locked_path = target / "triage_owner_locked_readable.pdf"
    owner_writer = PdfWriter()
    for page in PdfReader(str(generated["quote_clean"])).pages:
        owner_writer.add_page(page)
    owner_writer.encrypt(user_password="", owner_password="admin_only_password")
    with owner_locked_path.open("wb") as f:
        owner_writer.write(f)
    generated["triage_owner_locked"] = owner_locked_path

    enc_path = target / "triage_encrypted.pdf"
    enc_writer = PdfWriter()
    for page in PdfReader(str(generated["quote_clean"])).pages:
        enc_writer.add_page(page)
    enc_writer.encrypt(user_password="secret123", owner_password="admin_only_password")
    with enc_path.open("wb") as f:
        enc_writer.write(f)
    generated["triage_encrypted"] = enc_path

    corrupt_path = target / "triage_corrupt.pdf"
    corrupt_path.write_bytes(b"%PDF-1.7\nCORRUPTED_TRUNCATED_STREAM_BYTES")
    generated["triage_corrupt"] = corrupt_path

    spoofed_path = target / "triage_spoofed.pdf"
    spoofed_path.write_text("<html>not actually a pdf</html>", encoding="utf-8")
    generated["triage_spoofed"] = spoofed_path

    return generated


if __name__ == "__main__":
    files = generate_starter_samples()
    for key, path in files.items():
        print(f"Generated {key:22s} -> {path.name} ({path.stat().st_size} bytes)")
