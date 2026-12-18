# LLD — HTTP API

Use the session cookie from signup/login; `X-User-ID` is not accepted. Every modifying API request must send `X-Practice-Desk: 1`. Send JSON for the following routes unless noted. Errors use `{"detail":"safe message"}`; request validation returns 422 without echoing submitted values.

| Method and path | Request and result |
| --- | --- |
| GET `/health` | Service status. |
| POST `/api/signup` | `{email, password, name, firm_name}` → 201 with `user_id`, `firm_id`, and a session cookie. Signup creates a new independent firm. |
| POST `/api/login` | `{email, password}` → 200 with `user_id` and cookie; invalid credentials → 401. |
| POST `/api/logout` | Clears the browser cookie, 204. |
| GET `/api/me` | Current account and its firm memberships with roles. |
| GET `/api/clients?firm_id={firm_id}` | Assigned workspaces in that firm. |
| POST `/api/clients` | Owner/admin: `{firm_id, name}` → `{id, name}`; creator is assigned. |
| POST `/api/clients/{client_id}/assignments` | Owner/admin: `{email, role}`, role `accountant` or `client`, existing account only. Returns 201 on success. |
| POST `/api/clients/{client_id}/documents` | Multipart `file` → `{document_id, status, duplicate}`. |
| POST `/api/clients/{client_id}/documents/batch` | Multipart repeated `files`, 1–10 files. Returns ordered `results` with acknowledgment or per-file `Rejected`, `status_code`, and `error`. |
| GET `/api/clients/{client_id}/documents` | Documents with state, stage, attempts, retry due time, and sanitized error if applicable. |
| POST `/api/documents/{doc_id}/retry` | Requeues a Failed job under its attempt cap; otherwise 409. |
| GET `/api/documents/{doc_id}/pages` | Transcription, 1-based `page_number`, method, and source-linked warnings. |
| GET `/api/documents/{doc_id}/invoice` | Ready-only structured JSON under `invoice` for compatibility, with `document_type` and type-specific fields. Missing values are null, not zero. |
| GET `/api/documents/{doc_id}/file` | Authorized Ready original with an inline MIME type; PDF links can use `#page=N`. |
| POST `/api/clients/{client_id}/search` | `{question, document_id?}` → `{answer, results, method, cache}`. Filter must identify a Ready document in the selected workspace; otherwise 404. |
| GET `/api/clients/{client_id}/chat-history` | The signed-in user's latest 30 queries and answers in that client. History is not input to retrieval. |

Search evidence fields are `document_id`, `document`, 1-based `page`, `passage`, `context`, `section`, `score`, and `url`. The results are supporting evidence, not advice. Unless specified, responses are 200. Unauthenticated requests are 401 and nonmembers/unassigned callers are denied (403); unsupported or unreadable input is rejected or surfaced as a Failed job. The byte limit is 20 MB by default; the quota is 50 PDFs per workspace and does not count exact duplicates.
