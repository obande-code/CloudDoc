# Contributing to CloudDoc

This document defines how work enters this repository. Follow it exactly — the CI and the review
checklist assume it.

---

## 1. Branching model

CloudDoc uses **trunk-based development with short-lived branches**. There is one long-lived branch,
`main`, and it is always deployable.

```
main ───●────●────●────●────●────●────►  (always green, always releasable)
         \        /    \       /
          ●──●──●       ●──●──●           short-lived feature branches (≤ 3 days)
```

### Rules

- `main` is protected: no direct pushes, no force pushes. All changes arrive by pull request.
- A branch is cut from `main` and lives **at most 3 working days**. Longer work is split into
  stacked PRs behind a feature flag.
- Rebase onto `main` (do not merge `main` into your branch) to keep history linear.
- PRs are **squash-merged**, so the branch's commits fold into one on `main`.
- Delete the branch on merge.

### Branch naming

```
<type>/<task-id>-<short-slug>
```

| Prefix | Use for | Example |
|---|---|---|
| `feat/` | New user-visible capability | `feat/T-014-document-upload` |
| `fix/` | Bug fix | `fix/T-031-checksum-mismatch-500` |
| `docs/` | Documentation only | `docs/T-003-api-spec` |
| `refactor/` | Behaviour-preserving restructure | `refactor/T-042-extract-storage-adapter` |
| `test/` | Tests only | `test/T-050-security-matrix` |
| `chore/` | Tooling, deps, CI | `chore/T-009-add-ruff` |
| `perf/` | Performance work | `perf/T-060-stream-downloads` |
| `hotfix/` | Production fix, from a release tag | `hotfix/T-077-readyz-broker-check` |

Rules for the slug: lowercase, hyphen-separated, ≤ 5 words, describes the outcome.
The task ID must exist in [`TASKS.md`](TASKS.md); if it doesn't, add the task in the same PR.

### Release branches and tags

- Releases are **tagged from `main`**: `v0.1.0`, `v0.1.1`, `v0.2.0` (SemVer).
- Only when a release needs a patch while `main` has moved on, cut `release/v0.1` from the tag and
  cherry-pick fixes into it. No feature work ever lands on a release branch.
- Breaking API changes bump the major version and require `/api/v2` per the API contract.

## 2. Commit conventions

CloudDoc uses **[Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/)**.

```
<type>(<scope>)!: <subject>

<body>

<footer>
```

### Type (required)

| Type | When |
|---|---|
| `feat` | A new capability visible to API consumers |
| `fix` | A bug fix |
| `docs` | Documentation only |
| `refactor` | Code change that neither fixes a bug nor adds a feature |
| `test` | Adding or correcting tests |
| `perf` | Improves performance, measured |
| `build` | Dependencies, packaging, Docker |
| `ci` | CI/CD configuration |
| `chore` | Maintenance that fits nothing above |
| `revert` | Reverts a previous commit (reference it in the body) |

### Scope (recommended)

Use the app or layer touched: `auth`, `projects`, `documents`, `processing`, `audit`, `api`, `infra`,
`docs`, `deps`.

### Subject

- Imperative mood, present tense: "add status endpoint", not "added" or "adds".
- Lowercase, no trailing period, ≤ 72 characters.
- Describe *why* the reader should care, not which files changed.

### Body and footers

- Wrap the body at 100 characters. Explain the motivation and any trade-off; the diff explains the
  "how".
- Reference the task and requirement IDs. Use `Refs: T-014, FR-DOC-01` and
  `Closes: T-014` when the commit finishes a task.
- `BREAKING CHANGE: <description>` (or a `!` after the scope) is mandatory for incompatible changes.

### Examples

```
feat(documents): stream downloads with range support

Downloading a 25 MB PDF buffered the whole object in memory, which pushed
worker RSS past the container limit during load tests.

Stream the object through the storage adapter instead and advertise
Accept-Ranges so clients can resume.

Refs: T-022, FR-DOC-07
```

