# HLD — Practice Desk

## Local prototype

```mermaid
flowchart LR
    U["Browser · signed cookie"] --> A["FastAPI · authorize firm membership + workspace assignment"]
    subgraph T["Firm A — selected client workspace"]
      A -->|upload and job ID| D["SQLite · scoped metadata and job"]
      A --> O["Private file storage"]
      D --> W["Single background worker"]
      O --> W
      W --> E["Digital text or bounded local OCR"]
      E --> I["Atomic page/structure publication + Ready revision"]
      I --> D
      D --> R["Rank Ready-only clauses and structured evidence"]
      C["Bounded tenant-scoped query cache"] <--> R
      R --> A
    end
    subgraph T2["Firm B or unassigned workspace"]
      B["Independent files, jobs and evidence"]
    end
    A -. "Deny outside granted scope" .-> B
```

Logical tenant boundaries are enforced by server queries; this does not imply one physical database or worker per tenant. The local app runs one worker thread. OCR does not hold a SQLite write transaction, and WAL readers can query Ready data while another job processes. Original bytes stay private and are returned only to authorized sessions. No external model or OCR service is required; qualified or missing evidence is reported instead of inferred. See [job sequence](../LLD/upload-sequence.md) and [evaluation](../EVALUATION.md).

## Production design and capacity assumptions

These figures are planning assumptions, not benchmark results.

| Input | Initial assumption |
| --- | --- |
| Tenants and traffic | 2,000 firms, 10,000 monthly active users, 2,000 daily active users, and ~40,000 searches/day. Provision for an initial peak of 10 searches/second and validate p95 <1 second under load. |
| Documents and OCR | 5,000 documents/day × 8 pages on average = 40,000 pages/day; assume 20% need OCR. At 10× average, plan for ~0.93 OCR pages/second. |
| Initial OCR headroom | At an assumed 3 seconds/page, six independent OCR slots would handle ~2 pages/second; test on scanned and rotated fixtures before sizing. A backlog of 1,800 pages would then take about 28 minutes to clear at the modeled peak. |
| Storage | At an assumed 1 MB per original, ~5 GB/day and ~450 GB for 90 days before replication, derived text, and backup overhead. Set retention and purge policies before onboarding real data. |

Separate stateless API, ingestion workers, OCR, indexing, and retrieval into distinct pools with independent autoscaling. Store metadata, roles, and job leases in PostgreSQL; use private object storage for originals and page crops. Use a durable fair queue with an outbox or equivalent atomic job handoff and dead-letter storage. Partition or filter the search index by both firm and workspace, and publish a revision atomically with Ready metadata.

Start with two concurrent OCR slots per firm, global and per-firm queued-page limits, an upload size cap, and round-robin scheduling across firms; validate thresholds against load and revisit for larger tenants. Use worker leases, heartbeats, timeouts, exponential backoff, and bounded retries. On provider failure, stop sending work temporarily, mark affected jobs with a safe explanation, and leave existing evidence searchable. The local single-worker demo does not implement these production fairness or autoscaling mechanisms.

Watch oldest queued-job age and backlog by tenant, in-flight pages, OCR/indexing duration by stage, retry and dead-letter rates, revision lag, p50/p95 query time, cache hit rate, database pool saturation, and object-store errors. Trigger investigation when the oldest eligible job exceeds 5 minutes or query p95 exceeds 1 second over a sustained interval; tune these targets after measuring normal workloads. Metrics should contain IDs or aggregates, not raw questions, document text, credentials, or identity data.

Direct text extraction is cheaper and faster than raster OCR; bound OCR resolution and attempts, and store originals separately from text. Start with indexed lexical retrieval to preserve numeric and identifier evidence, then consider vector search only if evaluation justifies its additional processing and storage. Unfamiliar layouts and handwriting still need human review. The prototype is for synthetic data, not tax, accounting, or legal decisions.
