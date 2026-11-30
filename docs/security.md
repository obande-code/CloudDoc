# CloudDoc — Security Notes and Threat Model

- **Scope:** API process, PostgreSQL data, and the identity/authorization paths of v0.1
- **Status:** Implemented controls are marked below and covered by `tests/test_security.py`
- **Related:** [API capabilities](./api-capabilities.md) · [Database](./database.md) · [Architecture](./architecture.md)

This document records what CloudDoc protects, which threats were considered, how each is
mitigated today, and which risks remain accepted or deferred. It is written to be reviewed
alongside a change to authentication, authorization, rate limiting, or configuration.

---

## 1. Assets and trust boundaries

| Asset | Where it lives | Why it matters |
|---|---|---|
| Password hashes | `users.password_hash` | Offline cracking if the database leaks |
| Signing secret | `CLOUDDOC_SECRET_KEY` environment | Forging access tokens for any account |
| Project and document data | PostgreSQL (`projects`, `documents`, …) | Tenant isolation; the product's core promise |
| Audit trail | `status_events`, `validation_results` | Non-repudiation of processing outcomes |
| Access tokens | Client-side bearer header | Impersonation until expiry |

```mermaid
flowchart LR
    C[Client] -->|HTTPS + Bearer JWT| API[API process]
    API -->|SQL, pooled connection| PG[(PostgreSQL)]
    OP[Operator / secret store] -->|env vars at deploy| API
    API -->|JSON logs, no secrets| LOG[(Logs)]
```

Trust boundaries:

1. **Client → API.** Everything in the request is untrusted: headers, body, filename, MIME type,
   token contents, and `X-Forwarded-For`.
2. **API → PostgreSQL.** The API is trusted, but every query is still scoped by the authenticated
   user's membership rather than by a client-supplied project or owner ID.
3. **Operator → API.** Configuration and secrets are trusted input and validated at startup.
4. **API → logs.** Logs are lower-trust storage; they must not contain credentials or tokens.

---

## 2. Threat model (STRIDE)

| # | Threat | STRIDE | Control in this codebase | Verified by |
|---|---|---|---|---|
| 1 | Password database theft leads to cracking | Information disclosure | PBKDF2-HMAC-SHA256, 600 000 iterations, 128-bit random per-password salt; hashes carry their cost and are upgraded on login | `test_password_hashes_are_salted_and_verifiable`, `test_registration_persists_only_a_password_hash` |
| 2 | Credential stuffing / brute force | Spoofing | Generic `INVALID_CREDENTIALS`, decoy-hash timing equalization, per-`(IP, email)` failure window, `429` + `Retry-After` | `test_login_failures_do_not_reveal_whether_an_account_exists`, `test_failed_logins_are_throttled_for_the_client` |
| 3 | Account enumeration via registration or login | Information disclosure | Login is indistinguishable for unknown email vs wrong password; registration deliberately reveals `EMAIL_TAKEN` (unique email is part of the contract) | same as #2 |
| 4 | Token forgery or tampering | Spoofing | HS256 signature with the deployment secret, `iss`/`aud` validation, required claims, expiry check, algorithm pinned to HS256 | `test_token_signed_with_a_foreign_secret_is_rejected`, `test_tampered_token_is_rejected`, `test_unsigned_token_is_rejected` |
| 5 | Stolen token used after account deactivation | Elevation of privilege | The user row is re-read on every request and `is_active` is checked; tokens are never trusted for identity or role | `test_inactive_account_cannot_log_in_or_use_an_existing_token` |
| 6 | Cross-tenant access by guessable IDs | Elevation of privilege | Access is resolved from `memberships`; non-members receive `404`, not `403`, so IDs do not confirm existence | `test_non_members_cannot_reach_a_project_or_its_documents` |
| 7 | Role escalation through request body or JWT claim | Tampering | Roles come from membership rows; the `role` claim is informational only; owner-only mutations re-check the role and lock the project row | `test_viewer_can_read_but_not_write_documents`, identity/project suites |
| 8 | Resource exhaustion by request floods | Denial of service | Per-IP sliding-window limits on general traffic, registration and failed logins; uploads are size-capped before parsing | `test_general_rate_limit_rejects_a_burst`, `test_registration_is_throttled_per_client` |
| 9 | Information leakage in errors | Information disclosure | One error envelope, generic `INTERNAL_ERROR`, no tracebacks or driver messages, `request_id` for correlation | `test_unexpected_errors_are_generic`, `test_validation_failures_do_not_echo_credentials` |
| 10 | Deployment with a known/default signing key | Spoofing | Startup rejects the default key, keys shorter than 32 characters, and `debug` outside local/test | `test_production_refuses_a_default_or_short_secret`, `test_production_refuses_debug_mode` |
| 11 | Spoofed client IP bypasses limits | Repudiation | `X-Forwarded-For` is ignored unless `CLOUDDOC_TRUST_FORWARDED_FOR=true` and a trusted proxy overwrites it | `app/core/rate_limit.py` |

Out of scope for this milestone: malware scanning of uploaded files, content-level document
confidentiality beyond transport/storage encryption, and insider access to the database.