```
fix(processing): treat stale revisions as a no-op

A redelivered Celery message re-ran extraction on an already-valid document and
flipped it back to processing, corrupting the audit trail.

Guard the task on document revision and record a stale_revision outcome.

Closes: T-034
Refs: FR-PROC-05
```

```
feat(api)!: rename `size` to `size_bytes` in document payloads

BREAKING CHANGE: clients reading `size` must read `size_bytes`. Deprecated alias
removed after the 90-day window announced in v0.1.4.
```

### Atomicity

One logical change per commit. If your message needs "and", it is probably two commits. Formatting
changes are always their own commit (`chore: apply ruff format`).

## 3. Pull requests

### Before you open one

```bash
git fetch origin && git rebase origin/main
ruff format . && ruff check .
mypy .
python manage.py makemigrations --check --dry-run
pytest
```

### PR title

Same format as a commit subject: `feat(documents): stream downloads with range support`.
Squash-merge uses this title as the commit on `main`, so it must be valid Conventional Commits.

### PR description

Fill in the template. A reviewer must be able to answer, from the description alone:

1. What changed and why (link the task: `Closes T-014`).
2. Which requirement IDs it satisfies.
3. How it was verified (commands, fixtures, manual steps).
4. Anything risky: migrations, new env vars, changes to the OpenAPI schema.

### Size and review

- Target ≤ 400 changed lines excluding tests and migrations. Over that, split.
- One reviewer for routine changes; two for anything touching auth, permissions, the state machine,
  migrations on populated tables, or the storage adapter.
- Review SLA: first response within one business day.
- Authors do not merge their own auth/permissions PRs without a second approval.

### Reviewer checklist

- [ ] Behaviour matches a story's acceptance criteria; the requirement ID is referenced.
- [ ] Authorization is enforced server-side and covered by a test in the security matrix.
- [ ] No direct writes to `document.status` outside the domain layer.
- [ ] Jobs are idempotent, bounded by retries, and carry IDs, not file bytes.
- [ ] Migrations are reversible or explicitly justified; no destructive change without a plan.
- [ ] New endpoints appear in the OpenAPI schema and in `docs/api-capabilities.md`.
- [ ] Errors use the standard envelope with a registered `code`.
- [ ] Nothing secret, and no document content, appears in logs.
- [ ] Tests fail before the fix and pass after; no skipped tests without a linked issue.

## 4. Definition of Done

A task is done when:

- [ ] Acceptance criteria in the linked story are covered by automated tests.
- [ ] `pytest`, `ruff`, `mypy` and the schema check pass in CI.
- [ ] Docs updated (`docs/`, README, `TASKS.md` status).
- [ ] The PR is squash-merged with a Conventional Commit title and the task is closed.
- [ ] No TODOs left in the diff without a referenced task ID.

## 5. Code conventions

- **Python:** PEP 8 via `ruff`, line length 100, full type hints on public functions, `mypy` strict
  for `apps/` domain modules.
- **Django:** settings split into `base/dev/prod`; no secrets in settings; every model has
  `created_at`/`updated_at`; querysets prefer `select_related`/`prefetch_related`.
- **Views:** thin. Validation in serializers, decisions in the domain layer, side effects in tasks.
- **Tests:** `pytest` + `factory_boy`; test names describe behaviour
  (`test_viewer_cannot_upload_document`), not implementation.
- **Errors:** raise domain exceptions; a single exception handler maps them to the API envelope.
- **Migrations:** one per PR where possible, named descriptively, never edited after merge.

## 6. Security and data handling

- Never commit `.env` files, credentials, or real customer documents. Use `factory_boy` generators
  and synthetic fixtures.
- Report vulnerabilities privately to the maintainers rather than in a public issue.
- Any PR touching authentication, authorization, file ingestion or storage requires two approvals.

## 7. Task tracking

[`TASKS.md`](TASKS.md) is the single board. Update it in the PR that changes a task's state:

```bash
# status values: todo | in-progress | review | blocked | done
```

Keep the tracker honest. A task is `done` only when it is merged, not when the branch exists.
