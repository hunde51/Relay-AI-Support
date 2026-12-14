# 15 — Customer business rules

Branch `recovery/relayai-stabilization`. Follows docs 10–14. Doc 14 (tickets) has already run,
so its ticket and customer-link code is reused; the customer parts move into the new
`app/services/customer_service.py`.

## 1. Audit (before changes, at commit `9b5c97f`)

### Who creates, reads or changes customers

| Place | What it does | Checks |
|---|---|---|
| `api/customers.py` `POST /customers` | Inserts the name/email/company/external_id **as typed** and commits. | Permission `tickets:write`. No validation, no normalisation. A duplicate email hits `uq_customers_organization_email` → **500**. |
| `api/customers.py` `GET /customers` | Returns all of the organization's customers as a plain list. | Any member. `search` unbounded, no pagination. |
| `api/customers.py` `GET /customers/{id}`, `/tickets`, `/timeline` | Profile; all tickets (unpaginated); the last 50 events. | Any member; organization-scoped, 404 otherwise. |
| `widget_service.upsert_customer` | Widget visitors: find by lowercased email or insert and **commit**; retries the select after an IntegrityError. Also used by `/v1` (doc 14). | No email validation in the widget (pydantic `EmailStr` on the widget schema only). Never updates an existing customer. |
| `email_service._upsert_customer` | Gmail/Outlook senders: exact email match or insert + flush. | No race handling (a concurrent poll → IntegrityError, the email is retried on the next poll). |
| `api/external.py` `POST /v1/tickets` | Optional `customer_email`/`customer_name` (doc 14) → `widget_service.upsert_customer`. | Email validated with `identity.validate_email`. Customer has no environment, so a test key's customer is the production customer. |
| `ticket_service.crud._check_customer` | Portal `customer_id` on ticket create must belong to the organization (doc 14). | No environment check; merged/erased states don't exist yet. |
| `tool_service` / `ai_engine/agents.py` | Read the customer and their tickets for the AI. | Organization ownership checked (doc 9). Read only. |

**References to `customers.id`:** `tickets.customer_id` (FK, indexed), `ticket_messages.sender_customer_id`
(FK), `TicketEventORM.metadata.customer_id` (doc 14 actor metadata, plain JSON).

**Permissions:** reads for every member; create uses `Permission.TICKETS_WRITE` (admin, developer).
There are no update/delete endpoints. API scopes `customers:read`/`customers:write` exist in
`api_scopes.py` but are **reserved** (refused at key creation); a legacy key fixture in
`test_api_keys.py` carries `customers:write`, which is inert today.

**Frontend:** `client.ts` `api.customers.list/get/getTickets/getTimeline` expects plain arrays;
`customers.tsx` (list + search), `customers.$id.tsx` (profile + tickets), `tickets.$id.tsx`
(customer card via `useCustomer`). The command palettes only mention customers in a placeholder.
`routes/_public/docs/authentication.tsx` lists `customers:*` as reserved.

### Known gaps: confirmed / corrected

| Gap | Finding |
|---|---|
| C1 duplicate → 500 | **Confirmed** for the portal and the email upsert. **Corrected** for the widget: doc 14 already made `upsert_customer` race-safe (rollback + re-select), but it commits on its own. |
| C2 email not normalised | **Partly fixed by doc 14:** widget and `/v1` trim + lowercase; `/v1` validates. **Still open:** the portal stores raw input (`Alice@X.com` and `alice@x.com` are two customers), the email channel only lowercases (no trim, no validation), and existing rows were never normalised. |
| C3 lifecycle | **Confirmed.** No update, merge, archive or erase. |
| C4 widget identity | **Confirmed.** A visitor can type any email and the ticket is linked to that customer. The widget only shows the visitor their own ticket (session token), so no data of the other customer is exposed through the widget. |
| C5 environment | **Confirmed.** Tickets have `environment`, customers don't. |
| C6 external_id | **Confirmed.** Not unique, not trimmed, no lookup. |
| C7 lists | **Confirmed.** |
| C8 fields | **Partly fixed:** Gmail already parses the display name (`_display_name`) and Outlook uses the Graph `name`. **Still open:** no length/field validation, `metadata` can't be set through any API, and legacy rows created before the fix may hold `Name <email>` as the name. |
| C9 closure | **Confirmed.** `knowledge_service.purge_closed_organizations` only purges knowledge. |
| C10 permissions | **Confirmed.** |
| Tickets can't link | **Corrected:** doc 14 added portal `customer_id` and `/v1` `customer_email`; there is no environment check and no way to change a ticket's customer. |

