import re

METHOD = "clause_and_structured_evidence_v1"
NO_ANSWER = "Not found in the indexed documents."
STOP = set("""a an and are as at be by can did do does for from give had has have how i in is it its
             me of on or our please say show stated tell that the their this to us was were what when where
             which who why will with would you your listed belong belongs document documents indexed""".split())
ROLE_TERMS = set("""seller vendor supplier supplied manufacturer manufactured registrant registration buyer
                    invoice bill gstin registered distributor bill-to""".split())
DEADLINE_TERMS = {"deadline", "deadlines", "due", "timeframe", "limit"}
CLAUSE_HEADING = re.compile(r"^\s*(\d{1,2}\.\d{1,2})\s+\D")
SECTION_HEADING = re.compile(r"^\s*(\d{1,2})\.\s+\D")
DURATION = re.compile(r"\b\d+\s+(?:(?:calendar|business|working)\s+)?(?:days?|hours?|weeks?|months?)\b", re.I)


def terms(text):
    return set(re.findall(r"[a-z0-9]{2,}", text.casefold())) - STOP


def normalized(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def hit(doc_id, filename, page, passage, context="", score=1.0, section=""):
    return {"document_id": doc_id, "document": filename, "page": page, "passage": passage,
            "context": context, "section": section, "score": round(score, 4),
            "url": f"/api/documents/{doc_id}/file#page={page}"}


def page_candidates(row):
    doc_id, filename, page, text = row
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    sections = [(i, line) for i, line in enumerate(lines) if SECTION_HEADING.match(line)]
    clauses = [(i, line) for i, line in enumerate(lines) if CLAUSE_HEADING.match(line)]
    if clauses:
        for idx, (start, heading) in enumerate(clauses):
            end = clauses[idx + 1][0] if idx + 1 < len(clauses) else len(lines)
            parent = next((name for i, name in reversed(sections) if i < start), "")
            yield hit(doc_id, filename, page, " ".join(lines[start:end])[:1800],
                      parent, section=heading)
        return
    for i, line in enumerate(lines):
        if line.startswith(("[LOW OCR", "[REVIEW REQUIRED")):
            continue
        surrounding = " ".join(lines[max(0, i - 1):i + 3])[:900]
        yield hit(doc_id, filename, page, line[:1200], surrounding)


def field(found, field_name):
    return (found[2].get(field_name) or {}).get("value")


def field_evidence(found, key):
    doc_id, filename, document = found
    source = (document.get(key) or {}).get("source")
    return hit(doc_id, filename, source["page"], source["anchor"]) if source else None


def role_answer(question, documents):
    q = terms(question)
    wanted = q & ROLE_TERMS
    if not wanted:
        return None
    targets = q - ROLE_TERMS - {"stock", "number", "named", "name", "party", "parties"}
    invoices = [d for d in documents if d[2].get("document_type") == "invoice" and field(d, "vendor")]
    registrations = [d for d in documents if d[2].get("document_type") == "gst_registration"]
    request_maker = bool(wanted & {"manufacturer", "manufactured", "registrant", "registration"})
    name_matches = lambda found: targets & terms(field(found, "legal_name") or "")
    if request_maker and not invoices:
        responses = []
        for registration in registrations:
            if targets and not name_matches(registration):
                continue
            name, gstin = field(registration, "legal_name"), field(registration, "gstin")
            if name and gstin:
                responses.append((f"GST registrant: {name} ({gstin}).",
                                  [field_evidence(registration, key) for key in ("legal_name", "gstin")]))
        if len(responses) == 1:
            return responses[0]
    results, answers = [], []
    for invoice in invoices:
        _, filename, data = invoice
        labels = [str(field(invoice, key) or "") for key in ("vendor", "invoice_number", "manufacturer", "buyer")]
        descriptors = " ".join(row["description"] for row in data.get("line_items", []))
        matched = targets & terms(" ".join([filename, descriptors, *labels]))
        if targets and not matched:
            continue
        vendor, buyer, gstin = field(invoice, "vendor"), field(invoice, "buyer"), field(invoice, "gstin")
        name = field(invoice, "manufacturer")
        answer = f"{filename}: seller {vendor}"
        relevant_to_gstin = set(re.findall(r"[a-z0-9]+", question.casefold().rsplit("gstin", 1)[-1])) - STOP - ROLE_TERMS
        if gstin and "gstin" in q and not request_maker and (not relevant_to_gstin or relevant_to_gstin & matched):
            answer += f" (seller GSTIN: {gstin})"
            results.append(field_evidence(invoice, "gstin"))
        answer += "."
        results.append(field_evidence(invoice, "vendor"))
        if buyer and "buyer" in wanted:
            answer += f" Bill-to: {buyer}."
            results.append(field_evidence(invoice, "buyer"))
        if request_maker:
            if name:
                answer += f" Manufacturer listed on the invoice: {name}."
                results.append(field_evidence(invoice, "manufacturer"))
                matched_registrations = [r for r in registrations if field(r, "gstin") and any(
                    normalized(name) == normalized(field(r, key) or "") for key in ("legal_name", "trade_name"))]
                gstins = {field(r, "gstin") for r in matched_registrations}
                if len(gstins) == 1:
                    registration = matched_registrations[0]
                    answer += f" Separate registration lists GSTIN {field(registration, 'gstin')}."
                    results.extend(field_evidence(registration, key) for key in ("legal_name", "gstin"))
                elif len(gstins) > 1:
                    answer += " Separate registration documents conflict on the GSTIN; verify the cited evidence."
                    results.extend(field_evidence(r, "gstin") for r in matched_registrations)
                else:
                    answer += " The manufacturer's GSTIN is not established by the indexed documents."
            else:
                answer += " The indexed invoice does not identify a manufacturer."
        answers.append(answer)
    return (" ".join(dict.fromkeys(answers)), results) if answers else None


def deadline_answer(question, candidates):
    q = terms(question)
    if not (q & DEADLINE_TERMS or "how long" in question.casefold()):
        return None
    subject = q - DEADLINE_TERMS - {"different", "agreement", "service", "notice", "claim", "remedy", "request"}
    alternatives = []
    for result in candidates:
        text = result["passage"] + " " + result["context"]
        operative = re.search(r"\b(?:must|shall|is due|deadline is|no later than|within)\b", text, re.I)
        duration = DURATION.search(text)
        if operative and duration:
            matches = subject & terms(text)
            alternatives.append((len(matches), result, duration.group()))
    alternatives.sort(key=lambda item: (-item[0], not bool(item[1]["section"]), item[1]["page"]))
    if not alternatives or (subject and alternatives[0][0] < max(1, len(subject) - 1)):
        return NO_ANSWER, []
    score, primary, duration = alternatives[0]
    evidence = [primary]
    answer = f"The cited clause gives {duration}. See the passage for the triggering event and any exceptions."
    override = re.search(r"\boverrides?\b.*?\bsection\s+0*(\d{1,2})", primary["passage"], re.I)
    for matches, other, value in alternatives[1:]:
        if value.casefold() == duration.casefold() or other["passage"] == primary["passage"]:
            continue
        if override and other["document_id"] == primary["document_id"] and (
                other["section"].startswith(override.group(1) + ".")):
            answer += f" It explicitly overrides the standard {value} rule in Section {override.group(1)}."
        elif matches >= max(1, score):
            answer = "The indexed evidence gives different deadlines. Use the cited applicability and any explicit amendment; the system cannot resolve the conflict."
        else:
            continue
        evidence.append(other)
    for notice in candidates:
        if (notice["document_id"] != primary["document_id"]
                and re.search(r"\b(?:does not|doesn’t|doesn't)\b.{0,100}\b(?:state|change|set)\b.{0,40}\bdeadline", notice["context"], re.I)
                and "notice" in terms(notice["document"])
                and not any(x["document_id"] == notice["document_id"] for x in evidence)):
            answer += " The cited notice does not state or change the filing deadline."
            evidence.append(notice)
    return answer, evidence


def rank(question, pages, documents):
    q = terms(question)
    candidates = [item for row in pages for item in page_candidates(row)]
    specialized = role_answer(question, documents) or deadline_answer(question, candidates)
    if specialized is not None:
        answer, hits = specialized
    elif q & ROLE_TERMS:
        answer, hits = NO_ANSWER, []
    else:
        hits = []
        for item in candidates:
            passage_terms = terms(item["passage"])
            surrounding = terms(item["context"])
            matched = len(q & passage_terms)
            if matched and len(q & (passage_terms | surrounding)) >= max(1, len(q) - 1):
                item["score"] = round((matched + .4 * len(q & (surrounding - passage_terms))) /
                                      max(1, len(passage_terms))**.25, 4)
                hits.append(item)
        hits.sort(key=lambda item: -item["score"])
        answer = ("The cited text contains these matching passages. Verify their wording and applicability."
                  if hits else NO_ANSWER)
    unique = {}
    for item in hits:
        if item:
            unique.setdefault((item["document_id"], item["page"], item["passage"]), item)
    return {"answer": answer, "results": list(unique.values())[:12], "method": METHOD}
