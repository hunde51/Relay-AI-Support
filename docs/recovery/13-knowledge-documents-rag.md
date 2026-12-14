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

## 4. Implemented

### Stage 2 — ingestion rules, jobs, errors

- `app/core/knowledge_policy.py` is the single source of statuses, error codes, customer
  messages, retry/timeout/retention constants, source types and search limits.
- Extraction (`rag_service.extract_text`) normalises text (NFKC, PDF `(cid:n)` artefacts and
  control characters removed). A document becomes `ingested` only when it has meaningful text,
  at least one chunk, every chunk embedded and upserted, and the chunk rows committed. No text →
  `empty_content` with "No searchable text was found in this document. Please upload a
  text-based document."
- Jobs: `queued → processing → completed | failed | canceled`. A worker claims a job with one
  conditional `UPDATE … WHERE status = 'queued'`; a second delivery of the same task is
  `skipped`. A partial unique index (`ux_knowledge_ingestion_jobs_active_version`) allows one
  queued/processing job per version, so concurrent `ingest` calls return the existing job
  (`already_active: true`).
- Retries: only `embedding_unavailable`, `indexing_unavailable` and `processing_timeout` retry
  automatically, at most 3 times, after 30 s / 60 s / 120 s (Celery `self.retry`). Manual
  `POST /retry` is allowed for retryable codes only. Processing is capped at 600 s
  (`asyncio.wait_for`, Celery `time_limit` 720 s).
- Cancellation: a queued job is canceled at once; a running job is canceled cooperatively at
  each step and once more inside the publish transaction, so nothing is published after a cancel.
- Errors stored and returned are the safe codes and messages of the error table; raw exceptions
  go only to the server log.

### Stage 3 — versions, replacement, atomic re-index

- New table `knowledge_document_versions` (one file per version, checksum, status, chunk count,
  `indexed_job_id`, `retain_until`). `knowledge_documents.active_version_id` points to the live
  version.
- Each job writes a separate index build: chunk ids `{job_id}-{n}`, Qdrant points carry
  `index_id = job_id`. Search only queries the build named by the active version's
  `indexed_job_id`.
- Publish is one transaction (document row lock): insert chunk rows, set `indexed_job_id` and
  `active_version_id`, supersede the previous version (`retain_until` = now + 30 days), complete
  the job. Old builds are purged after commit; failures are retried by the maintenance task.
  A failed re-index or replacement leaves the previous version searchable.
- `POST /documents/{id}/versions` uploads a replacement and starts processing (202). It refuses
  identical content, a duplicate of another document, a document being deleted, and a second
  replacement while one is processing (409).

### Stage 4 — deletion

- `DELETE /documents/{id}`: status `deleting`, checksum released, jobs canceled, then strict
  cleanup: Qdrant vectors (org-scoped filter), stored files of every version, chunk and job
  rows; versions and document end as `deleted` with an audit entry. Success → 204.
- Any cleanup failure keeps `deleting` with `cleanup_attempts`, `cleanup_error_code` and
  `next_cleanup_at` (60 s doubling to 1 h), schedules `cleanup_knowledge_document_task` and
  returns 202. Calling DELETE again retries. A deleting document is never searchable.
- Sources: `DELETE /sources/{id}` deletes every document of the source the same way and
  soft-deletes the source.

### Stage 5 — permissions, source types, search limits, isolation

- Portal: admin and developer write; viewer reads and searches (unchanged matrix). `/v1`:
  `knowledge:read` only; `knowledge:write` remains a reserved, non-grantable scope and the
  customer docs say so.
- Source types: `file_upload` only; `website` / `api` → 400 `source_type_not_available`;
  others → 400 `invalid_source_type`; `manual_upload` accepted as an alias.
