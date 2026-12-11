# payments-api

Refunds and payouts service. Python 3.12, FastAPI, PostgreSQL.

## Build and test

- Install: `pip install -e ".[dev]"`
- Unit tests: `pytest -q tests/unit` (fast, no database)
- Integration tests: `pytest -q tests/integration` (needs `docker compose up -d db`;
  skip them if Docker is not available and say so)
- Lint and types: `ruff check . && mypy src`

Run unit tests and lint before you finish. All of them must pass.

## Conventions

- Money is `decimal.Decimal`, never `float`. Amounts are in minor units in the
  database and major units in the API.
- Every write endpoint takes an `Idempotency-Key` header. Reuse
  `payments.idempotency.guard` instead of writing a new check.
- Errors are raised as subclasses of `payments.errors.DomainError` and mapped
  to HTTP in `payments/api/errors.py`. Do not return error responses by hand.
- New database columns need an Alembic migration in `migrations/versions`.

## Do not touch

- `deploy/` and anything with "prod" in the path.
- Generated clients in `src/payments/clients/generated/`.