---

## 3. Authentication and credential storage

Registration (`POST /api/v1/auth/register`) creates a `member` account. Passwords must be at least
10 characters and contain a letter and a digit; the policy is enforced in
`app/services/users.py::validate_password`, outside the schema, so its error code
(`PASSWORD_TOO_WEAK`) is part of the API contract.

Hashing rules:

- Algorithm and cost are stored with the hash:
  `pbkdf2_sha256$<iterations>$<salt-hex>$<digest-hex>`.
- Comparison uses `hmac.compare_digest`; malformed or downgraded hashes fail closed.
- `password_needs_rehash` upgrades a hash transparently on the next successful login when the
  stored cost differs from the current one.
- Plaintext passwords are never logged, never returned, and never stored. Pydantic validation
  errors do not echo the submitted value.

Login (`POST /api/v1/auth/login`) verifies the password even when the email is unknown, using a
per-process decoy hash, so response timing does not disclose whether an account exists. Inactive
accounts fail with the same `INVALID_CREDENTIALS` response.

---

## 4. Authorization model

Two layers, both server-side:

1. **Platform role** (`users.role`: `admin` | `member`). `admin` may read any project; it is not
   implied by any request field or token claim.
2. **Project membership** (`memberships.role`: `owner` | `editor` | `viewer`). Every project- and
   document-scoped endpoint resolves the resource through
   `app/services/access.py::project_for_user` / `document_for_user`, which loads the membership
   row and enforces the minimum role.

Rules worth stating explicitly:

- Non-members receive `404 NOT_FOUND`, not `403`, so the API does not confirm that a project or
  document exists.
- Members with an insufficient role receive `403 FORBIDDEN_ROLE` with `required_role` and
  `current_role` in `details`.
- Document ownership never grants access: documents are reachable only through their project.
- The full endpoint/role matrix is in [api-capabilities.md](./api-capabilities.md) §3 and is
  exercised by `tests/test_identity_and_projects.py`, `tests/test_documents.py` and
  `tests/test_security.py`.

---

## 5. Access tokens

| Property | Value |
|---|---|
| Format | Standard JWT (JWS compact), HS256 |
| TTL | `CLOUDDOC_ACCESS_TOKEN_TTL_SECONDS`, default 900 s, minimum 60 s |
| Claims | `sub` (user UUID), `role`, `typ: access`, `iss`, `aud`, `iat`, `exp`, `jti` |
| Verification | Signature, issuer, audience, expiry; algorithm pinned to HS256; `exp`, `iat`, `sub`, `jti`, `iss`, `aud` required |
| Replay protection | Logout denylists the `jti` in `access_token_revocations` until the token's `exp` |
| Revocation today | Logout is immediate; deactivating a user (`is_active=false`) also takes effect on the next request |

Claims are treated as *hints*, not authority: the bearer dependency reloads the user and
authorization reloads membership. Consequently, editing a token's `role` claim is useless, and a
deleted or deactivated account stops working immediately.

### Refresh tokens

- 256-bit opaque values (`secrets.token_urlsafe(32)`), stored only as SHA-256 hashes in
  `refresh_tokens`. A database leak cannot be replayed.
- 7-day TTL (`CLOUDDOC_REFRESH_TOKEN_TTL_SECONDS`), independent of the access-token TTL.
- **Single use.** `POST /api/v1/auth/refresh` loads the row with `SELECT … FOR UPDATE`, rotates it,
  and links old to new via `replaced_by_id`, so two concurrent redemptions cannot both succeed.
- **Families.** One login creates one family. Presenting an already-rotated or revoked token is
  treated as theft: the whole family is revoked and the API returns `401 TOKEN_REVOKED`. That
  revocation is committed even though the request fails (`AppError.persist_changes`), so the
  outcome is not lost to the normal rollback.
- **Logout.** `POST /api/v1/auth/logout` inserts the current access token's `jti` into
  `access_token_revocations` and, when a refresh token is supplied, revokes its family. The
  denylist is checked on every authenticated request and rows expire naturally with the token.

---

## 6. Rate-limiting strategy

| Scope | Key | Default | Window |
|---|---|---|---|
| General API traffic | client IP | 600 requests | 60 s |
| Failed logins | client IP + email | 20 failures | 300 s |
| Registrations | client IP | 20 attempts | 300 s |

Implementation: `app/core/rate_limit.py`.

- **Redis is the shared store** when `CLOUDDOC_REDIS_URL` is set: each key is a sorted set scored
  by request time, and a `MULTI/EXEC` pipeline prunes, inserts, counts and refreshes the TTL
  atomically. Every worker and replica therefore enforces one window.
- **Degradation, not outage.** If Redis is unreachable, the limiter falls back to the in-process
  window and logs once a minute. Limits become per process until Redis returns; the API stays up.
  Without a Redis URL, memory is the only backend (local development and tests).
- **Sliding window**, not fixed buckets, so a client cannot send 2× the limit around a boundary.
- **Middleware** (`RateLimitMiddleware`) runs before routing for general traffic; auth limits are
  enforced inside the handlers because they count outcomes, not requests.