- Search (portal, `/v1`, tool and LangGraph) shares `KnowledgeSearchParams`: query trimmed,
  1–2000 characters; `top_k` integer 1–20, default 5; optional `source_id` (another
  organization's source → 404); result text capped at 4000 characters; backend errors → 503
  `search_unavailable`.
- Every result carries `document_id`, `version_id`, `version_number`, `chunk_id`, `chunk_index`,
  `title`, `source` and a `citation` object; AI responses store these references.
- Isolation: every query and Qdrant filter is scoped by organization and environment; the worker
  re-checks organization status; results are re-checked against the live-index map after Qdrant.

### Stage 6 — closure, maintenance

- `suspend_company` cancels the organization's jobs; search and the worker refuse inactive
  organizations.
- `knowledge_maintenance_task` (Celery beat, every 5 minutes): requeue or fail stale jobs,
  redispatch lost queued jobs, retry due deletions, purge stale index builds, delete files of
  versions past `retain_until`, and purge organizations closed for 30 days (suspended with a
  closure request; documents, files, chunks and vectors removed; audit and billing kept).

### Endpoints

| Method | Path | Change |
|---|---|---|
| GET/POST | `/knowledge/sources` | source type and name validated, 409 `source_name_taken` |
| DELETE | `/knowledge/sources/{id}` | new; 204 / 202 |
| GET | `/knowledge/documents` | excludes deleted; adds `error_code`, `active_version_id`, `latest_version` |
| POST | `/knowledge/documents/upload` | unchanged contract; safe error codes |
| GET | `/knowledge/documents/{id}` | adds version/job fields |
| GET/POST | `/knowledge/documents/{id}/versions` | new; list / upload replacement (202) |
| POST | `/knowledge/documents/{id}/ingest?force=` | same path; returns job and `already_active` |
| POST | `/knowledge/documents/{id}/reindex` | new |
| POST | `/knowledge/documents/{id}/retry` | new |
| GET | `/knowledge/documents/{id}/jobs` | new |
| POST | `/knowledge/documents/{id}/jobs/{job_id}/cancel` | new |
| DELETE | `/knowledge/documents/{id}` | 204 when done, 202 when cleanup is pending |
| GET | `/knowledge/documents/{id}/chunks`, `/knowledge/chunks/{id}` | live index only |
| POST | `/knowledge/search` | shared validation, citations, 503 on backend failure |
| GET | `/v1/knowledge/documents` | excludes deleting/deleted; adds `searchable` |
| POST | `/v1/knowledge/search` | shared validation, `source_id`, citations |

### Celery tasks

`process_document_ingestion_task` (claim, timeout, transient retries),
`cleanup_knowledge_document_task` (new), `knowledge_maintenance_task` (new, beat every 5 min).

### Migration `d1e2f3a4b5c6` (revises `c9d0e1f2a3b4`)

- Maps old statuses (`queued`/`ingesting` → `processing` or `pending`); `ingested` documents
  without chunks → `pending`; raw stored errors replaced by the generic message.
- Creates version 1 for every document from its current file; documents with chunks get a
  legacy build (`legacy:<version_id>`) and an `active_version_id`, so existing vectors stay
  searchable without re-embedding.
- Backfills chunk `version_id` / `index_id` and job `version_id`; `running` jobs → `processing`;
  duplicate active jobs canceled.
- `manual_upload` sources → `file_upload`; adds CHECK constraints and indexes.
- Downgrade refuses while data exists that the old schema cannot hold (several versions,
  deleting/deleted documents, deleted sources).
- Verified on a throwaway PostgreSQL database (upgrade on seeded legacy data, downgrade,
  re-upgrade, constraint checks) and applied to the dev database on 2026-12-14.

## 5. Verification

- `tests/test_knowledge_pipeline.py` (new, 60 tests): success rule, empty and image-only PDFs,
  unsupported formats, safe errors, one active job, duplicate delivery skipped, transient retry
  and its limit, no retry for permanent errors, timeout, queued and running cancellation with no
  partial publish, replacement and re-index keeping the old index live on failure, atomic
  switch, stale-build purge, 30-day file retention, deletion success and retryable failure
  (Qdrant and file), source deletion, two-organization and test/production isolation, search
  limits and citations, source types, closure purge, suspension cancel, legacy (migrated) data.
- `tests/test_auth_postgres_concurrency.py` (live PostgreSQL): concurrent ingest requests create
  one job; concurrent replacements accept one version; concurrent workers run a job once.
- Updated: `test_api_keys.py`, `test_cross_tenant_matrix.py`, `test_rag.py`,
  `test_phase2_portal_security.py`, `test_phase12_billing.py` (now use the real pipeline or the
  new contracts).
- Full backend suite with live PostgreSQL + Redis opt-ins: **502 passed, 9 skipped, 0 failed**
  (the 9 skips are opt-in infrastructure tests unrelated to knowledge).
- Migration `d1e2f3a4b5c6`: upgrade / downgrade / re-upgrade on a throwaway PostgreSQL database
  with legacy rows; `alembic check` reports only the pre-existing `ix_api_request_logs_request_id`
  drift.
- Frontend: `tsc --noEmit` unchanged (4 pre-existing errors elsewhere); ESLint reports no new
  issues in the changed files. No frontend tests exist.

## 6. Remaining limitations

- Inline mode (no `REDIS_URL`) runs a job inside the request and does not retry automatically;
  manual retry works.
- No endpoint restores an older version; superseded files are kept 30 days.
- A plain upload still waits for `POST /ingest` (old contract); replacements start processing
  automatically.
- "Closed" organization = suspended with a closure request; there is no separate closed status.
- Vectors written before doc 12 that lack a payload match can't be found by any filter; they are
  unsearchable but take space until the collection is rebuilt.
- OCR, website and API sources are not implemented.
- Pre-existing: the Celery beat entries for Gmail and Outlook polling name `poll_gmail_task` /
  `poll_outlook_task`, but the tasks are registered as `poll_gmail` / `poll_outlook`, so those two
  entries never run. Not changed here.