### Additional findings

- `upsert_customer` (widget) and `_upsert_customer` (email) are two copies of the same logic with
  different normalisation; `/v1` imports the widget one.
- `email_service.ingest_inbound_email` commits the new customer before the ticket transaction; if
  the ticket then fails (ticket limit), the customer stays — acceptable (it is a real contact).

## 2. Decisions

The spec's defaults were applied without stopping; these are the choices it left open.

| # | Decision | Why |
|---|---|---|
| D1 | Customer rule errors reuse the ticket error envelope and handler (`CustomerRuleError` subclasses `TicketRuleError`): `{"detail": {code, message, …, request_id}}`. The 422 `validation_error` envelope now also covers `/customers…` and `/v1/customers…`. | One error format; no new handler. |
| D2 | `POST /v1/customers` and the `/v1/tickets` `customer` object **fill empty fields** (external_id, company, metadata, name) of an existing customer; they never overwrite. The widget and email fill only an empty name. | An API caller linking its own id to a customer the widget created is the normal case; overwriting is what the spec forbids. |
| D3 | A `customer_id` given with a ticket (portal create, `/v1` create, PATCH) must be in the same organization **and environment**, and not erased (422 `invalid_customer`). A merged id is stored as its target. An archived customer linked this way is reactivated (audit `customer.reactivated`). | Spec Stage 4 + "new tickets can still link them (and reactivate them)". |
| D4 | `PATCH /tickets/{id}` accepts `customer_id` (null unlinks); it writes a `customer_changed` ticket event and the usual `ticket.updated` webhook (`change: fields`). | Spec Stage 4. |
| D5 | Erasing a customer also erases every customer merged into it (same person, old emails). Merged records point at the erased record afterwards; they never match again. | Otherwise erasure would leave the person's other addresses behind. |
| D6 | Erase, merge and archive refuse merged or erased customers with 409 `customer_merged` (with `merged_into_id`) / `customer_erased`. Repeating a merge of the same pair → 200 (`already_merged: true`); repeating an erase → 204. | Spec "idempotent if repeated". |
| D7 | Merging flattens chains: customers already merged into the source are re-pointed to the target, so `merged_into_id` is always one hop. Lookup still follows up to 10 hops for safety. | Constant-time resolution. |
| D8 | Merge locks both customers `FOR UPDATE` in id order; update/archive/erase lock their row. Parallel merge + edit end consistent (edit first then merge, or merge first then 409). | Spec concurrency test. |
| D9 | The merged target's metadata is `{**source, **target}` (target wins per key); name/company/external_id are filled only when empty. | "Keep the target's fields, fill its empty fields from the source." |
| D10 | `GET /customers/{id}/timeline` keeps a default of 50 per page (the old fixed limit); lists and customer tickets default to 25. | Same first page as before for timeline callers. |
| D11 | List `ticket_count` / `last_ticket_at` count tickets of every environment linked to the customer (customers and their tickets share an environment, so in practice they match). | Simple aggregate. |
| D12 | Email channel: a sender address that fails validation is recorded in `email_messages` with no ticket and logged, like the ticket-limit case (doc 14 D8). | The poller must not retry it forever. |
| D13 | Gmail/Outlook display names use `email.utils.parseaddr`; an empty name or one equal to the address becomes the part before `@` (central `clean_name`). | Spec C8. |
| D14 | The migration does not clip existing names/companies longer than 200 characters (limits apply to new writes). It does strip `<address>` suffixes and fill empty names. | No lossy rewrite of stored data beyond the spec. |
| D15 | Duplicate rows found by the migration are merged into the oldest without filling its empty fields (unlike the API merge). | Filling external_id during the migration could collide with a third row; the audit entry lists every merge for follow-up. |
| D16 | The migration's downgrade refuses when merged records share an email with their target (always the case after a normalisation merge) — exactly the "would fail" rule in the spec. | Spec Stage 2.7. |
| D17 | Frontend: list pagination, status filter, status badge, archive/unarchive on the profile and a link from a merged record to its target. Merge and erase have no UI yet (portal API only, admin). | Spec asks for the contract change; destructive actions stay API-only until there is a confirmation design. |
| D18 | **Pre-existing bug fixed** (found by the new concurrency test): `usage_service.get_or_create_record` raced on the first `/v1` calls of a period (IntegrityError → 500) and `increment_api_requests` was a read-modify-write that lost counts. Now `INSERT … ON CONFLICT DO NOTHING` + atomic `UPDATE`. | A burst of `/v1` calls in a new month returned 500s. |

