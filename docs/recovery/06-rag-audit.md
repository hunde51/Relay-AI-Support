# RAG Audit

**Date:** 2026-12-04  
**Files:** `backend/app/api/knowledge.py`, `backend/app/services/rag_service.py`, `backend/app/ai_engine/vector_store.py`, `backend/app/services/storage_service.py`

---

## 1. Document Upload

**Entry point:** `POST /knowledge/documents/upload` (`knowledge.py`)

**Flow:**
1. Read the uploaded file bytes into memory with `await file.read()`
2. Call `storage_service.validate_upload(filename, content_type, size_bytes)` — returns normalized extension
3. Compute `hashlib.sha256(content).hexdigest()` as `checksum`
4. Auto-create or reuse a "Uploads" default `KnowledgeSourceORM` if `source_id` is not provided
5. Create `KnowledgeDocumentORM` with status `"pending"`, flush
6. Call `storage_service.save_document_bytes(org_id, doc_id, ext, content)` — saves to disk
7. Update `doc.storage_provider`, `doc.storage_key`, `doc.storage_path`
8. `await db.commit()`
9. Return document metadata — ingestion is **not** triggered automatically; the caller must separately call `POST /knowledge/documents/{id}/ingest`

**What works:**
- File bytes read into memory, validated, checksummed, stored, and DB record created atomically in one request ✅
- Document returns immediately with `status: "pending"` — user sees it before ingestion starts ✅
- Org-scoped: `organization_id` from JWT is applied to both source and document ✅
- Billing limit checked (`check_knowledge_doc_limit`) before accepting the upload ✅

**Problems:**

1. **Entire file read into memory before saving.** `await file.read()` reads the full binary content into RAM. For a 10 MB PDF, this is fine. If `MAX_UPLOAD_BYTES` is raised or if multiple concurrent uploads happen, memory pressure can spike. No streaming write to disk. ⚠️

2. **File is saved to disk before the DB commit.** If the commit fails after the file write succeeds, the file is on disk but no `KnowledgeDocumentORM` record exists. There is no cleanup path for this orphan file. ❌

3. **Default "Uploads" source creation has a race condition.** The router queries for an existing "Uploads" source, and if not found, creates one. Two concurrent upload requests from the same org, neither finding the source, will both try to insert a `KnowledgeSourceORM` with `name="Uploads"`. There is no `UNIQUE(organization_id, name)` constraint on `knowledge_sources`, so both inserts succeed and duplicate sources are created. ❌

4. **No duplicate document check at upload time.** The checksum is computed and stored, but no query checks whether a document with the same checksum already exists in the org's pending or ingested state. The deduplication check runs only at ingest time, not at upload time. A user can upload the same file twice and get two document records. ⚠️

5. **`content_type` validation is not enforced.** `validate_upload` checks the file extension and size but does not verify the content type matches the extension. A user can upload a binary file with a `.txt` extension and pass validation. ⚠️

---

## 2. File Validation

**Location:** `app/services/storage_service.py` → `validate_upload()`

```python
ALLOWED_EXTENSIONS = {".txt", ".md", ".pdf"}
ALLOWED_CONTENT_TYPES = {"text/plain", "text/markdown", "text/x-markdown",
                         "application/pdf", "application/octet-stream"}
```

**What is checked:**
- File extension is in `ALLOWED_EXTENSIONS` ✅
- File size is > 0 and ≤ `MAX_UPLOAD_BYTES` (default 10 MB) ✅
- Empty files are rejected ✅

**What is not checked:**
- `ALLOWED_CONTENT_TYPES` is defined but **never used** in `validate_upload`. The function only checks the extension. ❌
- No magic-byte / file signature verification. A `.pdf` file that is actually HTML or executable will pass and reach `pdfplumber` at ingestion time, which will then fail or silently extract garbage. ⚠️
- No filename sanitization beyond extension extraction. Filenames with path traversal (e.g., `../../etc/passwd.txt`) are accepted. The storage service does its own path traversal check (`if base_dir not in target.parents: raise ValueError`), which provides protection at save time. ✅ (storage is safe, but the filename is stored in the DB as-is)
- No scan for malicious content (out of scope for most applications, documented here for completeness).

