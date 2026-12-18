import secrets
import shutil
import sqlite3
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import fitz
import pytest
from fastapi.testclient import TestClient

from backend.app import main

FIXTURES = Path(__file__).parent / "fixtures" / "UBI_SDE_Dense_Demo_Fixtures"
STEEL = FIXTURES / "01_Juniper_Transit" / "01_steel_tax_invoice.pdf"
MERIDIAN = FIXTURES / "02_Meridian_Venue_Works"
CEDAR = FIXTURES / "03_Cedar_Fulfilment"
OCR = FIXTURES / "04_OCR_And_Recovery"
HEADERS = {"X-Practice-Desk": "1"}


@pytest.fixture
def application(monkeypatch, tmp_path):
    monkeypatch.setenv("SESSION_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "test.db")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(main, "UPLOAD_DIR", uploads)
    monkeypatch.setattr(main, "RETRY_DELAY_SECONDS", 0.025)
    monkeypatch.setattr(main, "QUERY_CACHE", main.SearchCache())
    main.session_signer.cache_clear()
    with TestClient(main.app, headers=HEADERS) as server:
        yield server
    main.session_signer.cache_clear()


def signup(client, label):
    email = label.lower() + "@test.invalid"
    payload = {"email": email, "password": secrets.token_urlsafe(18), "name": label, "firm_name": label + " Practice"}
    response = client.post("/api/signup", json=payload)
    assert response.status_code == 201, response.text
    return {**response.json(), "email": email}


def create_client(session, firm, name="Review workspace"):
    response = session.post("/api/clients", json={"firm_id": firm, "name": name})
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.fixture
def workspace(application):
    account = signup(application, "SyntheticOwner")
    return application, account, create_client(application, account["firm_id"])


def submit(session, workspace_id, file, content=None):
    response = session.post(f"/api/clients/{workspace_id}/documents",
                            files={"file": (file.name, file.read_bytes() if content is None else content)})
    assert response.status_code == 200, response.text
    return response.json()


def wait_for(session, workspace_id, doc_id, state):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        reply = session.get(f"/api/clients/{workspace_id}/documents").json()
        match = next((row for row in reply["documents"] if row["id"] == doc_id), None)
        if match and match["status"] == state:
            return match
        sleep(0.04)
    pytest.fail(f"Expected {state}; last state was {match}")


def ask(session, workspace_id, question, doc_id=None, expected=200):
    response = session.post(f"/api/clients/{workspace_id}/search",
                            json={"question": question, "document_id": doc_id})
    assert response.status_code == expected, response.text
    return response.json()


def test_signups_do_not_trust_identity_headers_and_signout_invalidates_browser_cookie(application):
    assert application.get("/api/me", headers={"X-User-ID": "user_owner"}).status_code == 401
    account = signup(application, "IsolatedAccount")
    assert [firm["id"] for firm in application.get("/api/me").json()["firms"]] == [account["firm_id"]]
    assert application.get("/api/clients?firm_id=firm_demo").status_code == 403
    assert application.post("/api/logout", json={}, headers={"X-Practice-Desk": "0"}).status_code == 403
    assert application.post("/api/logout", json={}).status_code == 204
    assert application.get("/api/me").status_code == 401


def test_same_firm_unassigned_and_cross_firm_cannot_access_any_evidence(workspace):
    owner, account, workspace_id = workspace
    peer_workspace = create_client(owner, account["firm_id"], "Assigned workspace")
    doc_id = submit(owner, workspace_id, STEEL)["document_id"]
    wait_for(owner, workspace_id, doc_id, "Ready")
    peer = TestClient(main.app, headers=HEADERS)
    outsider = TestClient(main.app, headers=HEADERS)
    peer_actor = signup(peer, "SameFirmPeer")
    signup(outsider, "OtherFirmOwner")
    response = owner.post(f"/api/clients/{peer_workspace}/assignments",
                          json={"email": peer_actor["email"], "role": "accountant"})
    assert response.status_code == 201
    assert peer.get(f"/api/clients/{peer_workspace}/documents").status_code == 200
    for actor in (peer, outsider):
        for path in (f"/api/clients/{workspace_id}/documents", f"/api/clients/{workspace_id}/chat-history",
                     f"/api/documents/{doc_id}/file", f"/api/documents/{doc_id}/pages",
                     f"/api/documents/{doc_id}/invoice"):
            assert actor.get(path).status_code == 403
        assert actor.post(f"/api/documents/{doc_id}/retry", json={}).status_code == 403
        ask(actor, workspace_id, "steel", expected=403)
        assert actor.post(f"/api/clients/{workspace_id}/documents/batch",
                          files=[("files", ("synthetic.pdf", b"synthetic"))]).status_code == 403
    ask(peer, peer_workspace, "steel", doc_id, expected=404)


def test_batch_dedup_and_pdf_quota(workspace, monkeypatch):
    session, _, workspace_id = workspace
    assert main.MAX_WORKSPACE_PDFS == 50
    monkeypatch.setattr(main, "MAX_WORKSPACE_PDFS", 1)
    content = STEEL.read_bytes()
    reply = session.post(f"/api/clients/{workspace_id}/documents/batch", files=[
        ("files", ("same.pdf", content)), ("files", ("copy.pdf", content)),
        ("files", ("same.pdf", content + b"\n%different bytes")), ("files", ("bad.exe", b"x")),
    ])
    first, duplicate, capped, wrong_type = reply.json()["results"]
    assert first["status"] == "Queued"
    assert duplicate["document_id"] == first["document_id"] and duplicate["duplicate"]
    assert (capped["status_code"], wrong_type["status_code"]) == (409, 400)
    wait_for(session, workspace_id, first["document_id"], "Ready")
    assert len(session.get(f"/api/clients/{workspace_id}/documents").json()["documents"]) == 1


def test_dense_invoice_preserves_rows_totals_and_source(workspace):
    session, _, workspace_id = workspace
    doc_id = submit(session, workspace_id, STEEL)["document_id"]
    wait_for(session, workspace_id, doc_id, "Ready")
    value = session.get(f"/api/documents/{doc_id}/invoice").json()["invoice"]
    assert len(value["line_items"]) == 30
    assert value["totals"]["amount_due"] == 112406.80
    assert value["line_items"][0]["source"]["document_id"] == doc_id
    assert value["line_items"][0]["source"]["document_page"] == 1


def test_invoice_missing_values_and_explicit_zero_stay_distinct():
    parsed = main.parse_invoice([(1, """AB-001 Clamp body 4407 - EA 0.00 0% -
AB-002 Steel brace 4407 0 EA 0.00 0% 0.00
AB-003 Steel mount 4407 QEA 1.00 0% 2.00""", "ocr")])
    missing, zero, inferred = parsed["line_items"]
    assert (missing["quantity"], missing["amount"]) == (None, None)
    assert (zero["quantity"], zero["amount"]) == (0, 0)
    assert inferred["quantity"] == 2 and "AB-003" in " ".join(parsed["validation"]["warnings"])


def test_gst_register_and_credit_note_keep_distinct_source_rows(workspace):
    session, _, workspace_id = workspace
    invoice = submit(session, workspace_id, MERIDIAN / "01_steel_distributor_invoice.pdf")["document_id"]
    credit = submit(session, workspace_id, MERIDIAN / "02_credit_note_with_original_reference.pdf")["document_id"]
    register = submit(session, workspace_id, MERIDIAN / "04_GST_sectionwise_invoice_register.pdf")["document_id"]
    for document in (invoice, credit, register):
        wait_for(session, workspace_id, document, "Ready")
    value = session.get(f"/api/documents/{credit}/invoice").json()["invoice"]
    assert value["original_invoice_link"]["document_id"] == invoice
    rows = session.get(f"/api/documents/{register}/invoice").json()["invoice"]["tax_lines"]
    assert len(rows) == 173
    assert any(row["gross_amount"] < 0 for row in rows)
    assert len({row["invoice_number"] for row in rows}) < len(rows)


def test_clause_cites_specific_and_general_rules_and_filters_one_document(workspace):
    session, _, workspace_id = workspace
    agreement = submit(session, workspace_id, CEDAR / "02_vendor_agreement_24_pages.pdf")["document_id"]
    notice = submit(session, workspace_id, CEDAR / "01_cold_chain_service_notice.pdf")["document_id"]
    for document in (agreement, notice):
        wait_for(session, workspace_id, document, "Ready")
    question = "What is the claim deadline for a delayed temperature-controlled shipment?"
    reply = ask(session, workspace_id, question)
    assert "14 calendar days" in reply["answer"] and "30 calendar days" in reply["answer"]
    assert "notice does not state" in reply["answer"]
    assert reply["results"][0]["page"] == 13
    assert reply["results"][0]["url"].endswith("#page=13")
    original = session.get(reply["results"][0]["url"].split("#")[0])
    assert original.headers["content-type"] == "application/pdf"
    assert original.headers["content-disposition"].startswith("inline")
    assert all(result["document_id"] == agreement for result in ask(session, workspace_id, question, agreement)["results"])
    assert ask(session, workspace_id, "Where is the moon base?")["results"] == []


def test_query_cache_reuses_and_invalidates_after_ready(workspace):
    session, _, workspace_id = workspace
    question = "Who supplied steel?"
    assert ask(session, workspace_id, question)["cache"] == "miss"
    assert ask(session, workspace_id, question.upper())["cache"] == "hit"
    doc_id = submit(session, workspace_id, STEEL)["document_id"]
    wait_for(session, workspace_id, doc_id, "Ready")
    reply = ask(session, workspace_id, question)
    assert reply["cache"] == "miss" and reply["results"]
    assert ask(session, workspace_id, question, doc_id)["cache"] == "miss"


def test_steel_question_changes_with_workspace_without_inventing_registrant(workspace):
    session, account, first_workspace = workspace
    second_workspace = create_client(session, account["firm_id"], "Second practice client")
    first = submit(session, first_workspace, STEEL)["document_id"]
    second = submit(session, second_workspace, MERIDIAN / "01_steel_distributor_invoice.pdf")["document_id"]
    wait_for(session, first_workspace, first, "Ready")
    wait_for(session, second_workspace, second, "Ready")
    question = "Who supplied our steel?"
    one = ask(session, first_workspace, question)
    two = ask(session, second_workspace, question)
    assert one["answer"] != two["answer"] and "Rivetlane Metals Distribution" in two["answer"]
    assert {item["document_id"] for item in one["results"]} == {first}
    assert {item["document_id"] for item in two["results"]} == {second}
    maker = ask(session, second_workspace, "Who manufactured the steel, and what is the manufacturer's GSTIN?")
    assert "Arcbeam Rolling Works" in maker["answer"]
    assert "GSTIN is not established" in maker["answer"]


def test_other_firm_keeps_querying_while_job_is_processing_and_bad_file_isolated(workspace, monkeypatch):
    owner, _, workspace_id = workspace
    ready = submit(owner, workspace_id, STEEL)["document_id"]
    wait_for(owner, workspace_id, ready, "Ready")
    other = TestClient(main.app, headers=HEADERS)
    account = signup(other, "ConcurrentOther")
    other_workspace = create_client(other, account["firm_id"])
    entered, release = Event(), Event()
    original = main.extract_file

    def pause(path):
        entered.set()
        assert release.wait(5)
        return original(path)

    monkeypatch.setattr(main, "extract_file", pause)
    bad = submit(other, other_workspace, OCR / "corrupted_invoice_expected_failure.pdf")["document_id"]
    try:
        assert entered.wait(3)
        wait_for(other, other_workspace, bad, "Processing")
        assert ask(owner, workspace_id, "Who supplied steel?")["results"][0]["document_id"] == ready
        assert ask(other, other_workspace, "Who supplied steel?")["results"] == []
    finally:
        release.set()
    assert wait_for(other, other_workspace, bad, "Failed")["stage"] == "extraction"


def test_transient_index_failure_recovers_without_duplicate_rows(workspace, monkeypatch):
    session, _, workspace_id = workspace
    original = main.publish_document
    attempts = []

    def fail_once(id, pages, value):
        attempts.append(id)
        if len(attempts) == 1:
            with main.db() as connection:
                connection.execute("INSERT INTO pages(document_id,page_number,text,extraction_method) VALUES(?,1,?,?)",
                                   (id, "stale partial text", "synthetic"))
            raise sqlite3.OperationalError("synthetic failure")
        return original(id, pages, value)

    monkeypatch.setattr(main, "publish_document", fail_once)
    doc_id = submit(session, workspace_id, STEEL)["document_id"]
    state = wait_for(session, workspace_id, doc_id, "Ready")
    assert state["attempts"] == 2
    pages = session.get(f"/api/documents/{doc_id}/pages").json()["pages"]
    with fitz.open(STEEL) as source:
        assert [page["page_number"] for page in pages] == list(range(1, len(source) + 1))
    assert all(page["text"] != "stale partial text" for page in pages)


def test_recovery_does_not_reset_attempt_limit(workspace, monkeypatch):
    session, _, workspace_id = workspace
    monkeypatch.setattr(main, "claim_job", lambda: None)
    doc_id = submit(session, workspace_id, STEEL)["document_id"]
    with main.db() as connection:
        connection.execute("UPDATE documents SET status='Processing',stage='indexing',attempts=? WHERE id=?",
                           (main.MAX_ATTEMPTS, doc_id))
    main.recover_jobs()
    assert wait_for(session, workspace_id, doc_id, "Failed")["stage"] == "indexing"
    assert session.post(f"/api/documents/{doc_id}/retry", json={}).status_code == 409


def test_mixed_pdf_retains_digital_text_and_anchors_ambiguous_image(tmp_path, monkeypatch):
    image = OCR / "03_scanned_invoice.png"
    path = tmp_path / "mixed.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), "Selectable digital cover note")
        page.insert_image(fitz.Rect(50, 180, 550, 600), filename=str(image))
        doc.save(path)
    monkeypatch.setattr(main, "_ocr_image", lambda image: ("illegible fragment", 30, "ocr"))
    [(number, text, method)] = main.extract_file(path)
    assert number == 1 and method == "pymupdf_and_tesseract_ocr"
    assert "Selectable digital cover note" in text
    assert "ambiguous image region; bbox" in text


@pytest.mark.skipif(not shutil.which(main.pytesseract.pytesseract.tesseract_cmd), reason="Tesseract is not installed")
def test_live_ocr_timber_and_registration():
    timber = FIXTURES / "01_Juniper_Transit" / "02_timber_handwritten_scan.pdf"
    timber_data = main.classify_and_parse_document(main.extract_file(timber))
    assert len(timber_data["line_items"]) == 24
    assert timber_data["totals"]["amount_due"] == 273877.48
    certificate = MERIDIAN / "03_manufacturer_registration_scan.pdf"
    gst = main.classify_and_parse_document(main.extract_file(certificate))
    assert gst["document_type"] == "gst_registration" and len(gst["classifications"]) == 4
