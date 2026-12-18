# Upload-to-search sequence

```mermaid
sequenceDiagram
  actor Reviewer
  participant API as FastAPI + signed session
  participant DB as SQLite job + index
  participant Worker as Local worker thread
  participant Store as Private file storage
  participant Cache as Bounded search cache
  Reviewer->>API: POST file or batch in client workspace
  API->>DB: Check firm membership + client assignment
  API->>DB: Check byte hash and workspace PDF quota
  alt Same bytes
    API-->>Reviewer: Existing document ID and status
  else New file
    API->>Store: Persist original
    API->>DB: Commit Queued document
    API-->>Reviewer: Stable document ID and Queued
    Worker->>DB: Claim queued job; increment attempt
    Worker->>Store: Read original
    Worker->>Worker: Digital text, bounded OCR, and parse
    alt Processing failure
      Worker->>DB: Record stage; retry with backoff or mark Failed
    else Extracted
      Worker->>DB: Mark indexing
      Worker->>DB: Atomically replace derived rows, publish Ready, increment revision
    end
  end
  Reviewer->>API: Search selected workspace or Ready document
  API->>DB: Recheck access and read index revision
  API->>Cache: Same firm, client, filter, revision, ranker, and query?
  alt Cold search
    API->>DB: Rank Ready clauses and structured evidence
    API->>Cache: Save result with TTL
  end
  API-->>Reviewer: Answer, context, citation links, and reuse signal
  Reviewer->>API: Open original at cited page
  API->>DB: Recheck firm, assignment, and Ready status
  API->>Store: Read authorized file
  API-->>Reviewer: Inline PDF or image
```