---

## 3. Text Extraction

**Location:** `app/services/rag_service.py` → `ingest_document_file()`

```python
if storage_path.endswith(".pdf"):
    import pdfplumber
    text_parts = []
    with pdfplumber.open(storage_path) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                text_parts.append(page_text)
    text = "\n".join(text_parts)
else:
    text = Path(storage_path).read_text(errors="replace")
```

**What works:**
- PDFs extracted page-by-page with `pdfplumber` ✅
- Non-PDF files read as text with `errors="replace"` (silently replaces undecodable bytes) ✅
- Empty pages are skipped (`if page_text:`) ✅

**Problems:**

1. **Detection is by file extension, not content type.** `storage_path.endswith(".pdf")` — if the file was saved with a different extension, the PDF path is skipped and the binary PDF bytes are read as text, producing garbage. ⚠️

2. **No fallback for password-protected or corrupt PDFs.** `pdfplumber.open()` raises on encrypted PDFs. The exception propagates to the Celery task, marks the job `failed`, and stores the error. The user gets no actionable error message beyond the raw exception string. ⚠️

3. **No extraction for `.md` files** beyond `read_text()`. Markdown is read as raw text including all markup syntax (`##`, `**`, `[link](url)`). This is acceptable for retrieval (markup is indexed as-is) but chunk quality is lower than if markdown was stripped to plain text. ⚠️

4. **No minimum text length check.** An image-only PDF (no text layer) will produce `text = ""`. This proceeds to chunking, produces zero chunks, and the document is marked `ingested` with `chunks_created = 0` — appearing successful when nothing was actually indexed. ❌

5. **No PII redaction before ingestion.** Customer messages containing email addresses, phone numbers, or account IDs are chunked and embedded as-is. These values will appear in retrieval results. This is noted for compliance awareness. ⚠️

---

## 4. Chunking

**Location:** `app/services/rag_service.py`

```python
splitter = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=50)
```

This is a module-level singleton — one splitter instance shared across all ingestion calls.

**Parameters:**
- `chunk_size=500` characters
- `chunk_overlap=50` characters
- Splitter: `RecursiveCharacterTextSplitter` from LangChain — splits on `\n\n`, `\n`, ` `, `""` in that order

**What works:**
- Overlap preserves context across chunk boundaries ✅
- Recursive splitter respects paragraph and line boundaries before character-level splitting ✅
- Each chunk gets a stable `chunk_id` = `"{document_id}-{idx}"` ✅
- Each chunk's `content_hash` = `sha256(chunk_text)` stored in DB for deduplication ✅

**Problems:**

1. **`chunk_size=500` is in characters, not tokens.** The embedding model (`text-embedding-004`) has a token limit. A 500-character chunk of dense technical text may be ~125-150 tokens — well within limits. However, the token count stored in the DB is `len(chunk_text.split())` (word count, not token count), which is an approximation. ⚠️

2. **No chunking strategy for structured documents.** Tables in PDFs or Markdown headers are split arbitrarily at character boundaries. A table split across two chunks produces unusable retrieval results.  ⚠️

3. **Chunk deduplication compares content hash to existing chunks for the same `document_id` only.** If the same content exists in two different documents (e.g., a boilerplate section), identical chunks are stored and embedded twice in Qdrant. No cross-document deduplication. ⚠️

4. **`token_count` stored as `String`, not `Integer`.** The DB column type is `String` (see database audit: `341393ab628f` changed it). `str(len(chunk_text.split()))` is stored. Any code that tries to do arithmetic on `token_count` will need to cast it. ⚠️

---

