"""Deterministic labelled evaluation dataset generator for ProofDesk (175 documents).

Produces:
  - 160 synthetic labelled financial documents across all 7 formats (digital PDF across 4 layouts,
    multi-invoice PDFs, scanned/rotated/noisy PDFs, JPG, PNG, multi-frame TIFF, multi-sheet XLSX,
    legacy XLS, encoding-varied CSV) plus deliberate validation traps (math errors, missing fields,
    exact & fuzzy duplicates) and corrupt/encrypted/empty/wrong-extension files.
  - 15 real-world scanned receipts from ICDAR 2019 SROIE (CC-BY-4.0, Hugging Face test split)
    for realistic out-of-distribution OCR & extraction evaluation.

Run: python eval/generate_dataset.py
"""

from __future__ import annotations

import csv
import io
import json
import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import openpyxl
import pypdf
import xlwt
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

EVAL_ROOT = Path(__file__).resolve().parent
DATASET_DIR = EVAL_ROOT / "dataset"
FILES_DIR = DATASET_DIR / "files"
SROIE_DIR = DATASET_DIR / "sroie_real"
MANIFEST_PATH = DATASET_DIR / "manifest.json"

SUPPLIERS = [
    "Northwind Supply Co.",
    "Beacon Logistics Inc.",
    "Meridian Cloud Ltd.",
    "Dhaka Fiber Systems",
    "EuroParts GmbH",
    "Atlas Industrial Corp.",
    "GreenLeaf Packaging Ltd.",
    "Summit Hardware Group",
    "Crescent Office Supplies",
    "Pacific Freight Solutions",
    "Nordic Precision AB",
    "Thames Medical Devices",
]

CUSTOMERS = [
    "Harbor Retail Ltd.",
    "Evergreen Foods Corp.",
    "Maple Health Services",
    "Delta Construction LLC",
    "Crescent Traders Ltd.",
    "Oak Street Hospitality",
    "Metro Clinics Group",
    "Bayview Electronics Inc.",
    "Starlight Apparel Co.",
    "Cedar Point Logistics",
]

ITEMS = [
    ("Cloud Compute Cluster", Decimal("125.00")),
    ("Thermal Label Rolls", Decimal("18.50")),
    ("Enterprise Support SLA", Decimal("350.00")),
    ("Freight Pallet Delivery", Decimal("95.00")),
    ("Surgical Gloves Box", Decimal("24.00")),
    ("Barcode Scanner Pro", Decimal("145.00")),
    ("Managed Database Node", Decimal("210.00")),
    ("Warehouse Rack Unit", Decimal("80.00")),
    ("Compliance Audit Review", Decimal("420.00")),
    ("Backup Power Supply", Decimal("165.00")),
    ("Network Switch 24-Port", Decimal("275.00")),
    ("Packaging Tape Case", Decimal("32.50")),
]

CURRENCIES = [
    ("USD", "$", False),
    ("EUR", "€", False),
    ("GBP", "£", False),
    ("BDT", "BDT ", False),
    ("CAD", "CAD ", False),
]


def _load_font(size: int = 24) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _format_num(val: Decimal, european: bool = False) -> str:
    s = f"{val:,.2f}"
    if european:
        return s.replace(",", "_").replace(".", ",").replace("_", ".")
    return s