## 3. What was implemented

### Stage 2 — identity and data model
- `app/core/customer_policy.py`: statuses (active, archived, merged, erased), environments, field limits
  (name 1–200, company ≤ 200, external_id 1–255, metadata object ≤ 16 KB), `clean_email` (via
  `identity.validate_email`), `clean_name`, `clean_external_id`, `clean_metadata`, error codes.
- `CustomerORM`: `environment`, `status`, `merged_into_id` (FK customers), `archived_at`, `erased_at`;
  partial unique indexes `uq_customers_org_env_email` (live rows) and `uq_customers_org_env_external_id`
  (active/archived with an external id); CHECKs on status, environment and merged_into_id; index
  `(organization_id, status)`.

### Stage 3 — safe creation from every entry point
- `customer_service.resolve_or_create`: external_id → email → merged record's target;
  `customer_identity_conflict` when they disagree; `INSERT … ON CONFLICT DO NOTHING RETURNING id`, then
  re-match (safe under parallel requests on PostgreSQL); never commits; reactivates archived customers;
  never overwrites data.
- Widget (`widget_service`): resolver with environment production; the ticket's first event carries
  `identity_verified: false`. The old `upsert_customer` copy is gone.
- Email (`email_service.ingest_inbound_email`): resolver with source `email_gmail`/`email_outlook`; the old
  `_upsert_customer` is gone; From headers parsed with `parseaddr`.
- Portal `POST /customers`: same validation; an existing email/external_id (or a merged record of that
  email) → 409 `customer_exists` with the existing id.

### Stage 4 — tickets ↔ customers
- `ticket_service.create_ticket_idempotent` validates the link with `customer_service.resolve_link`
  (organization + environment, not erased, merged → target).
