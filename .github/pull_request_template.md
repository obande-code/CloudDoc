## What changed

<!-- One paragraph. Link the task: Closes T-000 -->

Closes T-

## Requirements satisfied

<!-- Requirement IDs from docs/product-requirements.md -->

- FR-

## How it was verified

<!-- Commands run, fixtures used, manual steps. Delete what does not apply. -->

- [ ] `pytest`
- [ ] `ruff check . && ruff format --check .`
- [ ] `mypy .`
- [ ] `python manage.py makemigrations --check --dry-run`
- [ ] OpenAPI schema diff reviewed

## Risk and rollout

<!-- Migrations, new env vars, breaking API changes, feature flags, rollback plan. Write "none" if none. -->

- Migrations:
- New env vars:
- Breaking change:

## Checklist

- [ ] Branch name follows `CONTRIBUTING.md` (`feat/T-000-slug`)
- [ ] PR title is a valid Conventional Commit
- [ ] Authorization covered by a test in the security matrix (if endpoints changed)
- [ ] No direct writes to `document.status` outside the domain layer
- [ ] Jobs are idempotent with bounded retries (if processing changed)
- [ ] `TASKS.md` updated with the new status
- [ ] Docs updated (`docs/`, README) if behaviour or the API changed
