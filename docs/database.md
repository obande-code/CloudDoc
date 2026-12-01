# CloudDoc — Database Design

- **Engine:** PostgreSQL 16
- **Access layer:** SQLAlchemy 2.x ORM + repositories, psycopg 3 driver
- **Migrations:** Alembic (`migrations/`)
- **Status:** Implemented for v0.1 (multipart bytes in PostgreSQL; direct uploads in object storage)

This document explains the schema that the API actually runs on and the rules that keep it
consistent. The endpoint contract lives in [api-capabilities.md](./api-capabilities.md).

---

## 1. Connection and configuration

| Setting | Default (local) |
|---|---|
| `CLOUDDOC_DATABASE_URL` | `postgresql+psycopg://clouddoc:clouddoc@127.0.0.1:5432/clouddoc` |
| `CLOUDDOC_DATABASE_POOL_SIZE` | `5` |
| `CLOUDDOC_DATABASE_MAX_OVERFLOW` | `5` |
| `CLOUDDOC_DATABASE_ECHO` | `false` |

Every connection is opened with `timezone=UTC`, so `timestamptz` values serialize identically
whether they were just written or re-read.

The application never creates tables at startup. Schema changes go through Alembic and are applied
as a deploy step. Tests build the schema from the same metadata against `clouddoc_test` and
truncate between cases.

---

## 2. Entity relationships

```mermaid
erDiagram
    USER ||--o{ MEMBERSHIP : has
    PROJECT ||--o{ MEMBERSHIP : grants
    USER ||--o{ PROJECT : owns
    USER ||--o{ DOCUMENT : uploads
    PROJECT ||--o{ DOCUMENT : contains
    DOCUMENT ||--|| DOCUMENT_METADATA : has
    DOCUMENT ||--o{ VALIDATION_RESULT : produces
    DOCUMENT ||--o{ STATUS_EVENT : logs
    USER ||--o{ IDEMPOTENCY_KEY : scopes
    PROJECT ||--o{ IDEMPOTENCY_KEY : scopes
```

- A project always has an **owner** (`projects.owner_id`) and a membership row for that owner with
  role `owner`.
- Membership is the authorization unit: `(project_id, user_id)` is the primary key, and project
  roles are `owner`, `editor`, `viewer`.
- A document belongs to exactly one project and one uploader. Metadata is 1:1; validation results
  and status events are 1:N and append-only.
- Deleting a project or document is a soft operation. Child metadata/validation/event rows cascade
  only if a document row is ever hard-deleted by maintenance.

---

## 3. Tables

### `users`

| Column | Type | Notes |
|---|---|---|
| `id` | `uuid` | PK |
| `email` | `varchar(320)` | unique; stored lowercase (`ck_users_email_lowercase`) |
| `name` | `varchar(120)` | |
| `password_hash` | `varchar(255)` | PBKDF2-SHA256 |
| `role` | `varchar(20)` | `admin` \| `member` |
| `is_active` | `boolean` | default `true` |
| `created_at` | `timestamptz` | |

### `projects`

| Column | Type | Notes |
|---|---|---|
| `id` | `uuid` | PK |
| `name` | `varchar(120)` | unique per owner while active (partial index) |
| `description` | `text` | nullable |
| `owner_id` | `uuid` | FK `users.id`, `ON DELETE RESTRICT` |
| `validation` | `jsonb` | `{"required_fields": [...]}` |
| `is_archived` | `boolean` | |
| `created_at`, `updated_at` | `timestamptz` | |

### `memberships`

| Column | Type | Notes |
|---|---|---|
| `project_id` | `uuid` | PK part, FK `projects.id` `ON DELETE CASCADE` |
| `user_id` | `uuid` | PK part, FK `users.id` `ON DELETE CASCADE` |
| `role` | `varchar(20)` | `owner` \| `editor` \| `viewer` |
| `created_at` | `timestamptz` | |

### `documents`

| Column | Type | Notes |
|---|---|---|
| `id` | `uuid` | PK |
| `project_id` | `uuid` | FK `projects.id` `ON DELETE RESTRICT` |
| `uploaded_by` | `uuid` | FK `users.id` `ON DELETE RESTRICT` |
| `filename` | `varchar(255)` | sanitized on ingest |
| `mime_type` | `varchar(255)` | validated against magic bytes |
| `size_bytes` | `bigint` | check `>= 0`; null while a direct upload is pending |
| `checksum` | `varchar(80)` | `sha256:<hex>`; null until the object is confirmed |
| `content` | `bytea` | null for object-backed documents; set by multipart ingest |
| `storage_key` | `varchar(512)` | object key for direct uploads |
| `storage_bucket` | `varchar(255)` | bucket that holds the object |
| `etag` | `varchar(128)` | storage ETag recorded at confirmation |
| `upload_expires_at` | `timestamptz` | end of the presigned upload window; indexed |
| `status` | `varchar(20)` | one of the eight lifecycle states, check-constrained |
| `revision` | `integer` | starts at 1, incremented by every transition |
| `deleted_at` | `timestamptz` | soft-delete marker |
| `created_at`, `updated_at` | `timestamptz` | |

### `document_metadata`

1:1 with `documents`; `document_id` is both PK and FK. Holds `revision`, extraction `status`
(`pending` \| `complete` \| `failed`), `extractor_version`, and a `jsonb` `data` payload.

### `validation_results`