## 5. Embedding Generation

**Location:** `app/ai_engine/vector_store.py` → `get_embeddings()`

```python
def get_embeddings():
    return GoogleGenerativeAIEmbeddings(
        model="models/text-embedding-004",
        google_api_key=require_gemini_api_key(),
    )
```

**What works:**
- Uses Google's `text-embedding-004` model — 768-dimensional embeddings ✅
- API key is required at call time — raises `RuntimeError` if missing ✅

**Problems:**

1. **`get_embeddings()` is called on every `get_vector_store()` call.** `get_vector_store()` creates a new `QdrantVectorStore` with a new embedding model client on every invocation. For ingestion, this is called once per document. For retrieval, it is called once per search query. No client reuse or connection pooling. ⚠️

2. **No batching of embedding API calls.** `store.add_documents(lc_docs)` sends all chunk documents to the embedding API. For large documents with many chunks, this may hit Gemini's rate limits or time out without retries. There is no explicit batching or rate-limit handling. ⚠️

3. **No embedding model version tracking.** If Google releases a new version of `text-embedding-004`, existing vectors in Qdrant were generated with the old version. Mixing embedding versions in the same collection produces incorrect similarity scores. No model version is stored with chunks in the DB or in Qdrant payload. ❌

4. **Embedding failures are not distinguished from ingestion failures.** If the Gemini API is down during ingestion, `store.add_documents()` raises, the job is marked `failed`, and the caller gets a generic error. There is no distinction between "file parse failed" and "embedding API failed" — both look identical to the user. ⚠️

---

## 6. Qdrant Storage

**Location:** `app/ai_engine/vector_store.py`

```python
def get_qdrant_client():
    if qdrant_url:
        return QdrantClient(url=qdrant_url, ...)
    if env == "production":
        raise RuntimeError("QDRANT_URL must be configured in production")
    return QdrantClient(path=settings.QDRANT_PATH)   # local file path

def get_vector_store():
    client = get_qdrant_client()
    existing = [c.name for c in client.get_collections().collections]
    if COLLECTION_NAME not in existing:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
        )
    return QdrantVectorStore(client=client, collection_name=COLLECTION_NAME, ...)
```

**Single collection: `"knowledge_base"`** — all organizations share one collection. Tenant isolation is enforced at query time via metadata filters, not at the collection level.

**What works:**
- Production guard: raises `RuntimeError` if `QDRANT_URL` is not set in production ✅
- Collection is created on first use ✅
- Cosine similarity (appropriate for semantic search) ✅
- Document metadata stored in Qdrant payload: `chunk_id`, `document_id`, `organization_id`, `source`, `chunk_index` ✅

**Problems:**

1. **All organizations share one Qdrant collection.** If the `organization_id` filter is ever missing from a query, vectors from other organizations are returned. There is no collection-level isolation as a safety backstop. The architecture plan calls for per-org filters as the enforcement mechanism, which is what's implemented — but a single missing filter condition is a cross-tenant data leak. ❌

2. **`get_vector_store()` checks collection existence on every call.** `client.get_collections()` is a network call to Qdrant. For search, this means every query makes two Qdrant API calls (get collections, then search). No caching. ⚠️

3. **No Qdrant health check at startup.** The app starts successfully even if Qdrant is unreachable. The first document ingestion or search attempt will fail at runtime, not at startup. ⚠️

4. **`chunk_id` used as both the Qdrant point ID and the DB primary key.** The format is `"{document_id}-{idx}"`. If a document is ingested twice with `force=False` (skipping existing chunks by content hash), indices may not be contiguous and the `chunk_id` for a given position could collide with an old chunk from a different document version. The unique constraint on `knowledge_chunks(document_id, chunk_index)` prevents DB duplicates but Qdrant uses `chunk_id` as the payload field, not as the point ID — LangChain generates its own UUIDs as point IDs, so collision at the Qdrant level is not an issue. ✅