- **Correct-password probing is blocked too:** once the failure window is full, even valid
  credentials receive `429` until it drains. Successful login clears the counter.
- **`OPTIONS` and `/healthz`, `/readyz` are exempt.** Probes must stay available during an
  incident, and CORS preflights are not application traffic.
- **Responses** use the standard envelope with `RATE_LIMITED`, a `Retry-After` header, and
  `details.retry_after`, and preserve `X-Request-ID`.
- **Identity:** `request.client.host` by default. Set `CLOUDDOC_TRUST_FORWARDED_FOR=true` only
  behind a proxy that overwrites `X-Forwarded-For`; otherwise clients can choose their bucket.

**Shared-window caveat:** with Redis the limit is exact across processes, but the window is keyed
by client IP only. Behind NAT, many users share a bucket; deploy behind a trusted proxy and
consider adding an authenticated-user dimension once identity is cheap to resolve before the
limiter. Redis eviction or a flush also resets counters, which can only make limits more lenient,
never stricter.

---

## 7. Safe error responses

Every failure leaves the process as one envelope:

```json
{"error": {"code": "RATE_LIMITED", "message": "Too many requests; retry later.",
           "request_id": "req_…", "details": {"retry_after": 42}}}
```

Guarantees:

- `code` is stable and enumerated in `app/core/errors.py`; `message` is human-facing and may change.
- Unhandled exceptions become `500 INTERNAL_ERROR` with a fixed message; the traceback and
  exception text go to server logs only. `debug` is rejected outside local/test.
- Authentication failures always carry `WWW-Authenticate: Bearer`.
- Request validation errors list `field`, `message` and `type` only — never the submitted input.
- `request_id` is always present and matches the `X-Request-ID` response header and logs.
- No endpoint returns stack traces, SQL, file paths, or dependency versions.

---

## 8. Secret management

**What counts as a secret:** `CLOUDDOC_SECRET_KEY`, database credentials, and any future
provider keys (SMTP, object storage). Tokens and password hashes are secret-adjacent.

Practices:

1. **Never commit secrets.** `.env` is git-ignored; `.env.example` contains placeholders only.
2. **Environment variables or a managed secret store**, injected at deploy time. Application code
   reads settings exclusively through `app/core/config.py`; nothing calls `os.environ` directly.
3. **Fail fast.** In `staging` and `production`, startup rejects the shipped default key, any key
   shorter than 32 characters, and `debug=true`. A misconfigured deploy does not serve traffic.
4. **Generate keys with a CSPRNG**, e.g. `python -c 'import secrets; print(secrets.token_urlsafe(48))'`.
5. **Separate values per environment.** Never reuse the local key in staging or production.
6. **Rotation.** Replace `CLOUDDOC_SECRET_KEY` and restart; all outstanding access tokens become
   invalid and clients log in again. The 15-minute TTL bounds the blast radius. Rotate immediately
   if a key may have leaked. Two-key overlap (accept old and new during a window) is not
   implemented; add it with a key set when key IDs are introduced.
7. **Least privilege for the database role.** `clouddoc` owns only the CloudDoc databases; no
   superuser in the application connection string.
8. **Do not put secrets in URLs, query strings, logs, or error messages.** The logging layer
   should redact `Authorization`, cookies, and password fields; access tokens are never logged.

`.env.example` is the canonical list of variables an operator must set or consciously default.
The Docker Compose secret is a development default only; set `CLOUDDOC_SECRET_KEY` before using
Compose on a shared host, and never commit the resulting `.env`.

---

## 9. Verification and residual risk

Run the security suite:

```bash
export UV_PROJECT_ENVIRONMENT="$HOME/.venvs/clouddoc"
~/.venvs/clouddoc/bin/python -m pytest tests/test_security.py -q
~/.venvs/clouddoc/bin/ruff check app tests migrations
```

Covered today: password hashing and upgrade, JWT issuance/expiry/tampering/`alg:none`/wrong
issuer-audience-secret, deactivated users, refresh rotation, refresh reuse revoking the family,
logout revoking access and refresh tokens, shared Redis windows, memory fallback during a Redis
outage, non-member isolation across project and document endpoints, viewer write denial,
failed-login and registration throttling, probe exemption, safe 500s, and production secret
validation.

Accepted or deferred:

| Risk | Status / plan |
|---|---|
| Redis outage falls back to per-process limits | Availability choice; logged and time-bounded by the outage |
| No cleanup job for expired refresh/revocation rows yet | Rows are indexed by `expires_at`; add a scheduled purge with the worker milestone |
| No MFA, password reset, or breached-password check | Deferred (FR-AUTH-07, future) |
| TLS termination, HSTS, WAF, and request-size limits at the edge | Deployment responsibility; the app caps upload size itself |
| No malware scanning of uploaded documents | Separate ingest-hardening milestone |
| Append-only audit tables enforced in code, not by DB grants | Deferred (see `docs/database.md` §7) |
| Dependency and container scanning | Add to CI (T-009) |
| No security response headers on API JSON | Low value for a JSON API; revisit for browser-facing surfaces |

Report a suspected vulnerability privately to the maintainers rather than in a public issue.
