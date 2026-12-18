# Practice Desk

Practice Desk is a local document review prototype for accounting practices. Upload synthetic invoices, scans, and agreements to isolated client workspaces, inspect the extracted data, and ask questions with citations to the original pages. The app uses FastAPI, SQLite, a plain JavaScript UI, PyMuPDF, Pillow, and Tesseract. It does not use an LLM, send documents to external services, require an API key, or make financial, tax, or legal decisions.

## Run locally

Use Python 3.11 or 3.12. Run the following from the extracted project directory.

1. Install Tesseract with English language data:

   | OS | Setup |
   | --- | --- |
   | Windows | Install a Windows Tesseract distribution with English data and add its installation directory to PATH, or set `TESSERACT_CMD` in `.env` (for example, `TESSERACT_CMD="C:/Program Files/Tesseract-OCR/tesseract.exe"`). |
   | macOS | With Homebrew: `brew install tesseract`. |
   | Ubuntu/Debian | `sudo apt install tesseract-ocr tesseract-ocr-eng`. |

   Confirm with `tesseract --version` and `tesseract --list-langs`; use the full executable path for these commands if not on PATH. Check that the language list includes `eng`.

2. Create a virtual environment, install the Python dependencies, and copy the example config.

   **macOS/Linux**

   ```sh
   python3 -m venv .venv
   source .venv/bin/activate
   python -m pip install -r requirements.txt
   cp .env.example .env
   ```

   **Windows PowerShell** (activation is not required):

   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   Copy-Item .env.example .env
   ```

3. Generate a private session secret with `python -c "import secrets; print(secrets.token_urlsafe(48))"`; on Windows use `\.venv\Scripts\python.exe` instead of `python`. Set the output as `SESSION_SECRET` in `.env`. Leave `SESSION_COOKIE_SECURE=false` for local HTTP only. To enable the optional sample accounts, set `DEMO_PASSWORD` to a separate local password (12–72 UTF-8 bytes); otherwise create an account in the UI.
4. Start the app:

   ```sh
   python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --env-file .env
   ```

   On Windows replace `python` with `\.venv\Scripts\python.exe`. Open [Practice Desk](http://127.0.0.1:8000/), [health](http://127.0.0.1:8000/health), or [API docs](http://127.0.0.1:8000/docs). Use one Uvicorn worker. For development, `--reload` is optional; interrupted work resumes within its attempt budget.

The database and originals are stored at `DATABASE_PATH` and `UPLOAD_DIR`; by default these are `./practice_desk.db` and `./storage/uploads`. Keep them private and outside any public static directory. Shut down before moving or clearing both together. The app handles blank databases and adds job columns to the prototype schema; use a fresh database for the demo and re-upload fixtures processed by older parsers. Do not share the runtime database, uploads, or `.env`.

## Walk through the demo

- **Create your own practice:** Sign up, create a client workspace, and select it. To grant access, first have the other person create their own account, then enter their email in **Assign to workspace**. Accountant assignments can span clients; a client user is restricted to one workspace in the assigned firm. Signup by itself grants no existing tenant access.
- **Optional pre-seeded local accounts:** `owner@practice.demo` owns Juniper Transit, Meridian Venue Works, and Cedar Fulfilment. `accountant@practice.demo` is assigned to those three. `owner@other.demo` owns the separate Independent Practice. The same value you chose for `DEMO_PASSWORD` applies only to these loopback-only demo logins; never configure it on a shared instance.
- **Extract:** Use the files under `fixtures/UBI_SDE_Dense_Demo_Fixtures/`. Match the folders to their named workspaces. Select up to 10 files per batch. Each file is limited to 20 MB by default, each PDF to 50 pages, each image to 24 megapixels, and each workspace to 50 distinct PDFs, including failed PDFs. Status and attempts update while a job is active. Click **Inspect** to see pages, invoice rows, warnings, or GST data and to open the original or JSON. Re-upload the same bytes to see a duplicate acknowledgment.
- **Compare answers:** Upload the steel invoices to Juniper and Meridian. Ask “Who supplied our steel?” in each. Add the Meridian manufacturer registration and ask “Who supplied our steel, who manufactured it, and what GSTIN belongs to the manufacturer?” The bill and registration are cited separately when their names match. A credit note links only to a unique Ready invoice with both the referenced ID and seller GSTIN.
- **Find a buried clause:** Upload the Cedar agreement and notice. Ask “What is the claim deadline for a delayed temperature-controlled shipment?” Open the page 13 citation. The agreement's specific 14-calendar-day rule overrides the standard 30-day rule; the notice does not state a different deadline. Run the question twice to see a cache hit; choose a specific Ready document to search a narrower scope. Ask “Where is the moon base?” to see the no-answer behavior.
- **Recover:** Upload the intentionally corrupted PDF from `04_OCR_And_Recovery` and confirm it fails without removing earlier evidence. It will not become valid by retrying. The automated evaluation simulates an indexing failure that does recover.

The API uses the signed session cookie returned by `POST /api/signup` or `POST /api/login`. Send `X-Practice-Desk: 1` on all modifying API requests, including signup, login, uploads, and search. For scripts, use a session-aware client or a private cookie jar; do not put passwords in shell history. See the [API contract](LLD/api-contracts.md) for multipart names, request shapes, and statuses.

## Tests and troubleshooting

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The suite uses disposable databases, test-only accounts, and synthetic fixtures. The real OCR test skips without a working Tesseract executable. If your executable is not on PATH, set `TESSERACT_CMD` in your shell before running tests (pytest does not load `.env`); the other integration tests are in-process. See the [evaluation](EVALUATION.md) for inputs and observed results.

- **Startup fails:** Set a random `SESSION_SECRET` of at least 32 characters and start with `--env-file .env`. Make sure the database parent and uploads path are writable. If you see “address already in use,” choose another port and use it consistently.
- **Sign-in does not stick on local HTTP:** Set `SESSION_COOKIE_SECURE=false`, restart, and use one hostname consistently. Demo passwords only work from loopback. If you changed the session secret, sign in again.
- **OCR is missing or slow:** Check the executable and `eng` language data. OCR runs only on scanned pages or meaningful image regions, tests a small set of orientations, and has a timeout per attempt. Review uncertain and handwritten text against the original; OCR confidence is not a guarantee of accuracy. If OCR was missing, fix the setup and retry before the attempt cap.
- **Upload or indexing stays queued:** Check the status, stage, and attempt count. Transient extraction/indexing errors get bounded backoff. Restart the single service process to recover interrupted jobs. Preserve both the database and uploads.

## Deploy it yourself

No public service or repository is included. For an approved, synthetic-data-only review instance, run one Uvicorn worker behind an HTTPS reverse proxy with persistent private storage for SQLite and uploads. Install the runtime and OCR dependencies, inject `SESSION_SECRET` via an approved secret manager, leave `DEMO_PASSWORD` unset, set `SESSION_COOKIE_SECURE=true`, and use an explicit trusted-proxy configuration. Apply request body/rate limits and availability monitoring at the proxy. Grant temporary accounts through the approved review process and never expose production or real customer documents. This prototype lacks account email verification, password reset, or server-side revocation of an already copied cookie, and is not intended for production. See [HLD](HLD/architecture.md) for a production design.

New Python dependencies: bcrypt (Apache-2.0), itsdangerous (BSD-3-Clause), httpx (BSD-3-Clause, test only), and pytest (MIT, test only). The supplied baseline already uses PyMuPDF, whose installed package declares AGPL-3.0 and which offers commercial licensing. No third-party package is bundled here; get licensing approval or use an approved replacement before shared deployment or redistribution involving PyMuPDF. Real accounting documents, user identity data, and new dependencies need Architecture & Standards/Compliance review before organizational use.