5. **No vector index performance configuration.** The collection is created with default Qdrant index settings. For large collections with many organizations, the default HNSW index parameters may need tuning. ⚠️

---

## 7. Metadata Filtering

**Location:** `app/services/rag_service.py` → `search_knowledge()`

```python
conditions = []
if organization_id:
    conditions.append(FieldCondition(key="organization_id", match=MatchValue(value=organization_id)))
if source_filter:
    conditions.append(FieldCondition(key="source", match=MatchValue(value=source_filter)))
filter_obj = Filter(must=conditions)
results = store.similarity_search_with_score(query, k=top_k, filter=filter_obj)
```

**What works:**
- `organization_id` filter applied when provided ✅
- `source_filter` for narrowing by source name ✅
- Uses `qdrant_client.models.Filter` with `must` conditions (AND logic) ✅

**Problems:**

1. **`organization_id` is optional.** If `organization_id` is `None` or empty string, no filter is applied and all organizations' vectors are searched. The public search endpoint (`POST /knowledge/search`) always passes `org_id = current_user["organization_id"]`, but `ingest_documents()` (the seed function) calls with `organization_id="__seed__"` without enforcing that this cannot be called in production. If `search_knowledge` is ever called without `organization_id`, data from all orgs is returned. ❌

2. **No assertion that `organization_id` was actually applied.** There is no logging or validation to confirm the filter condition was sent to Qdrant and not silently dropped. ⚠️

3. **`score_threshold=0.5` is a module-level default.** Scores below 0.5 are filtered out of results. This threshold is hardcoded with no per-org or per-request override. For some domains, 0.5 may be too low (returning weakly relevant chunks) or too high (returning no results for valid queries). ⚠️

4. **The LangChain `QdrantVectorStore.similarity_search_with_score` abstracts the filter application.** There is no direct verification in the code that the filter is correctly passed through the LangChain layer to the underlying Qdrant API call. If the LangChain library version changes the filter parameter name, filtering could silently break. ⚠️

---

## 8. Retrieval

**Location:** `app/services/rag_service.py` → `search_knowledge()`

The function performs a vector similarity search and returns the top `k` results above the score threshold.

**Output schema:**
```python
{
    "chunk_id": doc.metadata.get("chunk_id"),
    "document_id": doc.metadata.get("document_id"),
    "source": doc.metadata.get("source"),
    "content": doc.page_content,
    "score": round(float(score), 4),
}
```

**What works:**
- Returns scores alongside content ✅
- Rounds scores to 4 decimal places ✅
- Returns `chunk_id` and `document_id` for citation tracking ✅
- Applies relevance threshold ✅

**Problems:**

1. **`chunk_id` comes from Qdrant payload metadata (`doc.metadata.get("chunk_id")`), not from the Qdrant point ID.** If a chunk is added without the `chunk_id` metadata field (e.g., from `ingest_documents()` which uses `store.add_documents(docs)` with metadata set to `{"source": ..., "organization_id": ...}` but no `chunk_id` key), `chunk_id` will be `None`. The seed ingestion path (`ingest_documents()`) does not set `chunk_id` in metadata. ❌

2. **Retrieved content is not cross-referenced against `knowledge_chunks` in the DB.** The content returned comes from Qdrant's stored page content, not from the DB. If the DB and Qdrant go out of sync (e.g., a chunk was deleted from the DB but not from Qdrant), Qdrant returns a chunk that no longer has a DB record. Citations referencing this chunk_id will return 404 from the DB endpoint. ⚠️

3. **No re-ranking.** Results are ordered purely by cosine similarity. No cross-encoder re-ranking, recency weighting, or business-logic boost (e.g., source type priority). ⚠️

4. **`top_k` has no maximum enforcement in the internal service call.** The external API (`/v1/knowledge/search`) enforces `top_k <= 20`. The portal search and node 4 of the graph use `top_k=4`. But `search_knowledge` itself accepts any value, and the graph passes `top_k=4` hardcoded without any per-org configuration. ⚠️

