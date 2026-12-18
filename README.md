# Practice Desk

**Live Demo:** https://practice-desk-ubi.onrender.com/  
**GitHub Repository:** https://github.com/Katyayini-Creates/UBI_Project

Practice Desk is a document intelligence and review prototype for accounting practices. It allows accounting teams to upload synthetic invoices, scanned documents, and agreements into isolated client workspaces, inspect extracted information, and ask questions with citations to the original document pages.

The application uses FastAPI, SQLite, a plain JavaScript UI, PyMuPDF, Pillow, and Tesseract OCR.

It does not use an LLM, send documents to external services, require an API key, or make financial, tax, or legal decisions.

---

## Features

- **Document Upload:** Supports PDF, PNG, and JPEG documents.
- **Document Processing:** Extracts text from selectable-text PDFs and scanned documents using OCR.
- **Invoice Extraction:** Extracts invoice information, line items, and relevant GST data.
- **Document Inspection:** Allows users to inspect extracted information, page content, warnings, and original documents.
- **Workspace Isolation:** Organizes documents into firm-specific and client-specific workspaces.
- **Access Control:** Supports owner, accountant, and client-level access restrictions.
- **Document Search:** Enables users to ask questions about uploaded documents.
- **Evidence-Based Answers:** Provides citations and page references to the original documents.
- **No-Answer Handling:** Avoids returning unsupported answers when relevant evidence is unavailable.
- **Background Processing:** Processes uploaded documents asynchronously with status tracking and bounded retries.
- **Duplicate Detection:** Recognizes duplicate uploads.
- **Caching:** Reuses eligible search results and invalidates stale evidence when relevant documents change.

---

## Live Demo

The application is deployed on Render and can be accessed here:

