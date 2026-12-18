from __future__ import annotations
import hashlib, json, os, re, sqlite3, threading, uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import time
from typing import Literal

import fitz
from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from PIL import Image
import pytesseract
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .auth import (SESSION_COOKIE, Credentials, Signup, password_hash, session_signer,
                   session_user, start_session, verify_password)
from .retrieval import METHOD, rank
from .search_cache import SearchCache

# Optional explicit Windows path; otherwise pytesseract uses the system PATH.
_TESSERACT_CMD = os.getenv("TESSERACT_CMD")
if _TESSERACT_CMD:
    pytesseract.pytesseract.tesseract_cmd = _TESSERACT_CMD

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.getenv("DATABASE_PATH", ROOT / "practice_desk.db"))
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", ROOT / "storage" / "uploads"))
MAX_BYTES = int(os.getenv("MAX_UPLOAD_MB", "20")) * 1024 * 1024
MAX_BATCH_FILES = 10
MAX_WORKSPACE_PDFS = 50
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 2
JOB_WAKE = threading.Event()
QUERY_CACHE = SearchCache()


@asynccontextmanager
async def lifespan(app):
    session_signer()
    init_db()
    recover_jobs()
    stop = threading.Event()
    thread = threading.Thread(target=job_loop, args=(stop,), name="practice-desk-worker", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        JOB_WAKE.set()
        await run_in_threadpool(thread.join, 5)

app = FastAPI(title="Practice Desk API", version="0.1.0",
              description="Multi-tenant document intelligence prototype.", lifespan=lifespan)


@app.middleware("http")
async def protect_requests(request: Request, call_next):
    if (request.url.path.startswith("/api/") and request.method not in {"GET", "HEAD", "OPTIONS"}
            and request.headers.get("X-Practice-Desk") != "1"):
        return JSONResponse({"detail": "Send X-Practice-Desk: 1 on modifying requests."}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    if request.url.path == "/":
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(request, error):
    return JSONResponse({"detail": "Invalid request data."}, status_code=422)

def now():
    return datetime.now(timezone.utc).isoformat()

@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        with con:
            yield con
    finally:
        con.close()

def init_db():
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS firms(id TEXT PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS passwords(user_id TEXT PRIMARY KEY, hash BLOB NOT NULL,
          FOREIGN KEY(user_id) REFERENCES users(id));
        CREATE TABLE IF NOT EXISTS memberships(user_id TEXT, firm_id TEXT, role TEXT,
          PRIMARY KEY(user_id,firm_id), FOREIGN KEY(user_id) REFERENCES users(id), FOREIGN KEY(firm_id) REFERENCES firms(id));
        CREATE TABLE IF NOT EXISTS clients(id TEXT PRIMARY KEY, firm_id TEXT NOT NULL, name TEXT NOT NULL,
          FOREIGN KEY(firm_id) REFERENCES firms(id));
        CREATE TABLE IF NOT EXISTS assignments(user_id TEXT, client_id TEXT, role TEXT DEFAULT 'accountant',
          PRIMARY KEY(user_id,client_id), FOREIGN KEY(user_id) REFERENCES users(id), FOREIGN KEY(client_id) REFERENCES clients(id));
        CREATE TABLE IF NOT EXISTS documents(
          id TEXT PRIMARY KEY, firm_id TEXT NOT NULL, client_id TEXT NOT NULL, filename TEXT NOT NULL,
          sha256 TEXT NOT NULL, storage_path TEXT NOT NULL, status TEXT NOT NULL,
          stage TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL DEFAULT 0,
          UNIQUE(client_id,sha256),
          FOREIGN KEY(firm_id) REFERENCES firms(id), FOREIGN KEY(client_id) REFERENCES clients(id));
        CREATE TABLE IF NOT EXISTS pages(
          id INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT NOT NULL, page_number INTEGER NOT NULL,
          text TEXT NOT NULL, extraction_method TEXT NOT NULL, FOREIGN KEY(document_id) REFERENCES documents(id));
        CREATE TABLE IF NOT EXISTS chunks(
          id INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT NOT NULL, page_number INTEGER NOT NULL,
          text TEXT NOT NULL, FOREIGN KEY(document_id) REFERENCES documents(id));
        CREATE TABLE IF NOT EXISTS chats(
          id INTEGER PRIMARY KEY AUTOINCREMENT, firm_id TEXT NOT NULL, client_id TEXT NOT NULL,
          user_id TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS invoice_data(
          document_id TEXT PRIMARY KEY, data_json TEXT NOT NULL,
          FOREIGN KEY(document_id) REFERENCES documents(id));
        CREATE TABLE IF NOT EXISTS index_versions(
          client_id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
          FOREIGN KEY(client_id) REFERENCES clients(id));
        CREATE INDEX IF NOT EXISTS idx_docs_client_status ON documents(client_id,status);
        CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(document_id);
        """)
        columns = {row["name"] for row in c.execute("PRAGMA table_info(documents)")}
        if "attempts" not in columns:
            c.execute("ALTER TABLE documents ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
        if "next_attempt_at" not in columns:
            c.execute("ALTER TABLE documents ADD COLUMN next_attempt_at REAL NOT NULL DEFAULT 0")
        c.execute("CREATE INDEX IF NOT EXISTS idx_pending_jobs ON documents(status,next_attempt_at,created_at)")
        seeds = [
          ("firm_demo","Demo Accounting Practice"),
          ("firm_other","Independent Practice"),
        ]
        c.executemany("INSERT OR IGNORE INTO firms VALUES(?,?)", seeds)
        c.executemany("INSERT OR IGNORE INTO users VALUES(?,?,?)", [
          ("user_owner","owner@practice.demo","Demo Owner"),
          ("user_accountant","accountant@practice.demo","Demo Accountant"),
          ("user_other","owner@other.demo","Other Firm Owner"),
        ])
        c.executemany("INSERT OR IGNORE INTO memberships VALUES(?,?,?)", [
          ("user_owner","firm_demo","owner"),("user_accountant","firm_demo","accountant"),
          ("user_other","firm_other","owner")])
        c.executemany("INSERT OR IGNORE INTO clients VALUES(?,?,?)", [
          ("client_juniper","firm_demo","Juniper Transit"),
          ("client_meridian","firm_demo","Meridian Venue Works"),
          ("client_cedar","firm_demo","Cedar Fulfilment"),
          ("client_other","firm_other","Other Practice Client")])
        c.executemany("INSERT OR IGNORE INTO assignments VALUES(?,?,?)", [
          ("user_owner","client_juniper","accountant"),("user_owner","client_meridian","accountant"),
          ("user_owner","client_cedar","accountant"),("user_accountant","client_juniper","accountant"),
          ("user_accountant","client_meridian","accountant"),("user_accountant","client_cedar","accountant"),
          ("user_other","client_other","accountant")])

def identity(user_id: str):
    with db() as c:
        u=c.execute("SELECT * FROM users WHERE id=?",(user_id,)).fetchone()
    if not u: raise HTTPException(401,"Sign in to continue.")
    return u

def require_client(user_id, client_id):
    with db() as c:
        row=c.execute("""SELECT cl.*, m.role AS firm_role FROM clients cl
          JOIN memberships m ON m.firm_id=cl.firm_id
          JOIN assignments a ON a.client_id=cl.id AND a.user_id=m.user_id
          WHERE cl.id=? AND m.user_id=?""",(client_id,user_id)).fetchone()
    if not row: raise HTTPException(403,"You are not assigned to this client workspace.")
    return row

def _prepare_ocr_variants(image: Image.Image):
    """Normalize scans and prepare a small number of orientation candidates."""
    from PIL import ImageOps, ImageFilter
    im=ImageOps.exif_transpose(image).convert("L")
    w,h=im.size
    scale=max(1.0,min(2.5,1600/max(w,h)))
    if scale>1:
        im=im.resize((int(w*scale),int(h*scale)),Image.Resampling.LANCZOS)
    im=ImageOps.autocontrast(im)
    im=im.filter(ImageFilter.UnsharpMask(radius=1.2,percent=120,threshold=3))
    # Test upright and common sideways rotations. Keep this bounded for worker throughput.
    return [(angle,im.rotate(angle,expand=True)) for angle in (0,90,270)]

def _ocr_candidate(candidate):
    """Return layout-preserving OCR text and mean word confidence."""
    data = pytesseract.image_to_data(
        candidate,
        config="--oem 3 --psm 6",
        output_type=pytesseract.Output.DICT,
        timeout=18,
    )

    grouped = {}
    confidences = []
    for i, raw_word in enumerate(data.get("text", [])):
        word = (raw_word or "").strip()
        try:
            score = float(data.get("conf", [])[i])
        except (TypeError, ValueError, IndexError):
            score = -1

        if not word:
            continue

        # Tesseract supplies page/block/paragraph/line identifiers.
        key = (
            data.get("block_num", [0])[i],
            data.get("par_num", [0])[i],
            data.get("line_num", [0])[i],
        )
        grouped.setdefault(key, []).append((data.get("left", [0])[i], word))
        if score >= 0:
            confidences.append(score)

    lines = []
    for key in sorted(grouped):
        words = [word for _, word in sorted(grouped[key], key=lambda item: item[0])]
        if words:
            lines.append(" ".join(words))

    text = "\n".join(lines).strip()
    confidence = round(sum(confidences) / len(confidences), 1) if confidences else 0.0
    return text, confidence

class TransientProcessingError(Exception):
    pass


class InputFileError(ValueError):
    pass


def _ocr_image(image: Image.Image):
    """OCR with image normalization, bounded orientation detection and confidence reporting."""
    best=None
    try:
        for angle,candidate in _prepare_ocr_variants(image):
            text,confidence=_ocr_candidate(candidate)
            score=(confidence * min(len(text),1200)/1200) if text else 0
            if best is None or score>best[0]:
                best=(score,text,confidence,angle)
        if best and best[2]<48 and best[1]:
            # Try adaptive binarization only when the grayscale result is weak.
            from PIL import ImageOps
            base=_prepare_ocr_variants(image)[0][1]
            threshold=ImageOps.autocontrast(base).point(lambda px:255 if px>175 else 0)
            text,confidence=_ocr_candidate(threshold)
            if confidence>best[2]:
                best=(confidence*min(len(text),1200)/1200,text,confidence,0)
    except pytesseract.pytesseract.TesseractNotFoundError as e:
        raise InputFileError("Tesseract OCR is not available. Install it or set TESSERACT_CMD, then retry.") from e
    except RuntimeError as e:
        raise TransientProcessingError("OCR was unavailable or timed out.") from e
    if not best or not best[1]:
        return "",0.0,""
    return best[1],best[2],f"tesseract_ocr_rot{best[3]}_conf{best[2]}"


def render_page_region(page, clip):
    scale = min(3, (12_000_000 / max(1, clip.width * clip.height)) ** 0.5)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def extract_pdf_page(page):
    text = page.get_text("text").strip()
    if len(text) < 20:
        scanned, confidence, method = _ocr_image(render_page_region(page, page.rect))
        if not scanned:
            return text or "[REVIEW REQUIRED: no readable text extracted]", "tesseract_ocr"
        return (("[LOW OCR CONFIDENCE — REVIEW ORIGINAL]\n" if confidence < 45 else "") + scanned, method)

    blocks = [(fitz.Rect(block[:4]), block[4].strip()) for block in page.get_text("blocks")
              if block[6] == 0 and block[4].strip()]
    regions = []
    for item in page.get_image_info():
        box = fitz.Rect(item["bbox"]) & page.rect
        area = box.get_area()
        if area < page.rect.get_area() * .015 or any((box & b).get_area() > area * .5 for b, _ in blocks):
            continue
        if not any((box & other).get_area() > area * .9 for other in regions):
            regions.append(box)
    if not regions:
        return text, "pymupdf"
    for box in regions[:6]:
        scanned, confidence, _ = _ocr_image(render_page_region(page, box))
        bounds = ", ".join(f"{point:.1f}" for point in box)
        flag = "REVIEW REQUIRED: ambiguous image region" if not scanned or confidence < 65 else "OCR IMAGE REGION"
        blocks.append((box, f"[{flag}; bbox {bounds}; verify the original]\n{scanned}\n[END OCR IMAGE REGION]"))
    if len(regions) > 6:
        blocks.append((page.rect, "[REVIEW REQUIRED: additional regions exceeded the per-page OCR limit]"))
    blocks.sort(key=lambda block: (round(block[0].y0 / 8), block[0].x0))
    return "\n".join(value for _, value in blocks), "pymupdf_and_tesseract_ocr"


def extract_file(path: Path):
    suffix=path.suffix.lower()
    pages=[]
    if suffix == ".pdf":
        try:
            with fitz.open(path) as doc:
                if not doc.is_pdf:
                    raise InputFileError("The uploaded file is not a PDF.")
                if not 1 <= doc.page_count <= 50:
                    raise InputFileError("PDF must contain 1 to 50 pages.")
                for i, page in enumerate(doc, 1):
                    text, method = extract_pdf_page(page)
                    pages.append((i, text, method))
        except (TransientProcessingError, InputFileError):
            raise
        except (RuntimeError, ValueError, OSError) as e:
            raise InputFileError("The PDF is unreadable, encrypted, or damaged.") from e
    elif suffix in (".png",".jpg",".jpeg"):
        try:
            with Image.open(path) as im:
                if im.format != ("PNG" if suffix == ".png" else "JPEG"):
                    raise InputFileError("The image format does not match the file extension.")
                if im.width * im.height > 24_000_000:
                    raise InputFileError("Image exceeds 24 megapixels.")
                txt,confidence,method=_ocr_image(im)
            if not txt.strip(): txt="[REVIEW REQUIRED: OCR returned no readable text]"
            elif confidence<45: txt="[LOW OCR CONFIDENCE — REVIEW ORIGINAL]\n"+txt
            pages.append((1,txt,method or "tesseract_ocr"))
        except (TransientProcessingError, InputFileError):
            raise
        except (RuntimeError, ValueError, OSError, Image.DecompressionBombError) as e:
            raise InputFileError("The image is unreadable, damaged, or too large.") from e
    else:
        raise ValueError("Unsupported file type. Upload PDF, PNG or JPEG.")
    return pages


def split_chunks(text, max_chars=1100):
    # Keep page-local chunks so every citation retains a 1-based page number.
    paras=[p.strip() for p in re.split(r"\n{2,}",text) if p.strip()]
    out=[]; cur=""
    for p in paras:
        if len(cur)+len(p)+1 > max_chars and cur:
            out.append(cur); cur=p
        else: cur=(cur+"\n"+p).strip()
    if cur: out.append(cur)
    if not out and text: out=[text[:max_chars]]
    return out


def money_value(value):
    if value is None: return None
    cleaned = re.sub(r"[^0-9.\-]", "", str(value).replace(",", ""))
    try: return round(float(cleaned), 2)
    except (TypeError, ValueError): return None

def parse_invoice(pages):
    """
    Layout-tolerant invoice parser.
    Supports PyMuPDF's vertically extracted tables and Tesseract's
    horizontally recognized table rows. All extracted values retain page provenance.
    """
    lines_by_page = {
        page_no: [
            re.sub(r"[ \t]+", " ", line).strip()
            for line in text.splitlines()
            if line.strip()
        ]
        for page_no, text, _ in pages
    }
    flat = [(page_no, line) for page_no, lines in lines_by_page.items() for line in lines]

    def clean_value(value):
        value = (value or "").strip(" :|")
        value = re.split(
            r"\s+(?:GSTIN(?: sample)?|Document no\.?|PO\s*/|Branch:|Ack\s*/|"
            r"Supply location:|Delivery note:|Email:|Terms:|Document series:|"
            r"Reverse charge:)\s*:",
            value,
            maxsplit=1,
            flags=re.I,
        )[0]
        return value.strip(" :|")

    def find_value(pattern, group=1, flags=re.I):
        rx = re.compile(pattern, flags)
        for page_no, line in flat:
            match = rx.search(line)
            if match:
                value = clean_value(match.group(group))
                if value:
                    return {"value": value, "source": {"page": page_no, "anchor": line}}
        return {"value": None, "source": None}

    invoice_no = find_value(
        r"(?:Invoice\s*(?:No\.?|Number)?|Document no\.)\s*:\s*([A-Z0-9/-]+)"
    )
    if not invoice_no["value"]:
        invoice_no = find_value(
            r"^\s*([A-Z]{2,}[-/][A-Z0-9-]+)\s*\|\s*\d{1,2}\s+[A-Z]{3}\s+\d{4}"
        )

    date = find_value(r"(?:\|\s*|Date\s*:\s*)(\d{1,2}\s+[A-Z]{3}\s+\d{4})")
    currency = find_value(
        r"\|\s*\d{1,2}\s+[A-Z]{3}\s+\d{4}\s*\|\s*([A-Z]{3})\s*\|"
    )

    vendor = find_value(
        r"(?:Legal name|Supplier(?:\s+name)?)\s*:\s*(.*?)(?=\s*\|\s*|\s+GSTIN(?: sample)?\s*:|$)"
    )
    gstin = find_value(r"GSTIN(?: sample)?\s*:\s*([A-Z0-9]{10,})")

    buyer = {"value": None, "source": None}
    for page_no, line in flat:
        # In OCR output the BUYER heading and its Name field may share one line.
        match = re.search(
            r"BUYER\s*/\s*BILL TO.*?\bName\s*:\s*(.*?)(?=\s+Name\s*:|\s+Accounts ref\s*:|\s+Billing location\s*:|$)",
            line,
            re.I,
        )
        if match:
            value = clean_value(match.group(1))
            if value:
                buyer = {"value": value, "source": {"page": page_no, "anchor": line}}
                break

    if not buyer["value"]:
        for page_no, lines in lines_by_page.items():
            for idx, line in enumerate(lines):
                if re.search(r"BUYER\s*/\s*BILL TO", line, re.I):
                    for candidate in lines[idx:idx + 5]:
                        match = re.search(
                            r"\bName\s*:\s*(.*?)(?=\s+Accounts ref\s*:|$)",
                            candidate,
                            re.I,
                        )
                        if match:
                            value = clean_value(match.group(1))
                            if value:
                                buyer = {"value": value, "source": {"page": page_no, "anchor": candidate}}
                                break
                    if buyer["value"]:
                        break

    manufacturer = find_value(r"Manufacturer\s*:\s*(.*?)(?=\s+GSTIN|$)")

    def labelled_money(pattern):
        rx = re.compile(
            pattern + r"\s*[:|]?\s*(?:INR|₹)?\s*([0-9][0-9,]*\.\d{2})",
            re.I,
        )
        for page_no, line in flat:
            match = rx.search(line)
            if match:
                return {
                    "value": match.group(1),
                    "source": {"page": page_no, "anchor": line},
                }
        # Some PDFs place the amount on the next line after the label.
        label_rx = re.compile(pattern, re.I)
        for page_no, lines in lines_by_page.items():
            for idx, line in enumerate(lines):
                if label_rx.search(line):
                    for candidate in lines[idx + 1:idx + 3]:
                        match = re.fullmatch(r"(?:INR|₹)?\s*([0-9][0-9,]*\.\d{2})", candidate)
                        if match:
                            return {
                                "value": match.group(1),
                                "source": {"page": page_no, "anchor": line + " → " + candidate},
                            }
        return {"value": None, "source": None}

    # Deliberately do not use generic "Total" alone: it can match a line-item amount.
    total = labelled_money(
        r"(?:Amount due as printed|Amount due|Grand total|Invoice total|Total amount|Total payable)"
    )
    net = labelled_money(r"(?:Net taxable value|Taxable value|Page subtotal|Net amount)")
    tax = labelled_money(r"(?:IGST on taxable rows|Total tax|Tax amount)")

    items = []
    sku_re = re.compile(r"^[A-Z]{2,}-\d{3,}$")
    money_re = r"[0-9][0-9,]*\.\d{2}"
    qty_re = r"(?:(\d+(?:\.\d+)?|[-—])\s+)?([A-Za-z]+)"
    tax_re = r"(\d+(?:\.\d+)?)\s*%"
    inferred_quantities = []

    def resolve_quantity(raw_qty, unit, rate, amount):
        """Resolve OCR quantity; infer only when amount/rate proves an exact integer."""
        raw_qty = (raw_qty or "").strip()
        numeric = re.fullmatch(r"\d+(?:\.\d+)?", raw_qty)
        if numeric:
            return float(raw_qty), "ocr"
        if not raw_qty or raw_qty in {"-", "—"}:
            return None, None
        rate_value = money_value(rate)
        amount_value = money_value(amount)
        if rate_value and amount_value is not None:
            quotient = amount_value / rate_value
            nearest = round(quotient)
            if 0 < nearest <= 100000 and abs(amount_value - nearest * rate_value) < 0.011:
                return float(nearest), "derived_from_amount_and_rate"
        return None, None

    def add_item(page_no, sku, desc, hsn, qty, unit, rate, tax_rate, amount, anchor):
        quantity, quantity_source = resolve_quantity(qty, unit, rate, amount)
        item = {
            "sku": sku,
            "description": desc.strip(" |"),
            "hsn": hsn,
            "quantity": quantity,
            "unit": unit,
            "unit_price": money_value(rate),
            "tax_rate": tax_rate + "%" if tax_rate else None,
            "amount": money_value(amount),
            "quantity_source": quantity_source,
            "source": {"document_page": page_no, "anchor": anchor},
        }
        items.append(item)
        if quantity_source == "derived_from_amount_and_rate":
            inferred_quantities.append(sku)

    for page_no, lines in lines_by_page.items():
        # Parse horizontally represented OCR rows. Quantity may be adjacent to EA
        # (e.g. 24EA), or OCR may mistake a digit for a letter (e.g. QEA / SEA).
        for line in lines:
            row_match = re.match(
                rf"^(?P<sku>[A-Z]{{2,}}-\d{{3,}})\s+"
                rf"(?P<desc>.+?)\s+"
                rf"(?P<hsn>\d{{4,8}})\s+"
                rf"(?P<qty>\d+(?:\.\d+)?|[A-Z]|[-—])?\s*(?P<unit>EA|PCS|KG|M|SET)\s+"
                rf"(?P<rate>{money_re}|[-—])\s+"
                rf"(?:(?P<tax>\d+(?:\.\d+)?)\s*%|[-—])\s+"
                rf"(?P<amount>{money_re}|[-—])\s*$",
                line,
                re.I,
            )
            if row_match:
                g = row_match.groupdict()
                add_item(page_no, g["sku"], g["desc"], g["hsn"], g["qty"],
                         g["unit"], g["rate"], g["tax"], g["amount"], line)

        # Parse vertically represented PyMuPDF table rows.
        i = 0
        while i < len(lines):
            if sku_re.match(lines[i]) and i + 6 < len(lines):
                sku, desc, hsn, qty_line, rate_line, tax_line, amount_line = lines[i:i + 7]
                qty_match = re.fullmatch(qty_re, qty_line)
                if (
                    re.fullmatch(r"\d{4,8}", hsn)
                    and qty_match
                    and re.fullmatch(rf"{money_re}|[-—]", rate_line)
                    and re.fullmatch(rf"{tax_re}|[-—]", tax_line)
                    and re.fullmatch(rf"{money_re}|[-—]", amount_line)
                ):
                    anchor = " | ".join(lines[i:i + 7])
                    if not any(x["sku"] == sku and x["source"]["document_page"] == page_no for x in items):
                        tax_match = re.fullmatch(tax_re, tax_line)
                        add_item(page_no, sku, desc, hsn, qty_match.group(1),
                                 qty_match.group(2), rate_line,
                                 tax_match.group(1) if tax_match else None, amount_line, anchor)
                    i += 7
                else:
                    i += 1
            else:
                i += 1

    sum_rows = round(sum(x["amount"] for x in items), 2) if items and all(x["amount"] is not None for x in items) else None
    printed_net = money_value(net["value"])
    warnings = []

    if inferred_quantities:
        warnings.append("Review quantities derived from amount and unit price: " + ", ".join(inferred_quantities) + ".")
    if any(item["quantity"] is None or item["amount"] is None or item["unit_price"] is None for item in items):
        warnings.append("One or more rows contain missing values; verify the original.")
    if not items:
        warnings.append("No line items could be confidently parsed; review the source document.")
    if total["value"] is None:
        warnings.append("Final invoice total was not identified; do not substitute a page subtotal.")
    if sum_rows is not None and printed_net is not None and abs(sum_rows - printed_net) > 0.01:
        warnings.append(
            f"Line-item amounts sum to {sum_rows:.2f}, but printed net taxable value is {printed_net:.2f}."
        )
    if vendor["value"] is None:
        warnings.append("Supplier/vendor name was not confidently identified.")
    if buyer["value"] is None:
        warnings.append("Buyer name was not confidently identified.")

    return {
        "document_type": "invoice" if (items or vendor["value"] or invoice_no["value"]) else "unknown",
        "vendor": vendor,
        "invoice_number": invoice_no,
        "date": date,
        "currency": currency,
        "gstin": gstin,
        "buyer": buyer,
        "manufacturer": manufacturer,
        "line_items": items,
        "totals": {
            "line_items_sum": sum_rows,
            "net_taxable_value": printed_net,
            "tax": money_value(tax["value"]),
            "amount_due": money_value(total["value"]),
            "amount_due_source": total["source"],
            "net_taxable_source": net["source"],
            "tax_source": tax["source"],
        },
        "validation": {
            "line_item_count": len(items),
            "warnings": warnings,
            "status": "review" if warnings else "passed",
        },
        "parser": "heuristic_invoice_parser_v3",
    }


def parse_gst_registration(pages):
    """Extract a synthetic GST registration certificate without treating it as an invoice."""
    flat = [(page_no, line.strip()) for page_no, text, _ in pages
            for line in text.splitlines() if line.strip()]
    full_text = "\n".join(line for _, line in flat)

    def field(pattern):
        rx = re.compile(pattern, re.I)
        for page_no, line in flat:
            match = rx.search(line)
            if match:
                value = match.group(1).strip(" :|")
                return {"value": value, "source": {"page": page_no, "anchor": line}}
        return {"value": None, "source": None}

    legal_name = field(r"Legal name\s*:\s*(.*?)(?=\s+Trade name\s*:|$)")
    trade_name = field(r"Trade name\s*:\s*(.*?)(?=\s+GSTIN(?: sample)?\s*:|$)")
    gstin = field(r"GSTIN(?: sample)?\s*:\s*([A-Z0-9]{10,})")
    status = field(r"Status\s*:\s*(.*?)(?=\s+REGISTRANT PROFILE|$)")
    constitution = field(r"Constitution\s*:\s*(.*?)(?=\s+Effective from\s*:|$)")
    effective_from = field(r"Effective from\s*:\s*(.*?)(?=\s+Main activity\s*:|$)")
    main_activity = field(r"Main activity\s*:\s*(.*?)(?=\s+Premises role|$)")

    premises = []
    premises_rx = re.compile(
        r"\b(Principal|Additional|Closed)\s+"
        r"(ARW-[A-Z0-9]+)\s+"
        r"(.*?)(?=\s+(?:Principal|Additional|Closed)\s+ARW-|"
        r"\s+Classification\b|$)", re.I)
    for page_no, line in flat:
        for match in premises_rx.finditer(line):
            premises.append({
                "role": match.group(1).title(),
                "code": match.group(2),
                "location_activity": match.group(3).strip(" |"),
                "source": {"page": page_no, "anchor": line}
            })

    
    classifications = []

    class_rx = re.compile(
        r"^\s*(7211|7216|7326|9988)\s+(.+?)\s+"
        r"(Manufacture|Secondary finishing|Ancillary service)\s*$",
        re.I
    )

    for page_no, line in flat:
        match = class_rx.match(line)
        if match:
            classifications.append({
                "code": match.group(1),
                "description": match.group(2).strip(),
                "remarks": match.group(3).strip(),
                "source": {
                    "page": page_no,
                    "anchor": line
                }
            })


    warnings = []
    if not legal_name["value"]:
        warnings.append("Legal registrant name was not confidently identified.")
    if not gstin["value"]:
        warnings.append("GSTIN was not confidently identified; review the source scan.")
    if not status["value"]:
        warnings.append("Registration status was not confidently identified.")
    if not premises:
        warnings.append("No premises rows were confidently extracted; review the source.")

    return {
        "document_type": "gst_registration",
        "legal_name": legal_name,
        "trade_name": trade_name,
        "gstin": gstin,
        "registration_status": status,
        "constitution": constitution,
        "effective_from": effective_from,
        "main_activity": main_activity,
        "premises": premises,
        "classifications": classifications,
        "vendor": legal_name,
        "invoice_number": {"value": None, "source": None},
        "date": effective_from,
        "currency": {"value": None, "source": None},
        "buyer": {"value": None, "source": None},
        "manufacturer": {"value": legal_name["value"], "source": legal_name["source"]},
        "line_items": [],
        "totals": {
            "line_items_sum": None, "net_taxable_value": None,
            "tax": None, "amount_due": None,
            "amount_due_source": None, "net_taxable_source": None,
            "tax_source": None
        },
        "validation": {
            "line_item_count": 0,
            "warnings": warnings,
            "status": "review" if warnings else "passed"
        },
        "parser": "heuristic_gst_registration_parser_v1"
    }


def parse_gst_register(pages):
    rows = []
    fields = ("row_number", "section", "period", "counterparty", "gstin", "place_of_supply",
              "invoice_number", "date", "tax_rate", "taxable_amount", "tax_amount", "gross_amount")
    for number, text, _ in pages:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for offset, line in enumerate(lines):
            values = lines[offset:offset + len(fields)]
            if (len(values) != len(fields) or not line.isdigit()
                    or not re.fullmatch(r"[A-Z][A-Z0-9 -]{1,24}", values[1])
                    or not re.fullmatch(r"\d{2}/\d{2}/\d{4}", values[7])
                    or not re.fullmatch(r"\d+(?:\.\d+)?%", values[8])
                    or any(not re.fullmatch(r"-?[\d,]+\.\d{2}", value) for value in values[9:])):
                continue
            row = dict(zip(fields, values))
            row.update(zip(fields[9:], (money_value(value) for value in values[9:])))
            row["row_number"] = int(line)
            row["source"] = {"page": number, "anchor": "\n".join(values)}
            rows.append(row)
    declared = next((int(match.group(1)) for _, text, _ in pages
                     if (match := re.search(r"Records \d+ to \d+ of (\d+)", text, re.I))), None)
    warnings = [] if rows and (declared is None or len(rows) == declared) else [
        "The extracted tax-line count does not match the register. Review missing or ambiguous rows."]
    return {"document_type": "gst_register", "tax_lines": rows, "reported_row_count": declared,
            "validation": {"status": "review" if warnings else "passed", "warnings": warnings}}


def classify_and_parse_document(pages):
    pages = [(number, searchable_text(content), method) for number, content, method in pages]
    text = "\n".join(page_text for _, page_text, _ in pages).lower()
    if "gst section-wise invoice register" in text:
        return parse_gst_register(pages)
    if ("registrant profile" in text and "gstin" in text
            and ("registration record" in text or "registration certificate" in text)):
        return parse_gst_registration(pages)
    structured = parse_invoice(pages)
    if re.search(r"^\s*credit note\b", text, re.M):
        structured["document_type"] = "credit_note"
        reference = {"value": None, "source": None}
        for number, page, _ in pages:
            match = re.search(r"^(?:PO\s*/\s*)?Original invoice(?:\s+(?:no\.?|number))?\s*:\s*([A-Z0-9][A-Z0-9/-]*)",
                              page, re.M | re.I)
            if match:
                reference = {"value": match.group(1), "source": {"page": number, "anchor": match.group(0)}}
                break
        structured["original_invoice_reference"] = reference
    return structured


def searchable_text(text):
    if text.startswith(("[LOW OCR CONFIDENCE", "[REVIEW REQUIRED: no readable", "[REVIEW REQUIRED: OCR returned")):
        return ""
    return re.sub(r"(?ms)^\[REVIEW REQUIRED: ambiguous image region[^\n]*\n.*?^\[END OCR IMAGE REGION\]$",
                  "", text)


def attach_document_sources(value, doc_id):
    if isinstance(value, dict):
        if isinstance(value.get("source"), dict):
            value["source"]["document_id"] = doc_id
        for key, child in value.items():
            if key.endswith("_source") and isinstance(child, dict):
                child["document_id"] = doc_id
            attach_document_sources(child, doc_id)
    elif isinstance(value, list):
        for child in value:
            attach_document_sources(child, doc_id)


def recover_jobs():
    with db() as c:
        c.execute("UPDATE documents SET status='Failed',error=?,updated_at=? WHERE status='Processing' AND attempts>=?",
                  ("Processing was interrupted at the retry limit.", now(), MAX_ATTEMPTS))
        c.execute("""UPDATE documents SET status='Queued',stage='queued',error=NULL,next_attempt_at=0,updated_at=?
                     WHERE status='Processing' AND attempts<?""", (now(), MAX_ATTEMPTS))


def claim_job():
    with db() as c:
        d = c.execute("""SELECT * FROM documents WHERE status='Queued' AND next_attempt_at<=? AND attempts<?
                         ORDER BY next_attempt_at,created_at,id LIMIT 1""", (time(), MAX_ATTEMPTS)).fetchone()
        if d:
            claimed = c.execute("""UPDATE documents SET status='Processing',stage='extraction',error=NULL,
                                   attempts=attempts+1,updated_at=? WHERE id=? AND status='Queued' AND attempts=?
                                   AND next_attempt_at<=?""", (now(), d["id"], d["attempts"], time()))
            if claimed.rowcount:
                return d


def fail_job(document, stage, message, temporary=False):
    attempts = document["attempts"] + 1
    retrying = temporary and attempts < MAX_ATTEMPTS
    due = time() + RETRY_DELAY_SECONDS * 2**(attempts - 1) if retrying else 0
    with db() as c:
        c.execute("""UPDATE documents SET status=?,stage=?,error=?,next_attempt_at=?,updated_at=?
                     WHERE id=?""", ("Queued" if retrying else "Failed", stage,
                                      message, due, now(), document["id"]))


def publish_document(doc_id, pages, structured):
    attach_document_sources(structured, doc_id)
    with db() as c:
        c.execute("DELETE FROM pages WHERE document_id=?", (doc_id,))
        c.execute("DELETE FROM chunks WHERE document_id=?", (doc_id,))
        for page_no, text, method in pages:
            c.execute("INSERT INTO pages(document_id,page_number,text,extraction_method) VALUES(?,?,?,?)",
                      (doc_id,page_no,text,method))
            c.executemany("INSERT INTO chunks(document_id,page_number,text) VALUES(?,?,?)",
                          ((doc_id,page_no,chunk) for chunk in split_chunks(text)))
        c.execute("INSERT OR REPLACE INTO invoice_data(document_id,data_json) VALUES(?,?)",
                  (doc_id,json.dumps(structured)))
        c.execute("UPDATE documents SET status='Ready',stage='complete',error=NULL,updated_at=? WHERE id=?",
                  (now(),doc_id))
        c.execute("""INSERT INTO index_versions(client_id,revision)
                     SELECT client_id,1 FROM documents WHERE id=?
                     ON CONFLICT(client_id) DO UPDATE SET revision=revision+1""", (doc_id,))


def process_document(document):
    doc_id = document["id"]
    try:
        pages = extract_file(Path(document["storage_path"]))
        structured = classify_and_parse_document(pages)
    except TransientProcessingError:
        fail_job(document, "extraction", "OCR was unavailable or timed out.", temporary=True)
        return
    except InputFileError as error:
        fail_job(document, "extraction", str(error))
        return
    except Exception:
        fail_job(document, "extraction", "Unable to read or extract this file. Check its format, page limit and OCR setup.")
        return
    try:
        with db() as c:
            c.execute("UPDATE documents SET stage='indexing',updated_at=? WHERE id=?", (now(),doc_id))
        publish_document(doc_id, pages, structured)
    except sqlite3.OperationalError:
        fail_job(document, "indexing", "The index could not be written.", temporary=True)
    except Exception:
        fail_job(document, "indexing", "Unable to publish the extracted document.")


def job_loop(stop):
    while not stop.is_set():
        try:
            document = claim_job()
            if document:
                process_document(document)
                continue
        except sqlite3.Error:
            pass
        JOB_WAKE.wait(timeout=0.25)
        JOB_WAKE.clear()

@app.get("/", response_class=HTMLResponse)
def home():
    return HTMLResponse((ROOT/"frontend.html").read_text(encoding="utf-8"))


@app.get("/frontend.js", include_in_schema=False)
def javascript():
    return FileResponse(ROOT / "frontend.js", media_type="text/javascript")

@app.get("/health")
def health(): return {"status":"ok","service":"practice-desk"}


@app.post("/api/signup", status_code=201)
def signup(payload: Signup, response: Response):
    name, firm_name = payload.name.strip(), payload.firm_name.strip()
    if not name or not firm_name:
        raise HTTPException(400, "Name and practice name are required.")
    user_id = "user_" + uuid.uuid4().hex
    firm_id = "firm_" + uuid.uuid4().hex
    hashed = password_hash(payload.password)
    with db() as c:
        created = c.execute("INSERT INTO users VALUES(?,?,?) ON CONFLICT(email) DO NOTHING",
                            (user_id, payload.email, name))
        if not created.rowcount:
            raise HTTPException(409, "Unable to create an account with that email.")
        c.execute("INSERT INTO passwords VALUES(?,?)", (user_id, hashed))
        c.execute("INSERT INTO firms VALUES(?,?)", (firm_id, firm_name))
        c.execute("INSERT INTO memberships VALUES(?,?,?)", (user_id, firm_id, "owner"))
    start_session(response, user_id)
    return {"user_id": user_id, "firm_id": firm_id}


@app.post("/api/login")
def login(payload: Credentials, request: Request, response: Response):
    with db() as c:
        row = c.execute("""SELECT u.id, p.hash FROM users u LEFT JOIN passwords p ON p.user_id=u.id
                           WHERE u.email=?""", (payload.email,)).fetchone()
    if row and row["id"] in {"user_owner", "user_accountant", "user_other"}:
        from hmac import compare_digest
        demo_password = os.getenv("DEMO_PASSWORD")
        loopback = request.client and request.client.host in {"127.0.0.1", "::1"}
        if not (loopback and demo_password and compare_digest(payload.password.encode(), demo_password.encode())):
            raise HTTPException(401, "Invalid email or password.")
    elif not verify_password(payload.password, row["hash"] if row else None):
        raise HTTPException(401, "Invalid email or password.")
    start_session(response, row["id"])
    return {"user_id": row["id"]}


@app.post("/api/logout", status_code=204)
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE)


class ClientInput(BaseModel):
    firm_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=100)


class AssignmentInput(BaseModel):
    email: str = Field(min_length=1, max_length=254)
    role: Literal["accountant", "client"] = "accountant"


@app.post("/api/clients/{client_id}/assignments", status_code=201)
def assign_client(client_id: str, payload: AssignmentInput, user_id: str = Depends(session_user)):
    with db() as c:
        client = c.execute("""SELECT cl.firm_id FROM clients cl JOIN memberships m ON m.firm_id=cl.firm_id
                              WHERE cl.id=? AND m.user_id=? AND m.role IN ('owner','admin')""",
                           (client_id, user_id)).fetchone()
        if not client:
            raise HTTPException(403, "Only firm owners or admins can assign clients.")
        target = c.execute("SELECT id FROM users WHERE email=?", (payload.email.strip().lower(),)).fetchone()
        if not target:
            raise HTTPException(404, "No account is available for that assignment.")
        c.execute("INSERT OR IGNORE INTO memberships VALUES(?,?,?)", (target["id"], client["firm_id"], payload.role))
        membership = c.execute("SELECT role FROM memberships WHERE user_id=? AND firm_id=?",
                               (target["id"], client["firm_id"])).fetchone()["role"]
        if membership == "client" or payload.role == "client":
            other = c.execute("""SELECT 1 FROM assignments a JOIN clients cl ON cl.id=a.client_id
                                 WHERE a.user_id=? AND cl.firm_id=? AND cl.id<>?""",
                              (target["id"], client["firm_id"], client_id)).fetchone()
            if other or (membership == "client" and payload.role != "client"):
                raise HTTPException(409, "A client user can only be assigned to one workspace in this firm.")
        c.execute("INSERT OR IGNORE INTO assignments VALUES(?,?,?)", (target["id"], client_id, payload.role))
    return {"client_id": client_id, "assigned": True}


@app.get("/api/me")
def me(x_user_id: str = Depends(session_user)):
    u=identity(x_user_id)
    with db() as c:
        firms=c.execute("SELECT f.id,f.name,m.role FROM firms f JOIN memberships m ON m.firm_id=f.id WHERE m.user_id=?",(u["id"],)).fetchall()
    return {"user":{"id":u["id"],"name":u["name"],"email":u["email"]},"firms":[dict(x) for x in firms]}

@app.get("/api/clients")
def clients(firm_id: str, x_user_id: str = Depends(session_user)):
    identity(x_user_id)
    with db() as c:
        member=c.execute("SELECT 1 FROM memberships WHERE user_id=? AND firm_id=?",(x_user_id,firm_id)).fetchone()
        if not member: raise HTTPException(403,"Not a member of this firm.")
        rows=c.execute("""SELECT cl.id,cl.name FROM clients cl JOIN assignments a ON a.client_id=cl.id
          WHERE cl.firm_id=? AND a.user_id=? ORDER BY cl.name""",(firm_id,x_user_id)).fetchall()
    return {"clients":[dict(r) for r in rows]}

@app.post("/api/clients")
def create_client(payload: ClientInput, x_user_id: str = Depends(session_user)):
    identity(x_user_id)
    firm_id=payload.firm_id; name=payload.name.strip()
    if not name: raise HTTPException(400,"Client name is required.")
    with db() as c:
        m=c.execute("SELECT role FROM memberships WHERE user_id=? AND firm_id=?",(x_user_id,firm_id)).fetchone()
        if not m or m["role"] not in ("owner","admin"): raise HTTPException(403,"Only firm owners/admins can create clients.")
        cid="client_"+uuid.uuid4().hex[:12]
        c.execute("INSERT INTO clients VALUES(?,?,?)",(cid,firm_id,name))
        c.execute("INSERT INTO assignments VALUES(?,?,?)",(x_user_id,cid,"accountant"))
    return {"id":cid,"name":name}

def queue_upload(client, filename, raw):
    client_id = client["id"]
    filename = Path((filename or "").replace("\\", "/")).name
    suffix = Path(filename).suffix.lower()
    if suffix not in (".pdf",".png",".jpg",".jpeg"): raise HTTPException(400,"Only PDF, PNG and JPEG are supported.")
    if len(filename) > 255: raise HTTPException(400, "Filename exceeds 255 characters.")
    if len(raw)>MAX_BYTES: raise HTTPException(413,f"File exceeds {MAX_BYTES//(1024*1024)} MB limit.")
    if not raw: raise HTTPException(400,"Empty file.")
    sha=hashlib.sha256(raw).hexdigest()
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        old=c.execute("SELECT id,status FROM documents WHERE client_id=? AND sha256=?",(client_id,sha)).fetchone()
        if old: return {"document_id":old["id"],"status":old["status"],"duplicate":True}
        if suffix == ".pdf":
            count = c.execute("SELECT COUNT(*) FROM documents WHERE client_id=? AND storage_path LIKE '%.pdf'",
                              (client_id,)).fetchone()[0]
            if count >= MAX_WORKSPACE_PDFS:
                raise HTTPException(409, "This workspace has reached its 50-PDF limit.")
        doc_id="doc_"+uuid.uuid4().hex[:14]
        dest=UPLOAD_DIR/f"{doc_id}{suffix}"
        try:
            dest.write_bytes(raw)
            c.execute("""INSERT INTO documents(id,firm_id,client_id,filename,sha256,storage_path,status,stage,created_at,updated_at)
              VALUES(?,?,?,?,?,?, 'Queued','queued',?,?)""",
              (doc_id,client["firm_id"],client_id,filename,sha,str(dest),now(),now()))
            c.commit()
        except (OSError, sqlite3.Error):
            dest.unlink(missing_ok=True)
            raise HTTPException(503, "Unable to save the upload. Please try again.")
    return {"document_id":doc_id,"status":"Queued","duplicate":False}


async def accept_upload(client, file):
    raw = await file.read(MAX_BYTES + 1)
    result = await run_in_threadpool(queue_upload, client, file.filename, raw)
    if not result["duplicate"]:
        JOB_WAKE.set()
    return result


@app.post("/api/clients/{client_id}/documents")
async def upload(client_id: str, file: UploadFile = File(...),
                 x_user_id: str = Depends(session_user)):
    return await accept_upload(require_client(x_user_id, client_id), file)


@app.post("/api/clients/{client_id}/documents/batch")
async def upload_batch(client_id: str, files: list[UploadFile] = File(...),
                       x_user_id: str = Depends(session_user)):
    client = require_client(x_user_id, client_id)
    if not 1 <= len(files) <= MAX_BATCH_FILES:
        raise HTTPException(400, "Upload 1 to 10 files per batch.")
    results = []
    for file in files:
        try:
            result = await accept_upload(client, file)
        except HTTPException as error:
            result = {"status": "Rejected", "status_code": error.status_code, "error": error.detail}
        results.append({"filename": file.filename, **result})
    return {"results": results}

@app.get("/api/clients/{client_id}/documents")
def list_documents(client_id: str, x_user_id: str = Depends(session_user)):
    require_client(x_user_id,client_id)
    with db() as c:
        rows=c.execute("""SELECT id,filename,status,stage,error,attempts,next_attempt_at,created_at,updated_at FROM documents
          WHERE client_id=? ORDER BY created_at DESC""",(client_id,)).fetchall()
    return {"documents":[dict(r) for r in rows]}

@app.post("/api/documents/{doc_id}/retry")
def retry(doc_id: str, x_user_id: str = Depends(session_user)):
    identity(x_user_id)
    with db() as c:
        d=c.execute("SELECT * FROM documents WHERE id=?",(doc_id,)).fetchone()
    if not d: raise HTTPException(404,"Document not found.")
    require_client(x_user_id,d["client_id"])
    with db() as c:
        updated = c.execute("""UPDATE documents SET status='Queued',stage='queued',error=NULL,next_attempt_at=?,updated_at=?
                               WHERE id=? AND status='Failed' AND attempts<?""",
                            (time() + RETRY_DELAY_SECONDS * 2**max(0,d["attempts"] - 1), now(), doc_id, MAX_ATTEMPTS))
        if not updated.rowcount:
            raise HTTPException(409,"Only failed documents below the retry limit may be retried.")
    JOB_WAKE.set()
    return {"document_id":doc_id,"status":"Queued"}


@app.get("/api/documents/{doc_id}/invoice")
def document_invoice(doc_id: str, x_user_id: str = Depends(session_user)):
    identity(x_user_id)
    with db() as c:
        d=c.execute("SELECT * FROM documents WHERE id=?",(doc_id,)).fetchone()
        if not d: raise HTTPException(404,"Document not found.")
        require_client(x_user_id,d["client_id"])
        row=c.execute("SELECT data_json FROM invoice_data WHERE document_id=? AND ?='Ready'",
                      (doc_id,d["status"])).fetchone()
    if not row: raise HTTPException(404,"Structured extraction is not available yet.")
    structured = json.loads(row["data_json"])
    attach_document_sources(structured, doc_id)
    if structured.get("document_type") == "credit_note":
        structured["original_invoice_link"] = original_invoice_link(d, structured)
    return {"document_id":doc_id,"filename":d["filename"],"status":d["status"],"invoice":structured}


def original_invoice_link(document, credit):
    reference = credit["original_invoice_reference"]["value"]
    seller = credit["gstin"]["value"]
    if not reference or not seller:
        return None
    with db() as c:
        rows = c.execute("""SELECT d.id, i.data_json FROM documents d JOIN invoice_data i ON i.document_id=d.id
                            WHERE d.firm_id=? AND d.client_id=? AND d.status='Ready' AND d.id<>?""",
                         (document["firm_id"], document["client_id"], document["id"])).fetchall()
    matches = []
    for row in rows:
        value = json.loads(row["data_json"])
        if (value.get("document_type") == "invoice" and value["invoice_number"]["value"] == reference
                and value["gstin"]["value"] == seller):
            page = value["invoice_number"]["source"]["page"]
            matches.append({"document_id": row["id"], "page": page, "url": f"/api/documents/{row['id']}/file#page={page}"})
    return matches[0] if len(matches) == 1 else None

@app.get("/api/documents/{doc_id}/pages")
def document_pages(doc_id: str, x_user_id: str = Depends(session_user)):
    identity(x_user_id)
    with db() as c:
        d=c.execute("SELECT * FROM documents WHERE id=?",(doc_id,)).fetchone()
    if not d: raise HTTPException(404,"Document not found.")
    require_client(x_user_id,d["client_id"])
    with db() as c:
        pages=c.execute("SELECT page_number,text,extraction_method FROM pages WHERE document_id=? ORDER BY page_number",(doc_id,)).fetchall()
    output = []
    for page in pages:
        warnings = [{"document_id": doc_id, "page": page["page_number"], "anchor": line}
                    for line in page["text"].splitlines()
                    if line.startswith(("[REVIEW", "[LOW OCR", "[OCR IMAGE REGION"))]
        output.append({**dict(page), "warnings": warnings})
    return {"document_id":doc_id,"filename":d["filename"],"status":d["status"],"pages":output}

class SearchInput(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    document_id: str | None = Field(default=None, max_length=64)


def search_evidence(connection, firm_id, client_id, question, document_id):
    scope = (firm_id, client_id, document_id, document_id)
    if document_id and not connection.execute(
        "SELECT 1 FROM documents WHERE firm_id=? AND client_id=? AND status='Ready' AND id=?",
        (firm_id, client_id, document_id)
    ).fetchone():
        raise HTTPException(404, "Ready document not available in this workspace.")
    pages = connection.execute("""SELECT d.id,d.filename,p.page_number,p.text FROM pages p JOIN documents d
                              ON d.id=p.document_id WHERE d.firm_id=? AND d.client_id=? AND d.status='Ready'
                              AND (? IS NULL OR d.id=?) ORDER BY d.id,p.page_number""", scope).fetchall()
    rows = connection.execute("""SELECT d.id,d.filename,i.data_json FROM invoice_data i JOIN documents d
                             ON d.id=i.document_id WHERE d.firm_id=? AND d.client_id=? AND d.status='Ready'
                             AND (? IS NULL OR d.id=?) ORDER BY d.id""", scope).fetchall()
    safe_pages = [(doc_id, filename, page, searchable_text(text)) for doc_id, filename, page, text in pages]
    return rank(question, safe_pages, [(doc_id, filename, json.loads(data)) for doc_id, filename, data in rows])


@app.post("/api/clients/{client_id}/search")
def search(client_id: str, payload: SearchInput, x_user_id: str = Depends(session_user)):
    client = require_client(x_user_id,client_id)
    question=payload.question.strip()
    if not question: raise HTTPException(400,"Question is required.")
    with db() as c:
        c.execute("BEGIN")
        version = c.execute("SELECT revision FROM index_versions WHERE client_id=?", (client_id,)).fetchone()
        revision = version["revision"] if version else 0
        key = (client["firm_id"], client_id, payload.document_id, revision, METHOD,
               " ".join(question.casefold().split()))
        result = QUERY_CACHE.get(key)
        status = "hit" if result is not None else "miss"
        if result is None:
            result = search_evidence(c, client["firm_id"], client_id, question, payload.document_id)
            QUERY_CACHE.put(key, result)
    with db() as c:
        c.execute("INSERT INTO chats(firm_id,client_id,user_id,question,answer,created_at) VALUES(?,?,?,?,?,?)",
                  (client["firm_id"],client_id,x_user_id,question,result["answer"],now()))
    return {**result, "cache": status}

@app.get("/api/clients/{client_id}/chat-history")
def chat_history(client_id: str, x_user_id: str = Depends(session_user)):
    require_client(x_user_id,client_id)
    with db() as c:
        rows=c.execute("SELECT question,answer,created_at FROM chats WHERE client_id=? AND user_id=? ORDER BY id DESC LIMIT 30",(client_id,x_user_id)).fetchall()
    return {"messages":[dict(r) for r in rows]}

@app.get("/api/documents/{doc_id}/file")
def original_file(doc_id: str, x_user_id: str = Depends(session_user)):
    identity(x_user_id)
    with db() as c: d=c.execute("SELECT * FROM documents WHERE id=?",(doc_id,)).fetchone()
    if not d: raise HTTPException(404,"Document not found.")
    require_client(x_user_id,d["client_id"])
    path = Path(d["storage_path"])
    if d["status"] != "Ready" or not path.is_file():
        raise HTTPException(404, "Ready original file is not available.")
    media = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
    content_type = media.get(path.suffix)
    if not content_type:
        raise HTTPException(404, "Original file is not available.")
    return FileResponse(path, filename=d["filename"], media_type=content_type, content_disposition_type="inline")