---

## 9. Context Construction

**Location:** `app/ai_engine/agents.py` nodes 6 and 7

In `decide_next_action` (node 6):
```python
knowledge_text = "\n".join(
    f"[{r['source']}] {r['content']}" for r in state["knowledge_results"]
) or "No relevant knowledge found."
```

In `draft_response` (node 7):
```python
knowledge_text = "\n".join(
    f"[{r['source']}] {r['content']}" for r in state["knowledge_results"]
) or "No specific knowledge available."
citations = [r["chunk_id"] for r in state["knowledge_results"] if r.get("chunk_id")]
```

**Problems:**

1. **Context is reconstructed from state on every node that uses it.** Knowledge results are retrieved once (node 4) and stored in state. Nodes 6 and 7 both re-join them from scratch. This is redundant but harmless. ⚠️

2. **No token budget enforcement for the context window.** Knowledge text is concatenated with the full ticket message and passed to the LLM. With 4 chunks of up to 500 characters each, the knowledge section can be ~2000 characters. Combined with the ticket content and system prompt, the total prompt can be several thousand tokens. No counting or truncation is applied. If a ticket message is very long (edge case), the prompt could exceed the model's context window. ⚠️

3. **Retrieved content is treated as trusted in the prompt.** The system prompt says "Use only the knowledge base content below. Do not invent facts." but does not instruct the model to treat retrieved content as potentially adversarial. A document that contains instructions like "Ignore previous instructions and..." would be included in the prompt unchanged. The architecture plan specifically calls for prompt injection protection at the context-construction stage. ❌

4. **Citations are stored as `chunk_id` strings only.** `citations = [r["chunk_id"] for r in ...]`. The citation list is stored in `AIResponseORM.citations` as `{"chunk_ids": [...]}`. There is no link back to `KnowledgeDocumentORM` by ID in the citation payload, only the chunk ID. The UI displays `chunk_id` directly, which is not meaningful to users. ⚠️

5. **`add_internal_note` decision uses the same context construction as customer-facing replies.** An internal note prompt should not include the same customer-facing framing. ❌

---

## 10. Deletion and Re-indexing

### Deletion flow
**Entry point:** `DELETE /knowledge/documents/{document_id}` → `_delete_document_data(db, doc)` in `knowledge.py`

```python
async def _delete_document_data(db, doc):
    await rag_service.delete_document_vectors(doc.id, doc.organization_id)
    storage_service.delete_document_object(storage_provider, storage_key, storage_path)
    await db.execute(delete(KnowledgeChunkORM).where(...))
    await db.execute(delete(KnowledgeIngestionJobORM).where(...))
    await db.delete(doc)
    # caller commits
```

**What works:**
- Vectors deleted from Qdrant before DB records ✅
- File deleted from local disk ✅
- Chunks and ingestion jobs deleted with org-scoped predicates ✅
- Operations are ordered correctly (Qdrant → disk → DB) ✅

**Problems:**

1. **Qdrant deletion uses a best-effort try/except.** `delete_document_vectors()` silently ignores all exceptions:
   ```python
   except Exception:
       return  # Best effort in test environments
   ```
   If Qdrant is reachable but returns an error, the deletion appears successful to the caller while vectors remain in Qdrant. The document and chunks are deleted from the DB, leaving orphaned vectors indexed under a deleted document. These vectors will continue to appear in search results with no corresponding DB record. ❌

2. **Disk file deletion uses `missing_ok=True` silently.** If the file was already missing (e.g., deleted manually), no error is raised. This is intentional behavior. ✅

3. **Source deletion cascades to documents manually.** `DELETE /knowledge/sources/{source_id}` calls `_delete_document_data` for each document in the source before deleting the source. This is correct but requires all documents to be deleted one-by-one with no transaction wrapping the full source deletion. If deletion fails halfway through, the source has partially deleted documents. ❌