- `/v1/tickets`: `customer_id` or `customer {email, name, external_id}` (resolved in the key's environment);
  both → 422. `customer_email`/`customer_name` (doc 14) still accepted as a shorthand.
- `PATCH /tickets/{id}` `customer_id` (D4).

### Stage 5 — lifecycle
- `PATCH /customers/{id}`: name, email, company, external_id, metadata; 409 `customer_exists` on a clash
  (checked, and caught again from the unique index); audit `customer.email_changed` with old/new email
  **fingerprints** (`audit_service.email_fingerprint`), never the addresses.
- `POST /customers/{id}/merge {source_customer_id}` (admin): one transaction, tickets and customer messages
  moved, source → merged, chains flattened, audit `customer.merged`, idempotent.
- `POST /customers/{id}/archive` / `unarchive` (admin, developer).
- `DELETE /customers/{id}` (admin): name "Erased customer", email `erased+<id>@invalid`, company,
  external_id and metadata cleared, `erased_at`; tickets/messages stay linked; audit `customer.erased`
  (email fingerprint); 204, repeat 204.
- Closure: `customer_service.erase_closed_organizations` (organizations closed for 30 days, the same rule as
  the knowledge purge via the new shared `knowledge_service.closed_organization_ids`) runs in the existing
  5-minute maintenance beat; audit `customers.organization_erased`.

### Stage 6 — lists
- `GET /customers`: `{items, total, page, page_size, pages}`; `page`, `page_size` 1–100 (25), `search`
  ≤ 200 on name/email/company/external_id, `status` (active | archived | merged | erased | all; default
  active), `environment` (default production), `sort` (created_at_desc | created_at_asc | name_asc).
- `GET /customers/{id}/tickets` and `/timeline`: same paginated shape.
- Every customer response adds `metadata`, `environment`, `status`, `merged_into_id`, `archived_at`,
  `erased_at`, `ticket_count`, `last_ticket_at`.

### Stage 7 — permissions and external API
- `Permission.CUSTOMERS_WRITE` (admin, developer) and `Permission.CUSTOMERS_ADMIN` (admin) in `rbac.py`;
  `TICKETS_WRITE` no longer covers customers. Matrix test extended.
- `customers:read` / `customers:write` grantable (`api_scopes.py`). `/v1/customers` list/get/create/update in
  the key's organization and environment, every call written to the request log with its error code.
  No merge or erase over the API.
- The migration strips `customers:*` from existing keys (audit `api_key.scopes_stripped`).
- Public docs: `authentication.tsx` scope table, `api-reference.tsx` customer section and `/v1/tickets`
  customer fields.

## 4. Endpoints and error codes

| Endpoint | Status / codes |
|---|---|
| `GET /customers` | 200 paginated (**contract change**: was a plain array). 422 `validation_error`. |
| `POST /customers` | 201. 409 `customer_exists` (+`customer_id`); 422 `invalid_email`, `validation_error`. `customers:write`. |
| `GET /customers/{id}` | 200 (any status); 404 `customer_not_found`. |
| `PATCH /customers/{id}` | **New.** 200; 409 `customer_exists`, `customer_merged`, `customer_erased`; 422. `customers:write`. |
| `POST /customers/{id}/merge` | **New.** 200 (+`merge` summary); 404; 409 `customer_merged` / `customer_erased`; 422 `invalid_merge`. `customers:admin`. |
| `POST /customers/{id}/archive`, `/unarchive` | **New.** 200; 409 for merged/erased. `customers:write`. |
| `DELETE /customers/{id}` | **New.** 204 (repeat 204); 404. `customers:admin`. |
| `GET /customers/{id}/tickets`, `/timeline` | 200 paginated (**contract change**). |
| `POST /tickets`, `PATCH /tickets/{id}` | `customer_id` → 422 `invalid_customer` (other org/env, erased, unknown). |
| `GET /v1/customers`, `GET /v1/customers/{id}` | **New.** `customers:read`; 404 outside the key's org/env. |
| `POST /v1/customers` | **New.** `customers:write`; 201 created / 200 existing; 409 `customer_identity_conflict`; 422. |
| `PATCH /v1/customers/{id}` | **New.** `customers:write`; same codes as the portal PATCH. |
| `POST /v1/tickets` | `customer_id` or `customer` object; 422 `invalid_customer`. |

## 5. Migration `f3a4b5c6d7e8_customer_business_rules` (revises `e2f3a4b5c6d7`)

**Upgrade** (no row deleted):
1. Adds `environment` (default production), `status` (default active), `merged_into_id` (FK
   `fk_customers_merged_into_id`), `archived_at`, `erased_at`.
2. Drops `uq_customers_organization_email` first (lowercasing can make two rows equal), then normalises:
   email `lower(btrim())`; external_id and company trimmed, blank → NULL; a trailing `<addr@…>` removed
   from names; empty names / names equal to the email → the part before `@`.
3. Duplicates → merged into the oldest (`created_at`, then id): per (organization, environment, email),
   then per external_id among the remaining live rows. Their `tickets.customer_id` and
   `ticket_messages.sender_customer_id` move to the kept customer; each merge is an audit entry
   `customer.merged_by_migration` (source id, tickets/messages moved). Counts are logged:
   `customers: merged N duplicate emails and M duplicate external ids`.
4–6. Partial unique indexes `uq_customers_org_env_email`, `uq_customers_org_env_external_id`; index
   `ix_customers_org_status`; CHECKs `ck_customers_status`, `ck_customers_environment`,
   `ck_customers_merged_into`.
7. Removes `customers:read` / `customers:write` from every API key's stored scopes (audit
   `api_key.scopes_stripped` per key; count logged).