def _make_invoice_spec(
    rng: random.Random,
    idx: int,
    *,
    layout: str = "clean_corporate",
    force_currency: tuple[str, str, bool] | None = None,
    math_error: bool = False,
    missing_field: str | None = None,
    override_supplier: str | None = None,
    override_inv_no: str | None = None,
    override_date: date | None = None,
    override_lines: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    curr_code, curr_sym, _ = force_currency or rng.choice(CURRENCIES)
    supplier = override_supplier or rng.choice(SUPPLIERS)
    customer = rng.choice(CUSTOMERS)
    inv_no = override_inv_no or f"INV-2026-{1000 + idx:04d}"
    inv_date = override_date or (date(2026, 1, 10) + timedelta(days=rng.randint(0, 310)))

    if override_lines is not None:
        line_items = override_lines
    else:
        n_lines = rng.randint(2, 4)
        chosen = rng.sample(ITEMS, k=n_lines)
        line_items = []
        for desc, price in chosen:
            qty = Decimal(rng.randint(1, 6))
            amt = (qty * price).quantize(Decimal("0.01"))
            line_items.append(
                {
                    "description": desc,
                    "quantity": f"{qty:.2f}",
                    "unit_price": f"{price:.2f}",
                    "amount": f"{amt:.2f}",
                }
            )

    subtotal = sum((Decimal(li["amount"]) for li in line_items), Decimal("0.00"))
    tax_rate = rng.choice([Decimal("0.05"), Decimal("0.10"), Decimal("0.15"), Decimal("0.20")])
    tax = (subtotal * tax_rate).quantize(Decimal("0.01"))
    total = (subtotal + tax).quantize(Decimal("0.01"))

    expected_flags: list[str] = []
    if math_error:
        total = (total + Decimal("47.50")).quantize(Decimal("0.01"))
        expected_flags.append("TOTAL_MATH_MISMATCH")

    if missing_field == "invoice_number":
        inv_no = None  # type: ignore[assignment]
        expected_flags.append("MISSING_REQUIRED_FIELD")
    elif missing_field == "total":
        total = None  # type: ignore[assignment]
        expected_flags.append("MISSING_REQUIRED_FIELD")

    return {
        "layout": layout,
        "currency_symbol": curr_sym,
        "ground_truth": {
            "invoice_number": inv_no,
            "invoice_date": inv_date.isoformat(),
            "supplier_name": supplier,
            "customer_name": customer,
            "subtotal": f"{subtotal:.2f}",
            "tax": f"{tax:.2f}",
            "total": f"{total:.2f}" if total is not None else None,
            "currency": curr_code,
            "line_items": line_items,
        },
        "expected_flags": expected_flags,
        "expected_needs_review": bool(expected_flags),
    }


def _spec_to_lines(spec: dict[str, Any]) -> list[str]:
    gt = spec["ground_truth"]
    layout = spec["layout"]
    eu = layout == "european_decimal"
    sym = spec["currency_symbol"] if not eu else "€"

    def _m(v: str | None) -> str:
        if v is None:
            return ""
        return f"{sym}{_format_num(Decimal(v), european=eu)}"

    dt_str = gt["invoice_date"]
    if eu:
        y, mo, d = dt_str.split("-")
        dt_disp = f"{d}/{mo}/{y}"
    elif layout == "compact_receipt":
        dt_obj = date.fromisoformat(dt_str)
        dt_disp = dt_obj.strftime("%d %b %Y")
    else:
        dt_disp = dt_str

    lines: list[str] = []
    if layout == "clean_corporate":
        lines.append(gt["supplier_name"])
        lines.append("TAX INVOICE")
        if gt["invoice_number"]:
            lines.append(f"Invoice Number: {gt['invoice_number']}")
        lines.append(f"Invoice Date: {dt_disp}")
        lines.append(f"Currency: {gt['currency']}")
        lines.append(f"Bill To: {gt['customer_name']}")
        lines.append("Description Qty Unit Price Amount")
        for li in gt["line_items"]:
            q = Decimal(li["quantity"]).to_integral_value()
            lines.append(
                f"{li['description']} {q} {_format_num(Decimal(li['unit_price']))} "
                f"{_format_num(Decimal(li['amount']))}"
            )
        lines.append(f"Subtotal: {_m(gt['subtotal'])}")
        lines.append(f"Tax: {_m(gt['tax'])}")
        if gt["total"] is not None:
            lines.append(f"Total Due: {_m(gt['total'])}")
    elif layout == "modern_minimal":
        lines.append("INVOICE")
        lines.append(f"From: {gt['supplier_name']}")
        lines.append(f"Customer: {gt['customer_name']}")
        if gt["invoice_number"]:
            lines.append(f"Inv No: {gt['invoice_number']}")
        lines.append(f"Issue Date: {dt_disp}")
        lines.append(f"Currency: {gt['currency']}")
        lines.append("Item Quantity Rate Line Total")
        for li in gt["line_items"]:
            q = Decimal(li["quantity"]).to_integral_value()
            lines.append(
                f"{li['description']} {q} {_format_num(Decimal(li['unit_price']))} "
                f"{_format_num(Decimal(li['amount']))}"
            )
        lines.append(f"Sub-total: {_m(gt['subtotal'])}")
        lines.append(f"VAT: {_m(gt['tax'])}")
        if gt["total"] is not None:
            lines.append(f"Grand Total: {_m(gt['total'])}")
    elif layout == "compact_receipt":
        lines.append(f"Merchant: {gt['supplier_name']}")
        lines.append("RECEIPT")
        if gt["invoice_number"]:
            lines.append(f"Receipt #: {gt['invoice_number']}")
        lines.append(f"Dated: {dt_disp}")
        lines.append(f"Client: {gt['customer_name']}")
        lines.append(f"Curr: {gt['currency']}")
        lines.append("Product Qty Price Total")
        for li in gt["line_items"]:
            q = Decimal(li["quantity"]).to_integral_value()
            lines.append(
                f"{li['description']} {q} {_format_num(Decimal(li['unit_price']))} "
                f"{_format_num(Decimal(li['amount']))}"
            )
        lines.append(f"Subtotal: {_m(gt['subtotal'])}")
        lines.append(f"Sales Tax: {_m(gt['tax'])}")
        if gt["total"] is not None:
            lines.append(f"Amount Due: {_m(gt['total'])}")
    else:  # european_decimal
        lines.append("INVOICE")
        lines.append(f"Supplier: {gt['supplier_name']}")
        lines.append(f"Buyer: {gt['customer_name']}")
        if gt["invoice_number"]:
            lines.append(f"Invoice No: {gt['invoice_number']}")
        lines.append(f"Invoice Date: {dt_disp}")
        lines.append(f"Currency: {gt['currency']}")
        lines.append("Description Qty Unit Price Amount")
        for li in gt["line_items"]:
            q = Decimal(li["quantity"]).to_integral_value()
            lines.append(
                f"{li['description']} {q} {_format_num(Decimal(li['unit_price']), european=True)} "
                f"{_format_num(Decimal(li['amount']), european=True)}"
            )
        lines.append(f"Net Amount: {_m(gt['subtotal'])}")
        lines.append(f"VAT: {_m(gt['tax'])}")
        if gt["total"] is not None:
            lines.append(f"Total Payable: {_m(gt['total'])}")

    return lines


def _render_digital_pdf(specs: list[dict[str, Any]], out_path: Path) -> None:
    c = canvas.Canvas(str(out_path), pagesize=letter)
    for spec in specs:
        c.setFont("Helvetica", 11)
        y = 740
        for ln in _spec_to_lines(spec):
            c.drawString(50, y, ln)
            y -= 22
            if y < 70:
                c.showPage()
                c.setFont("Helvetica", 11)
                y = 740
        c.showPage()
    c.save()


def _render_invoice_pil(
    spec: dict[str, Any],
    rng: random.Random,
    *,
    degrade: bool = False,
) -> Image.Image:
    img = Image.new("RGB", (1100, 1400), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = _load_font(26)
    y = 65
    for ln in _spec_to_lines(spec):
        draw.text((65, y), ln, fill=(18, 18, 22), font=font)
        y += 50

    if degrade:
        # Realistic scan imperfections: mild tilt, slight blur, paper grain noise
        angle = rng.uniform(-2.6, 2.6)
        if abs(angle) < 0.7:
            angle = 1.6
        img = img.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(248, 246, 242))
        if rng.random() < 0.5:
            img = img.filter(ImageFilter.GaussianBlur(radius=0.6))
        arr = np.array(img, dtype=np.int16)
        noise = rng.randint(4, 10)
        rng_np = np.random.default_rng(rng.randint(1, 999999))
        delta = rng_np.integers(-noise, noise + 1, size=arr.shape, dtype=np.int16)
        arr = np.clip(arr + delta, 0, 255).astype(np.uint8)
        img = Image.fromarray(arr)
    return img


def _render_scanned_pdf(spec: dict[str, Any], rng: random.Random, out_path: Path) -> None:
    pil_img = _render_invoice_pil(spec, rng, degrade=True)
    buf = io.BytesIO()
    pil_img.save(buf, format="JPEG", quality=84)
    buf.seek(0)
    c = canvas.Canvas(str(out_path), pagesize=letter)
    c.drawImage(ImageReader(buf), 18, 18, width=576, height=756, preserveAspectRatio=True)
    c.showPage()
    c.save()


def _write_xlsx(specs: list[dict[str, Any]], out_path: Path, grouped_lines: bool = False) -> None:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "Invoices_A"
    ws1.append(["ProofDesk Synthetic Export"])
    if grouped_lines:
        ws1.append(
            [
                "Inv No",
                "Invoice Date",
                "Vendor",
                "Client",
                "Description",
                "Qty",
                "Rate",
                "Line Total",
                "Subtotal",
                "VAT",
                "Grand Total",
                "Currency",
            ]
        )
        for sp in specs[: max(1, len(specs) // 2)]:
            gt = sp["ground_truth"]
            for li in gt["line_items"]:
                ws1.append(
                    [
                        gt["invoice_number"],
                        gt["invoice_date"],
                        gt["supplier_name"],
                        gt["customer_name"],
                        li["description"],
                        li["quantity"],
                        li["unit_price"],
                        li["amount"],
                        gt["subtotal"],
                        gt["tax"],
                        gt["total"],
                        gt["currency"],
                    ]
                )
    else:
        ws1.append(["Invoice #", "Date", "Supplier", "Customer", "Subtotal", "Tax", "Total", "Currency"])
        for sp in specs[: max(1, len(specs) // 2)]:
            gt = sp["ground_truth"]
            ws1.append(
                [
                    gt["invoice_number"],
                    gt["invoice_date"],
                    gt["supplier_name"],
                    gt["customer_name"],
                    gt["subtotal"],
                    gt["tax"],
                    gt["total"],
                    gt["currency"],
                ]
            )

    if len(specs) > 1:
        ws2 = wb.create_sheet("Invoices_B")
        ws2.append(["Bill #", "Issue Date", "Vendor", "Buyer", "Net Amount", "VAT", "Total Due", "Curr"])
        for sp in specs[max(1, len(specs) // 2) :]:
            gt = sp["ground_truth"]
            ws2.append(
                [
                    gt["invoice_number"],
                    gt["invoice_date"],
                    gt["supplier_name"],
                    gt["customer_name"],
                    gt["subtotal"],
                    gt["tax"],
                    gt["total"],
                    gt["currency"],
                ]
            )
    wb.save(out_path)


def _write_xls(spec: dict[str, Any], out_path: Path) -> None:
    wb = xlwt.Workbook()
    ws = wb.add_sheet("Invoices")
    headers = ["Invoice No", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total", "Currency"]
    gt = spec["ground_truth"]
    vals = [
        gt["invoice_number"],
        gt["invoice_date"],
        gt["supplier_name"],
        gt["customer_name"],
        gt["subtotal"],
        gt["tax"],
        gt["total"],
        gt["currency"],
    ]
    for ci, h in enumerate(headers):
        ws.write(0, ci, h)
    for ci, v in enumerate(vals):
        ws.write(1, ci, v)
    wb.save(str(out_path))


def _write_csv(spec: dict[str, Any], out_path: Path, delimiter: str = ",", bom: bool = False) -> None:
    gt = spec["ground_truth"]
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter)
    writer.writerow(
        [
            "Inv No",
            "Date",
            "Vendor",
            "Client",
            "Description",
            "Qty",
            "Unit Price",
            "Line Total",
            "Subtotal",
            "Tax",
            "Total",
            "Currency",
        ]
    )
    for li in gt["line_items"]:
        writer.writerow(
            [
                gt["invoice_number"],
                gt["invoice_date"],
                gt["supplier_name"],
                gt["customer_name"],
                li["description"],
                li["quantity"],
                li["unit_price"],
                li["amount"],
                gt["subtotal"],
                gt["tax"],
                gt["total"],
                gt["currency"],
            ]
        )
    prefix = "\ufeff" if bom else ""
    out_path.write_bytes((prefix + buf.getvalue()).encode("utf-8"))


def _fetch_sroie_subset(count: int = 15) -> list[dict[str, Any]]:
    """Download a small CC-BY-4.0 ICDAR 2019 SROIE real-world scanned receipt subset."""
    SROIE_DIR.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    try:
        resp = httpx.get(
            "https://datasets-server.huggingface.co/rows",
            params={
                "dataset": "jsdnrs/ICDAR2019-SROIE",
                "config": "default",
                "split": "test",
                "offset": 0,
                "length": count,
            },
            timeout=20.0,
        )
        resp.raise_for_status()
        rows = resp.json().get("rows", [])
    except Exception as exc:
        print(f"[eval] Warning: could not fetch SROIE real subset ({exc}); continuing with synthetic set.")
        return []

    for idx, item in enumerate(rows):
        row = item.get("row", {})
        img_info = row.get("image") or {}
        img_url = img_info.get("src")
        entities = row.get("entities") or {}
        key = row.get("key") or f"sroie_{idx:02d}"
        if not img_url:
            continue
        dest = SROIE_DIR / f"{key}.jpg"
        if not dest.exists():
            try:
                img_resp = httpx.get(img_url, timeout=20.0)
                img_resp.raise_for_status()
                dest.write_bytes(img_resp.content)
            except Exception as exc:
                print(f"[eval] Warning: skipping SROIE {key}: {exc}")
                continue
        records.append(
            {
                "id": f"sroie_{idx + 1:03d}",
                "relative_path": str(dest.relative_to(DATASET_DIR)).replace("\\", "/"),
                "format": "sroie_real_jpg",
                "source_dataset": "ICDAR2019-SROIE (CC-BY-4.0)",
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": [],
                "expected_needs_review": False,
                "evaluated_fields": ["supplier_name", "invoice_date", "total"],
                "invoices": [
                    {
                        "invoice_number": None,
                        "invoice_date": entities.get("date"),
                        "supplier_name": entities.get("company"),
                        "customer_name": None,
                        "subtotal": None,
                        "tax": None,
                        "total": entities.get("total"),
                        "currency": None,
                        "line_items": [],
                    }
                ],
            }
        )
    return records


def generate_all(seed: int = 20261201, include_sroie: bool = True) -> dict[str, Any]:
    rng = random.Random(seed)
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    docs: list[dict[str, Any]] = []
    seq = 1

    layouts = ["clean_corporate", "modern_minimal", "compact_receipt", "european_decimal"]

    # 1. Digital PDFs (45 docs across 4 layouts)
    for i in range(45):
        layout = layouts[i % len(layouts)]
        force_curr = ("EUR", "€", False) if layout == "european_decimal" else None
        spec = _make_invoice_spec(rng, seq, layout=layout, force_currency=force_curr)
        fname = f"digital_pdf_{i + 1:03d}.pdf"
        _render_digital_pdf([spec], FILES_DIR / fname)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "pdf_digital",
                "layout": layout,
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [spec["ground_truth"]],
            }
        )
        seq += 1

    # 2. Multi-invoice combined PDFs (5 files, 3 invoices each = 15 logical invoices)
    for i in range(5):
        bundle_specs = []
        for k in range(3):
            bundle_specs.append(
                _make_invoice_spec(rng, seq * 10 + k, layout=layouts[(i + k) % 2])
            )
        fname = f"multi_invoice_{i + 1:02d}.pdf"
        _render_digital_pdf(bundle_specs, FILES_DIR / fname)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "pdf_multi_invoice",
                "layout": "multi_invoice",
                "expect_failure": False,
                "expected_invoice_count": 3,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [s["ground_truth"] for s in bundle_specs],
            }
        )
        seq += 1

    # 3. Scanned PDFs with tilt/noise/blur (20 docs)
    for i in range(20):
        layout = layouts[i % 3]
        spec = _make_invoice_spec(rng, seq, layout=layout)
        fname = f"scanned_pdf_{i + 1:03d}.pdf"
        _render_scanned_pdf(spec, rng, FILES_DIR / fname)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "pdf_scanned",
                "layout": layout,
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [spec["ground_truth"]],
            }
        )
        seq += 1

    # 4. JPG images (15 docs, half degraded)
    for i in range(15):
        layout = layouts[i % 3]
        spec = _make_invoice_spec(rng, seq, layout=layout)
        fname = f"invoice_jpg_{i + 1:03d}.jpg"
        _render_invoice_pil(spec, rng, degrade=(i % 2 == 1)).save(FILES_DIR / fname, format="JPEG", quality=86)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "jpg",
                "layout": layout,
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [spec["ground_truth"]],
            }
        )
        seq += 1

    # 5. PNG images (15 docs, half degraded)
    for i in range(15):
        layout = layouts[i % 3]
        spec = _make_invoice_spec(rng, seq, layout=layout)
        fname = f"invoice_png_{i + 1:03d}.png"
        _render_invoice_pil(spec, rng, degrade=(i % 2 == 1)).save(FILES_DIR / fname, format="PNG")
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "png",
                "layout": layout,
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [spec["ground_truth"]],
            }
        )
        seq += 1

    # 6. Multi-frame TIFFs (10 files, 2 invoices/frames each)
    for i in range(10):
        sp1 = _make_invoice_spec(rng, seq * 10 + 1, layout="clean_corporate")
        sp2 = _make_invoice_spec(rng, seq * 10 + 2, layout="modern_minimal")
        im1 = _render_invoice_pil(sp1, rng, degrade=(i % 2 == 1))
        im2 = _render_invoice_pil(sp2, rng, degrade=False)
        fname = f"multiframe_{i + 1:02d}.tiff"
        im1.save(FILES_DIR / fname, format="TIFF", save_all=True, append_images=[im2])
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "tiff_multiframe",
                "layout": "multiframe",
                "expect_failure": False,
                "expected_invoice_count": 2,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [sp1["ground_truth"], sp2["ground_truth"]],
            }
        )
        seq += 1

    # 7. Multi-sheet XLSX (15 files, 2 invoices each across 2 sheets)
    for i in range(15):
        sp1 = _make_invoice_spec(rng, seq * 10 + 1)
        sp2 = _make_invoice_spec(rng, seq * 10 + 2)
        fname = f"workbook_{i + 1:02d}.xlsx"
        _write_xlsx([sp1, sp2], FILES_DIR / fname, grouped_lines=(i % 2 == 0))
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "xlsx",
                "layout": "multisheet",
                "expect_failure": False,
                "expected_invoice_count": 2,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [sp1["ground_truth"], sp2["ground_truth"]],
            }
        )
        seq += 1

    # 8. Legacy XLS (10 files)
    for i in range(10):
        sp = _make_invoice_spec(rng, seq)
        fname = f"legacy_{i + 1:02d}.xls"
        _write_xls(sp, FILES_DIR / fname)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "xls",
                "layout": "single_sheet",
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [sp["ground_truth"]],
            }
        )
        seq += 1

    # 9. CSV (15 files, mixed comma/semicolon and UTF-8 BOM)
    for i in range(15):
        sp = _make_invoice_spec(rng, seq)
        fname = f"feed_{i + 1:02d}.csv"
        _write_csv(sp, FILES_DIR / fname, delimiter=";" if i % 2 == 1 else ",", bom=(i % 3 == 0))
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "csv",
                "layout": "grouped_csv",
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [sp["ground_truth"]],
            }
        )
        seq += 1

    # 10. Deliberately broken / validation-trap documents (15 docs)
    # 5 math mismatches
    for i in range(5):
        sp = _make_invoice_spec(rng, seq, layout="clean_corporate", math_error=True)
        fname = f"trap_math_{i + 1:02d}.pdf"
        _render_digital_pdf([sp], FILES_DIR / fname)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "validation_trap",
                "trap_type": "math_mismatch",
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": ["TOTAL_MATH_MISMATCH"],
                "expected_needs_review": True,
                "invoices": [sp["ground_truth"]],
            }
        )
        seq += 1

    # 4 missing required fields
    for i in range(4):
        mf = "invoice_number" if i % 2 == 0 else "total"
        sp = _make_invoice_spec(rng, seq, layout="modern_minimal", missing_field=mf)
        fname = f"trap_missing_{i + 1:02d}.pdf"
        _render_digital_pdf([sp], FILES_DIR / fname)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "validation_trap",
                "trap_type": f"missing_{mf}",
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": ["MISSING_REQUIRED_FIELD"],
                "expected_needs_review": True,
                "invoices": [sp["ground_truth"]],
            }
        )
        seq += 1

    # 3 exact duplicates (reuse supplier + invoice_number from docs[0..2])
    for i in range(3):
        orig = docs[i]["invoices"][0]
        sp = _make_invoice_spec(
            rng,
            seq,
            layout="modern_minimal",
            override_supplier=orig["supplier_name"],
            override_inv_no=orig["invoice_number"],
            override_date=date.fromisoformat(orig["invoice_date"]),
            override_lines=orig["line_items"],
            force_currency=(orig["currency"], "$", False),
        )
        fname = f"trap_dup_exact_{i + 1:02d}.pdf"
        _render_digital_pdf([sp], FILES_DIR / fname)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "validation_trap",
                "trap_type": "duplicate_exact",
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": ["DUPLICATE_INVOICE_EXACT"],
                "expected_needs_review": True,
                "invoices": [sp["ground_truth"]],
            }
        )
        seq += 1

    # 3 fuzzy duplicates (different invoice_number, same supplier + exact total + date +1 day)
    for i in range(3):
        orig = docs[3 + i]["invoices"][0]
        # Reproduce exact subtotal/tax/total by copying original values
        orig_copy = dict(orig)
        orig_copy["invoice_number"] = f"INV-FUZZY-{900 + i}"
        orig_copy["invoice_date"] = (date.fromisoformat(orig["invoice_date"]) + timedelta(days=1)).isoformat()
        sp = {
            "layout": "clean_corporate",
            "currency_symbol": "$",
            "ground_truth": orig_copy,
            "expected_flags": ["DUPLICATE_INVOICE_FUZZY"],
            "expected_needs_review": True,
        }
        fname = f"trap_dup_fuzzy_{i + 1:02d}.pdf"
        _render_digital_pdf([sp], FILES_DIR / fname)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "validation_trap",
                "trap_type": "duplicate_fuzzy",
                "expect_failure": False,
                "expected_invoice_count": 1,
                "expected_flags": ["DUPLICATE_INVOICE_FUZZY"],
                "expected_needs_review": True,
                "invoices": [orig_copy],
            }
        )
        seq += 1

    # 11. Corrupt / failure-scenario files (10 files)
    failure_specs: list[tuple[str, bytes, str]] = [
        ("corrupt_01.pdf", b"%PDF-1.7\ncorrupted-stream-bytes%%EOF", "corrupt_pdf"),
        ("corrupt_02.pdf", b"%PDF-1.4\n1 0 obj << /Broken >> endobj", "corrupt_pdf"),
        ("empty_01.pdf", b"", "empty_file"),
        ("empty_02.csv", b"", "empty_file"),
        ("wrong_ext_01.pdf", b"\x00\x01\x02\x03not_a_pdf_binary_blob", "wrong_extension"),
        ("wrong_ext_02.xlsx", b"\x00\xff\xfe\xfdnot_an_xlsx_file", "wrong_extension"),
        ("corrupt_03.jpg", b"\xff\xd8\xff\xe0\x00\x10JFIFtruncated", "corrupt_jpg"),
        ("corrupt_04.xlsx", b"PK\x03\x04not_a_valid_zip_archive", "corrupt_xlsx"),
    ]
    # Add 2 password-protected PDFs
    for k in range(2):
        tmp_buf = io.BytesIO()
        c = canvas.Canvas(tmp_buf, pagesize=letter)
        c.drawString(50, 720, f"Encrypted Invoice #{k + 1}")
        c.save()
        reader = pypdf.PdfReader(io.BytesIO(tmp_buf.getvalue()))
        writer = pypdf.PdfWriter()
        writer.append(reader)
        writer.encrypt("locked-pass")
        enc_buf = io.BytesIO()
        writer.write(enc_buf)
        failure_specs.append((f"encrypted_{k + 1:02d}.pdf", enc_buf.getvalue(), "encrypted_pdf"))

    for fname, raw, kind in failure_specs:
        (FILES_DIR / fname).write_bytes(raw)
        docs.append(
            {
                "id": f"doc_{seq:03d}",
                "relative_path": f"files/{fname}",
                "format": "corrupt_or_invalid",
                "failure_kind": kind,
                "expect_failure": True,
                "expected_invoice_count": 0,
                "expected_flags": [],
                "expected_needs_review": False,
                "invoices": [],
            }
        )
        seq += 1

    # 12. Real-world CC-BY-4.0 SROIE scanned receipts (15 docs)
    sroie_docs = _fetch_sroie_subset(15) if include_sroie else []
    docs.extend(sroie_docs)

    manifest = {
        "seed": seed,
        "total_documents": len(docs),
        "synthetic_documents": len(docs) - len(sroie_docs),
        "real_world_sroie_documents": len(sroie_docs),
        "documents": docs,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(
        f"[eval] Generated {len(docs)} labelled documents "
        f"({manifest['synthetic_documents']} synthetic + {manifest['real_world_sroie_documents']} real SROIE) "
        f"-> {MANIFEST_PATH}"
    )
    return manifest


if __name__ == "__main__":
    generate_all()