Append-only per document: `rule`, `outcome` (`pass` \| `fail` \| `error`), `reason_code`,
`observed` JSON, `created_at`.

### `status_events`

Append-only audit trail: `from_status` (nullable for creation), `to_status`, `actor_id`
(nullable = system), `reason_code`, `revision`, `created_at`.

### `idempotency_keys`

Scoped key (`user:project:client-key`), cached `response_status`/`response_body` JSON, and
`expires_at` (24 h). A primary-key conflict prevents two first-time requests from both writing.

### `refresh_tokens`

| Column | Type | Notes |
|---|---|---|
| `id` | `uuid` | PK |
| `family_id` | `uuid` | one family per login; shared by every rotation |
| `user_id` | `uuid` | FK `users.id` `ON DELETE CASCADE` |
| `token_hash` | `varchar(64)` | unique SHA-256 of the opaque token; plaintext is never stored |
| `expires_at` | `timestamptz` | 7 days by default |
| `rotated_at`, `revoked_at` | `timestamptz` | single-use markers |
| `replaced_by_id` | `uuid` | FK to the successor token (`ON DELETE SET NULL`) |
| `created_at` | `timestamptz` | |

Rotation locks the row with `SELECT … FOR UPDATE`. Presenting a rotated/revoked token revokes the
whole family and the revocation is committed even though the request returns `401`.

### `access_token_revocations`

| Column | Type | Notes |
|---|---|---|
| `jti` | `varchar(64)` | PK, from the access-token claim |
| `user_id` | `uuid` | FK `users.id` `ON DELETE CASCADE` |
| `expires_at` | `timestamptz` | the token's own expiry; rows need no indefinite retention |
| `revoked_at` | `timestamptz` | when logout was processed |

Checked on every authenticated request; logout is idempotent via `ON CONFLICT DO NOTHING`.

---

## 4. Indexes and why they exist

| Index | Purpose |
|---|---|
| `uq_users_email` | Login and registration lookup; unique invariant |
| `uq_projects_owner_name_active` (partial, `lower(name)`, `WHERE NOT is_archived`) | FR-PROJ-04 duplicate-name guard that also survives races; archived names can be reused |
| `ix_projects_owner_created_at` | Owner-scoped project listing |
| `ix_memberships_user_id` | "Projects I belong to" and membership checks (the composite PK covers `project_id` lookups) |
| `ix_documents_project_created_at` | Default document list (`ORDER BY created_at DESC`) |
| `ix_documents_project_status` | Status-filtered lists and processing dashboards |
| `ix_documents_project_checksum` | Future checksum dedupe and integrity lookups |
| `ix_status_events_document_id` (`document_id, id`) | History paging in insertion order |
| `ix_validation_results_document_id` (`document_id, id`) | Validation detail retrieval |
| `ix_idempotency_keys_expires_at` | Scheduled cleanup of expired replay records |
| `ix_refresh_tokens_user_family` | Revoking one session family and auditing a user's sessions |
| `ix_refresh_tokens_expires_at` | Scheduled cleanup of expired refresh tokens |
| `ix_access_token_revocations_expires_at` | Scheduled cleanup of expired denylist rows |

No index is added to `documents.content`; it is never searched.

---

## 5. Transaction boundaries

`app/api/deps.py::get_session` owns the unit of work:

```python
session = session_factory()
try:
    yield session
    session.commit()
except Exception:
    session.rollback()
    raise
finally:
    session.close()
```

- One session and one transaction per request. Endpoints share the same session through FastAPI's
  dependency cache, including `get_current_user`.
- Repositories only `add`, mutate and `flush`; they never commit. Services never commit either.
- A domain error (`AppError`), validation failure, or unexpected exception rolls everything back,
  so a rejected request cannot leave a half-written document, membership or audit event.
- **Upload** writes the document, metadata row, validation results and first status event in one
  transaction. The response is only returned after commit.
- **Project archive** transitions every active document and marks the project archived in one
  transaction.
- **Owner mutations** load the project with `SELECT … FOR UPDATE`, serializing add/update/remove
  member and archive operations so the last-owner check cannot race.
- **Membership** and **project name** invariants are also enforced by unique indexes; the service
  translates an `IntegrityError` into the documented `409` code.

Isolation is PostgreSQL's default `READ COMMITTED`; the explicit row locks cover the checks that
span multiple rows, and the unique indexes cover the rest.

---

## 6. Migration workflow

```bash
export CLOUDDOC_DATABASE_URL="postgresql+psycopg://clouddoc:clouddoc@127.0.0.1:5432/clouddoc"

uv run alembic upgrade head          # apply
uv run alembic revision --autogenerate -m "add processing_jobs"
uv run alembic check                 # CI: fail if models and migrations diverge
uv run alembic downgrade -1          # roll back one revision
```

The initial revision is `migrations/versions/5fc094a29cd2_initial_schema.py` and contains every
table, check constraint, partial index and foreign key described above. `alembic check` is part of
verification, so a model change without a migration is caught before review.

## 7. Deferred

- Moving `documents.content` to S3-compatible object storage behind `storage_key` (T-026).
- Checksum dedupe on re-upload (T-033) — the lookup index is already present.
- Restricting the application role to `INSERT`-only on `status_events` and `validation_results` at
  the grant level; today append-only behaviour is enforced by the code path.
- Partitioning `status_events` and `validation_results` once volume justifies it.