**Downgrade:** refuses with a clear `RuntimeError` (nothing changed) when erased customers exist or an
email is used more than once in an organization (test/production pairs, merged records); otherwise
restores `uq_customers_organization_email` and drops everything the upgrade added. Normalised values stay;
stripped scopes are not restored.

**Verified on a throwaway PostgreSQL database** (created and dropped by the script) with seeded legacy
rows — a case/space email duplicate, an external_id duplicate, `"Name <addr>"`, empty and email-like
names, a blank external_id, tickets and a customer message on the duplicates, an API key holding
`customers:write`: **31/31 checks passed** — upgrade from the previous head; logged counts (1 email merge,
1 external-id merge, 1 key stripped); no row deleted; values normalised; both duplicates merged into the
oldest with tickets and the message moved; audit rows written; scopes stripped; live duplicate
email/external_id, bad status/environment and inconsistent `merged_into_id` refused; the same email allowed
in the test environment; `alembic check` clean for customers (only the existing
`ix_api_request_logs_request_id` drift); downgrade refused while emails are shared and while erased rows
exist, with nothing changed; after clearing those on the throwaway DB, downgrade restored the old
constraint and re-upgrade succeeded.

**Dev database** (`relayaisupport_db`): **applied** on 2026-12-14 after a backup at `~/relayai_before_f3a4.dump`. Logged: 0 duplicate emails, 0 duplicate external ids merged; 0 keys stripped. Row counts unchanged (0 customers, 4 tickets, 2 API keys, 3 audit entries). The 5 new columns, 3 CHECKs and 3 indexes exist; `uq_customers_organization_email` is gone. `alembic current` = `f3a4b5c6d7e8 (head)`; `alembic check` shows only the existing `ix_api_request_logs_request_id` drift.
Read-only preview of the dev database: 0 customers, 0 duplicates after normalisation, 0 keys with
`customers:*` scopes — applying it there only changes the schema.

## 6. Verification

- `tests/test_customer_rules.py` (new, 33 tests):
  - identity: normalised email and 409 `customer_exists` with the id; 8 invalid-input cases → 422
    envelope; external_id uniqueness, matching order, both `customer_identity_conflict` cases, empty
    external_id/company filled; test vs production separate;
  - entry points: widget reuses the customer without overwriting and marks `identity_verified: false`;
    Gmail and Outlook ingest reuse it without overwriting; display names parsed (quoted, bare address);
    an invalid sender recorded and not retried; archived customer reactivated (audit); erased email →
    new customer; merged customer resolves to its target (portal link, widget, `/v1`);
  - ticket links: portal valid / other org / test env / unknown / erased; unlinked allowed; `/v1`
    `customer` object in the key's environment, `customer_id` env check, both given → 422, doc 14
    shorthand; PATCH ticket customer with event and permissions;
  - lifecycle: update conflicts, email-change audit with fingerprints only; merge moves tickets and
    messages, fills empty fields, idempotent, flattens chains; merge refusals (self, other env, other
    org, developer, already merged, editing a merged customer); archive / unarchive / list filters;
    erase clears personal data, keeps tickets, erases merged records, idempotent, audit without the
    address, refuses later edits; closure purge erases all environments of the closed organization only;
  - lists: pagination, defaults, 3 sorts, search on company/external_id/email, 6 invalid parameters →
    422, `ticket_count`/`last_ticket_at`; customer tickets and timeline pagination;
  - permissions: viewer read-only, developer cannot merge/erase, admin can;
  - `/v1`: scopes enforced, create 201/200, org and environment scoping, PATCH, invalid email, no
    merge/erase routes, request log entries with error codes;
  - isolation: all 9 portal customer endpoints answer 404 for another organization's customer (both
    merge directions); list and search never show it; it is unchanged.
