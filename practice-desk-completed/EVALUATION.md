# Practice Desk evaluation

Reproduce with `python -m pip install -r requirements-dev.txt` and `python -m pytest -q` from the extracted source directory. Install Tesseract with English data to include the real OCR check; the other checks run without it. The observed run below used Python 3.11, local SQLite, and Tesseract 4.1.1 on Ubuntu. All documents and accounts used here are synthetic.

| Input / test | Expected | Observed |
| --- | --- | --- |
| Juniper selectable-text steel invoice | 30 rows, printed amount due 112,406.80, first row anchored to page 1 | 30 rows, 112,406.80, correct document and page in source. |
| Juniper timber scan and Meridian manufacturer registration | 24 timber rows and amount due 273,877.48; registration classifies separately with four classifications | Matched all four assertions with real OCR. |
| Synthetic invoice rows with a blank, explicit zero, and OCR-confused quantity | Missing values remain null; zero is retained; derived quantity is visibly flagged | Passed. |
| A PDF page with digital text and an image region; low-confidence deterministic OCR response | Keep digital transcription; the ambiguous image is reviewable and carries a bounding box | Both kept in page transcription; ambiguous region tagged with its bounding box. |
| Meridian GST register and credit note plus referenced invoice | Keep 173 tax lines, including credits and repeated invoice numbers; resolve the single seller+reference match | Extracted 173 lines and linked the correct Ready invoice. |
| Cedar 24-page agreement plus service notice | Find the page 13 clause, show its override of the standard rule, distinguish the notice, and support a single-document filter | 14 calendar days cited on page 13; standard 30 days and non-amending notice distinguished; inline original returned and filter stayed in one document. |
| Unsupported “Where is the moon base?” query | No evidence or unsupported claim | No results. |
| Same steel question in separate Juniper and Meridian workspaces | Different cited sellers, with no inferred manufacturer GSTIN when the certificate is missing | Different answers with citations only to the selected workspace; manufacturer GSTIN explicitly unestablished. |
| Identical uploads, an unsupported suffix, and a full PDF quota | Same ID for identical bytes; reject unsupported type and additional PDFs at the limit | Same ID on duplicate; 400 for unsupported type and 409 for quota. Test uses a reduced quota to exercise the same boundary code. |
| Repeat the same normalized question before and after an upload becomes Ready | Miss, hit, then miss with newly searchable evidence; document filter gets a separate key | Matched all four outcomes. |
| Same-firm unassigned accountant and separate-firm user | Deny upload, status, chat, search, and evidence links | Both denied; filtered search could not use a document ID from another workspace. |
| One firm queries a Ready invoice while another processes a corrupt PDF | Ready evidence remains searchable; incomplete and failed evidence does not leak | Concurrent query succeeded; the corrupt job became Failed/extraction. |
| Simulated transient indexing failure with a stale row | Automatic second attempt, exactly one transcription per true page | Ready at attempt two, stale row removed. |
| Simulated interrupted job already at the attempt cap | Restart recovery leaves it Failed with the original stage; manual retry denied | Failed/indexing and retry returned 409. |

The test suite reported `15 passed, 6 warnings`; the warnings are import deprecations from installed dependencies. The existing example invoice assertions remain part of the suite. This evaluation does not establish production throughput, general invoice-layout coverage, or handwriting accuracy. The next improvement is per-region handwriting confidence calibrated across unfamiliar scans, with manual review and correction workflows for uncertain text.