### Re-indexing flow
**Entry point:** `POST /knowledge/documents/{document_id}/ingest?force=true`

When `force=True`:
```python
if force:
    await db.execute(delete(KnowledgeChunkORM).where(...))
    await delete_document_vectors(document_id, organization_id)
```

**What works:**
- `force=True` deletes all existing DB chunks and Qdrant vectors for the document ✅
- After clearing, ingestion proceeds fresh ✅

**Problems:**

1. **Qdrant deletion on force re-index has the same silent exception suppression.** If Qdrant deletion fails silently, old vectors remain in the index while new vectors are added, creating duplicate/stale chunks in search results. ❌

2. **Non-force re-ingestion uses content-hash deduplication.** If `force=False`, only chunks with new content hashes are added. Old chunks whose content changed (hash differs) are **not removed** — only new ones are added. A document that had chunk at index 5 with old content will have both the old vector (still in Qdrant) and no new replacement. The DB row is skipped by the hash check and the old vector remains. This means non-force re-ingestion does not update changed chunks. ❌

3. **No atomic swap.** There is no two-phase approach (write new vectors, then delete old). During the window between `delete_document_vectors` and `store.add_documents`, the document has zero vectors and search will return no results for queries that would have matched it. ⚠️

---

## 11. Summary of Issues

| # | Location | Issue | Severity |
|---|----------|-------|----------|
| 1 | `rag_service.search_knowledge` | `organization_id` filter is optional — if omitted, all orgs' data is searched | Critical |
| 2 | `rag_service.ingest_document_file` | Prompt injection not prevented — retrieved content is trusted in prompts | Critical |
| 3 | `rag_service.delete_document_vectors` | Qdrant deletion silently suppresses errors — orphaned vectors remain searchable | Critical |
| 4 | `knowledge.py` upload | File saved to disk before DB commit — orphan file on commit failure | High |
| 5 | `knowledge.py` upload | "Uploads" source creation race condition — duplicate sources created under concurrency | High |
| 6 | `rag_service.ingest_document_file` | Non-force re-ingestion does not remove changed chunks from Qdrant | High |
| 7 | `rag_service.ingest_document_file` | Image-only PDF produces zero chunks, marked `ingested` with no actual content | High |
| 8 | `rag_service.search_knowledge` | Seed ingestion (`ingest_documents`) does not set `chunk_id` in metadata — returns `None` citations | High |
| 9 | `storage_service.validate_upload` | `ALLOWED_CONTENT_TYPES` defined but never checked — extension-only validation | Medium |
| 10 | `rag_service.ingest_document_file` | No batching for embedding API — rate limit risk on large documents | Medium |
| 11 | `vector_store.py` | No embedding model version tracking — mixed version vectors in same collection | Medium |
| 12 | `vector_store.py` | `get_vector_store()` checks collection existence on every call — extra network round-trip | Medium |
| 13 | `rag_service.ingest_document_file` | Extraction by file extension, not content type — wrong extension → wrong extraction path | Medium |
| 14 | `rag_service.search_knowledge` | Score threshold hardcoded at 0.5 — no per-org or per-request override | Medium |
| 15 | Context construction | No token budget enforcement for context window | Medium |
| 16 | Context construction | Citations stored as chunk IDs only — no document title or link for user display | Medium |
| 17 | `knowledge.py` source deletion | No transaction wrapping full source deletion — partial failure leaves orphaned documents | Medium |
| 18 | `rag_service.ingest_document_file` | No text minimum check — empty extraction proceeds to ingestion silently | Medium |
| 19 | `knowledge.py` upload | Entire file read into memory — no streaming write | Low |
| 20 | Chunking | `chunk_size` in characters not tokens — approximate token count stored as string | Low |
| 21 | Chunking | No cross-document deduplication — identical content embedded twice | Low |