- PostgreSQL concurrency tests (`tests/test_auth_postgres_concurrency.py`, opt-in, 3 consecutive green
  runs of the whole module):
  - 8 parallel `POST /v1/customers` with differently-cased emails → one customer (one 201, seven 200);
    8 parallel `/v1/tickets` with the same `customer` object → one customer; `api_requests` counted
    exactly (found and fixed the usage-record race, D18);
  - merge and edit of the source at the same time → consistent (merge always wins the row; the edit is
    either applied first and carried over, or refused with 409 `customer_merged`);
  - two merges of one source into different targets → exactly one 200, one 409.
- Existing tests changed (contract changes):
  - `test_phase2.py::test_customer_crud`, `::test_customer_tickets_and_timeline` — lists are paginated.
  - `test_api_keys.py::test_unknown_and_reserved_scopes_rejected` — `customers:*` are grantable now.
  - `test_api_keys.py::test_legacy_relay_keys_keep_working_until_expiry` — the legacy fixture used
    `customers:write` as an inert reserved scope; it now uses `webhooks:write` (still reserved), because
    the migration strips `customers:*` from stored keys.
  - `test_org_rbac.py::test_permission_matrix` — extended with customer read/write/admin per role.
- Frontend: `tsc` — the 4 errors that exist at HEAD, no new ones. ESLint (default formatter) on the
  changed files: no new findings versus the pre-doc-14 baseline (client.ts 24 = 24, queries.ts 30 < 42,
  customers.tsx 2 < 3, customers.$id.tsx 16 < 18, docs pages 0); all findings in these files are
  `prettier/prettier`.
- Full backend suite with live PostgreSQL and Redis opt-ins: **584 passed, 9 skipped, 0 failed** (2026-12-14). Before this change: 548 passed; +33 customer rule tests, +3 PostgreSQL concurrency tests. The 9 skips are the same opt-in infrastructure tests as in docs 12–14.

## 7. Remaining limitations

- **Widget identity is unverified.** A visitor can still type any email; the ticket links to that
  customer (marked `identity_verified: false`) and the widget only shows the visitor their own ticket.
  Real verification (magic link / signed identity from the customer's site) is future work.
- **Erasure does not rewrite history:** ticket message bodies, ticket titles/descriptions and
  `email_messages` (from/to addresses, bodies) keep whatever personal data the customer wrote. Audit
  entries only hold email fingerprints.
- Merge and erase have no portal UI yet (admin API only).
- Merging moves tickets without per-ticket `customer_changed` events (the merge is one audit entry with
  counts).
- The email channel still treats the From address as the identity (no SPF/DKIM check).
- `ticket_count` is computed per request with a grouped subquery; fine at current sizes, may need a
  counter column for very large organizations.
- Webhooks do not carry customer events (no `customer.*` webhook names exist).

## 8. Status

`IMPLEMENTATION_STATUS.md`: new **Customer management** entry; API key management and Usage tracking
entries updated; update line added. Migration `f3a4b5c6d7e8` is applied to the dev database (2026-12-14).
