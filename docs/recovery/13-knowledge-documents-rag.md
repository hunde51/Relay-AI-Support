# 13 — Knowledge documents and RAG pipeline

Branch `recovery/relayai-stabilization`. Follows doc 12 (API keys, which added
test/production environments to knowledge documents and fixed the Qdrant
payload-key bug).

## 1. Audit (before changes)

Lifecycle traced: upload (`api/knowledge.py`) → stored file
(`storage_service`) → `POST /ingest` → inline run or Celery
`process_document_ingestion_task` → `rag_service.ingest_document_file`
(extract → split → `store.add_documents` → chunk rows) → search
(`rag_service.search_knowledge`, used by the portal, `/v1`, the
`search_knowledge` tool and the LangGraph fallback) → delete.

| Area | Found | Verdict |
|---|---|---|
| Models | `knowledge_sources`, `knowledge_documents`, `knowledge_chunks`, `knowledge_ingestion_jobs`; no versions | partial |
| Upload | extension/size/magic-byte checks, org+environment checksum dedup, per-org storage path, plan limit | working |
| Success rule | document marked `ingested` even with zero extracted text, zero chunks or zero vectors | **incorrect** |
| Empty / image-only PDF | became `ingested` with nothing searchable | **incorrect** |
| Statuses | free strings `pending/queued/ingesting/ingested/failed`, no CHECK | partial |
| Concurrent jobs | any number of queued/running jobs per document, duplicate Celery tasks possible | **missing** |
| Retries | Celery `autoretry_for=(Exception,)` but the task swallowed every exception, so retries never ran; permanent and transient failures treated the same | **incorrect** |
| Cancellation | none | missing |
| Re-index (`force=true`) | deleted the working chunks and vectors *before* building new ones; a failure left nothing searchable | **incorrect** |
| Versioning / replacement | none | missing |
| Search scope | org + environment filter only; vectors of failed, re-indexed, stale or deleted documents stayed searchable (deletes had removed nothing until doc 12) | **incorrect** |
| Deletion | Qdrant errors swallowed (`except Exception: return`), file errors ignored, DB row hard-deleted, checksum kept nowhere | **incorrect** |
| Errors | raw `str(exc)` stored in `error_message` and returned to customers | **incorrect** |
| Source types | any string accepted (`manual_upload` default) | **incorrect** |
| Search limits | portal: none; `/v1`: `min_length=1`, `top_k ≤ 20`; no query maximum, no trim, no result-length cap | partial |
| Permissions | portal: `knowledge:write` (admin, developer), viewers read/search; `/v1`: `knowledge:read`; `knowledge:write` key scope already refused (doc 12) | working |
| Tenant isolation | every portal query org-scoped, Qdrant org filter; job worker loaded rows by id only | mostly working |
| Organization closure | closure is a request flag; suspension (platform admin) blocks portal and keys; nothing touches knowledge | missing |
| Website / API sources | not implemented (no URL fetching exists) | n/a |
| OCR | not implemented | n/a |

## 2. Decisions

1. **Versions table.** One new table `knowledge_document_versions`. A document points at its
   `active_version_id`; each version keeps its own file, checksum and status.
2. **Index builds.** Every ingestion job builds its own index: chunk ids and Qdrant points carry
   `index_id = job id`. A version's live index is `indexed_job_id`. Search only returns vectors
   whose `index_id` is the live index of the active version of a searchable document. The switch
   is one database transaction, so it is atomic even though Qdrant has no transactions. Old builds
   are deleted afterwards; if that fails they are already unsearchable and a maintenance task
   retries.
3. **Document status.**
   - `ingested` whenever an active version exists, even while a replacement processes or after a
     replacement fails. The newest version and its error are returned separately as
     `latest_version`.
   - Otherwise the status follows the newest version: `pending`, `processing`, `empty_content` or
     `failed`.
   - `deleting` and `deleted` override both.
4. **Job statuses** are `queued`, `processing`, `completed`, `failed` and `canceled`. Legacy
   `running` becomes `processing`; document `queued`/`ingesting` become `processing`. At most one
   queued or processing job exists per version: a partial unique index backs a document row lock.
5. **Retries.**
   - Only transient failures (`embedding_unavailable`, `indexing_unavailable`,
     `processing_timeout`) retry automatically: at most 3 times with backoff of 30 s, 60 s and
     120 s, and only in the Celery worker. Inline mode (no Redis) never waits.
   - `unsupported_format` and `empty_content` cannot be retried manually either; the user uploads
     a new version.
6. **Deletion.**
   - Documents are soft-deleted (`deleting` → `deleted`); the row, a version list without files
     and an audit entry remain.
   - The checksum is cleared when deletion starts, so the same file can be uploaded again.
   - A pending cleanup returns `202`; a finished one keeps the old `204`.
7. **Replacement starts processing automatically.** A plain upload keeps its old contract: status
   `pending`, then `POST /ingest`.
8. **Source types.**
   - Controlled set `file_upload`; `website` and `api` are reserved and refused.
   - `manual_upload` is accepted as an alias and stored as `file_upload`, and existing rows are
     migrated.
   - Deleted sources are soft-deleted so the document rows that reference them remain.
9. **Closure.**
   - "Closed" means a platform admin suspended an organization that has a pending closure request.
     Suspension already blocks the portal and API keys. It now also cancels ingestion jobs, and
     search and the worker refuse inactive organizations.
   - 30 days after the later of the request and the suspension, a maintenance task deletes the
     organization's documents, files, chunks and vectors. Audit and billing rows are untouched.

## 3. Plan

| Stage | Work |
|---|---|
| 2 | policy module (statuses, error codes, limits, source types); extraction/normalisation/meaningful-text check; job claim, one active job per version, safe errors, retry policy, cancellation |
| 3 | versions table + migration; replacement endpoint; per-job index builds; atomic publish; old-index cleanup; re-index without losing the live index |
| 4 | strict Qdrant/file deletion, `deleting` → `deleted`, retryable cleanup task |
| 5 | portal/external permissions and source-type validation; shared search validation; search limited to live indexes; isolation tests |
| 6 | closure purge and suspension hook; citation references; maintenance beat task; full suite; status doc |