**[Open Practice Desk](https://practice-desk-ubi.onrender.com/)**

Health-check endpoint:

https://practice-desk-ubi.onrender.com/health

The live application is intended for demonstration and evaluation using synthetic documents.

Create an account through the application to explore the available features. For workspace-level testing, create separate accounts and assign access through the workspace interface.

**Important:** The deployed instance uses Render's free tier. Its local filesystem is ephemeral, so SQLite data and uploaded documents may not persist across restarts, redeployments, or service changes. Use synthetic data only and re-upload demo fixtures when necessary.

---

## Run Locally

Use Python 3.11 or 3.12. Run the following commands from the extracted project directory.

### 1. Install Tesseract OCR

Install Tesseract with English language data.

| Operating System | Setup |
|---|---|
| Windows | Install a Windows Tesseract distribution with English data and add its installation directory to PATH, or set `TESSERACT_CMD` in `.env`. |
| macOS | Run `brew install tesseract`. |
| Ubuntu/Debian | Run `sudo apt install tesseract-ocr tesseract-ocr-eng`. |

Confirm the installation:

```bash
tesseract --version
tesseract --list-langs
```

Ensure that the language list includes `eng`.

### 2. Create a virtual environment and install dependencies

**macOS/Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

**Windows PowerShell**

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

### 3. Configure environment variables

Generate a private session secret:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

On Windows, use `.\.venv\Scripts\python.exe` instead of `python`.

Set the generated value as `SESSION_SECRET` in `.env`.

For local HTTP development, use:

```env
SESSION_COOKIE_SECURE=false
```

To enable optional sample accounts, set `DEMO_PASSWORD` to a separate local password (12–72 UTF-8 bytes). Otherwise, create an account through the UI.

Never commit `.env` or share actual secrets.

### 4. Start the application

```bash
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --env-file .env
```

On Windows, replace `python` with `.\.venv\Scripts\python.exe`.

Open the following URLs:

- Application: http://127.0.0.1:8000/
- Health check: http://127.0.0.1:8000/health
- API documentation: http://127.0.0.1:8000/docs

Use one Uvicorn worker. For development, `--reload` is optional.

### Local Data Storage

The database and original documents are stored at `DATABASE_PATH` and `UPLOAD_DIR`.

By default:

- Database: `./practice_desk.db`
- Uploads: `./storage/uploads`

Keep these directories private and outside any public static directory. Shut down the application before moving or clearing them together.

The application handles blank databases and adds job columns to the prototype schema. Use a fresh database for the demo and re-upload fixtures processed by older parsers.

Do not share the runtime database, uploaded documents, or `.env`.

---

## Walk Through the Demo

### Create Your Own Practice

Sign up, create a client workspace, and select it.

To grant access, first have the other person create their own account, then enter their email in **Assign to workspace**.

Accountant assignments can span clients, while a client user is restricted to one workspace in the assigned firm. Signup by itself does not grant access to an existing tenant.

### Optional Pre-seeded Local Accounts

The following accounts are available for local demonstrations when `DEMO_PASSWORD` is configured:

| Account | Access |
|---|---|
| `owner@practice.demo` | Owns Juniper Transit, Meridian Venue Works, and Cedar Fulfilment |
| `accountant@practice.demo` | Assigned to the three workspaces above |
| `owner@other.demo` | Owns the separate Independent Practice |

The same value configured for `DEMO_PASSWORD` applies only to these loopback-only demo logins. Never configure it on a shared instance.

### Extract Documents

Use the files under:

`fixtures/UBI_SDE_Dense_Demo_Fixtures/`

Match the folders to their named workspaces.

- Select up to 10 files per batch.
- Each file is limited to 20 MB by default.
- Each PDF is limited to 50 pages.
- Each image is limited to 24 megapixels.
- Each workspace supports up to 50 distinct PDFs, including failed PDFs.

Status and attempts update while a job is active.

Click **Inspect** to view pages, invoice rows, warnings, or GST data and open the original document or JSON output.

Re-upload the same bytes to observe duplicate acknowledgment.

### Compare Answers

Upload the steel invoices to Juniper and Meridian.

Ask:

`Who supplied our steel?`

Add the Meridian manufacturer registration and ask:

`Who supplied our steel, who manufactured it, and what GSTIN belongs to the manufacturer?`

The bill and registration are cited separately when their names match.

A credit note links only to a unique Ready invoice with both the referenced ID and seller GSTIN.

### Find a Buried Clause

Upload the Cedar agreement and notice.

Ask:

`What is the claim deadline for a delayed temperature-controlled shipment?`

Open the page 13 citation.

The agreement's specific 14-calendar-day rule overrides the standard 30-day rule; the notice does not state a different deadline.

Run the question twice to observe a cache hit. Choose a specific Ready document to search a narrower scope.

Ask:

`Where is the moon base?`

This demonstrates the no-answer behavior.

### Recover from Failed Processing

Upload the intentionally corrupted PDF from `04_OCR_And_Recovery`.

Confirm that it fails without removing earlier evidence. It will not become valid by retrying.

The automated evaluation also simulates an indexing failure that does recover.

---

## API Usage

The API uses the signed session cookie returned by `POST /api/signup` or `POST /api/login`.

Send the following header on all modifying API requests, including signup, login, uploads, and search:

```http
X-Practice-Desk: 1
```

For scripts, use a session-aware client or a private cookie jar. Do not put passwords in shell history.

Refer to [LLD/API Contracts](LLD/api-contracts.md) for multipart field names, request shapes, and response statuses.

---

## Tests and Evaluation

Install development dependencies:

```bash
python -m pip install -r requirements-dev.txt
```

Run the test suite:

```bash
python -m pytest -q
```

The suite uses disposable databases, test-only accounts, and synthetic fixtures.

The real OCR test skips without a working Tesseract executable. If your executable is not on PATH, set `TESSERACT_CMD` in your shell before running tests because pytest does not load `.env`.

The other integration tests run in-process.

Refer to [EVALUATION.md](EVALUATION.md) for evaluation inputs and observed results.

### Troubleshooting

**Startup fails**

- Set a random `SESSION_SECRET` of at least 32 characters.
- Start with `--env-file .env`.
- Ensure the database parent and uploads path are writable.

**Sign-in does not persist on local HTTP**

- Set `SESSION_COOKIE_SECURE=false`.
- Restart the application.
- Use one hostname consistently.
- Sign in again if the session secret changes.

**OCR is missing or slow**

- Check the Tesseract executable and `eng` language data.
- OCR runs only on scanned pages or meaningful image regions.
- Review uncertain and handwritten text against the original. OCR confidence is not a guarantee of accuracy.

**Upload or indexing stays queued**

- Check the status, stage, and attempt count.
- Transient extraction/indexing errors use bounded backoff.
- Restart the single service process to recover interrupted jobs.
- Preserve both the database and uploads.

---

## Deployment on Render

Practice Desk is deployed as a Docker-based Web Service on Render.

**Live URL:** https://practice-desk-ubi.onrender.com/

### Deployment Configuration

The following configuration is used for the deployed service:

| Setting | Value |
|---|---|
| Hosting Platform | Render |
| Service Type | Web Service |
| Runtime | Docker |
| Plan | Free |
| Root Directory | `practice-desk-completed` |
| Docker Build Context | `.` |
| Dockerfile Path | `Dockerfile` |
| Health Check Path | `/health` |
| Docker Command | Uses the CMD defined in the Dockerfile |

### Docker Configuration

The Dockerfile installs Python dependencies and Tesseract OCR before starting the FastAPI application.

The application starts using:

```dockerfile
CMD ["sh", "-c", "uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-10000}"]
```

Render provides the `PORT` environment variable at runtime.

### Environment Variables

Configure the following environment variables in the Render dashboard:

| Variable | Purpose |
|---|---|
| `SESSION_SECRET` | Secure secret used for session signing. Generate a unique random value. |
| `SESSION_COOKIE_SECURE` | Set to `true` for HTTPS deployment. |

Do not commit actual secret values to GitHub or include them in screenshots or public documentation.

### Deploying Your Own Instance

1. Push the project to a public GitHub repository.
2. Create a new Web Service in Render.
3. Connect the GitHub repository.
4. Select Docker as the runtime.
5. Configure the root directory, Docker build context, and Dockerfile path.
6. Add the required environment variables.
7. Set the health-check path to `/health`.
8. Deploy the service and verify that the application loads successfully.

### Deployment Limitations

The current deployment uses Render's free tier and local SQLite/file storage.

Render's free service filesystem is ephemeral. Therefore, uploaded documents and database records may be lost when the service restarts or is redeployed.

For persistent deployment, configure durable private storage for both the database and uploaded documents, or migrate to an appropriate managed database and object-storage solution.

This project is a functional evaluation prototype and is not intended for production use with real customer documents.

The prototype does not currently provide account email verification, password reset, or server-side revocation of an already copied session cookie.

For the proposed production architecture, refer to [HLD/Architecture](HLD/architecture.md).

---

## Project Documentation

The repository includes architecture, implementation, API, and evaluation documentation.

- [High-Level Design (HLD)](HLD/architecture.md)
- [Low-Level Design (LLD)](LLD/)
- [API Contracts](LLD/api-contracts.md)
- [Evaluation Documentation](EVALUATION.md)

---

## Technology Stack

| Component | Technology |
|---|---|
| Backend | Python, FastAPI |
| Database | SQLite |
| Frontend | HTML, CSS, JavaScript |
| PDF Processing | PyMuPDF |
| Image Processing | Pillow |
| OCR | Tesseract |
| Authentication | Signed sessions, bcrypt |
| Deployment | Docker, Render |
| Testing | Pytest, HTTPX |

---

## Limitations and Scope

Practice Desk is a document review prototype designed for synthetic demonstration and evaluation.

- It does not use an LLM or external document-processing APIs.
- It does not make financial, tax, or legal decisions.
- OCR output, especially handwritten or low-quality scans, must be checked against the original.
- It is not a production-ready accounting platform.
- Real customer or confidential financial documents should not be uploaded to the public demo.

---

## License and Dependencies

Review the individual dependency licenses before redistributing the project or its dependencies.
