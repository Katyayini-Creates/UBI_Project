# LLD — Persistence, authorization, and evidence

## Data model

- `firms`, `users`, `memberships(user_id, firm_id, role)`, and `assignments(user_id, client_id, role)`. A `clients` record belongs to one firm by foreign key.
- `passwords(user_id, hash)` holds bcrypt password hashes; seeded demonstration identities have no stored demo password. The loopback demo secret is injected separately and optional.
- `documents` contains firm/client scope, original path, file digest, state, stage, safe error, timestamps, attempts, and next-attempt time. It is unique on `(client_id, sha256)`.
- `pages` stores 1-based transcription and method; `invoice_data` stores one type-specific structured JSON record per document. Legacy `chunks` rows are written for compatibility; current rankers split eligible pages into clauses or contextual lines.
- `index_versions(client_id, revision)` advances with successful publication. `chats` records a user's own question and answer per firm and workspace.

## Checks and sessions

The server derives the user from a signed, time-limited, HttpOnly, SameSite=Strict cookie; set Secure in HTTPS environments. Cookies expire after eight hours. An independently retained signed cookie is not revoked by logout; rotate the signing secret to invalidate all sessions. The app denies modifying requests without a non-simple request header, has no cross-origin CORS grants, displays untrusted content as text, and protects original-file responses from content sniffing.

Every client and document endpoint checks membership in the document's firm and assignment to its workspace. Owners/admins may grant assignments to existing accounts. A firm membership alone is insufficient for file, extraction, search, chat, or citation access. Switching clients resets UI state and there is no conversational carryover; scoped queries do not read any chat history.

## Job rules

`Queued → Processing/extraction → Processing/indexing → Ready`. Permanent failures become `Failed` with their stage. A transient error requeues the job after 2 or 4 seconds; each claim increments attempts, and no path exceeds three total attempts. Manual retry is possible for a Failed job below the cap and respects backoff. On startup, interrupted Processing jobs with budget are requeued; exhausted jobs become Failed. Originals and state survive only if both configured storage locations persist. Run one service process.

Upload checks the byte digest within a SQLite write transaction before counting distinct PDFs; differing bytes under the same filename are distinct. The worker does expensive extraction outside database writes. A single transaction replaces page/chunk/structured rows, promotes Ready, and increments the query revision. Failure before commit does not publish incomplete evidence.

## Provenance and reuse

Extraction fields and rows have document IDs, 1-based pages, and source anchors. Review notes expose a matching page and text anchor; mixed-page OCR flags can include PDF-coordinate bounding boxes. A hit cites a clause or evidence line and local context. Credit notes link by explicit reference plus matching seller GSTIN within the same workspace, only when unique. Manufacturer and GST registrant evidence is separated unless the invoice's stated manufacturer matches the registration's stated name.

The in-process LRU stores up to 128 query results, for at most 120 seconds, keyed by firm, workspace, optional Ready document filter, revision, ranker version, and normalized question. Authorization precedes every lookup. Revision and selected evidence use one database snapshot. New Ready publication both increments the revision and publishes evidence in the same transaction, so later requests cannot reuse older results. Filter/ranker changes produce different keys. If document removal or re-indexing is added, that mutation must increment the revision in the same transaction.
