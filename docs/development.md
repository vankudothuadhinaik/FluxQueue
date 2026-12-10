# Development, testing and benchmarking

## Local development

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
alembic upgrade head
pytest
ruff check .
ruff format --check .
```

Run the API with `uvicorn fluxqueue.main:app --reload` and the worker in a separate terminal with `python -m fluxqueue.worker`.

## Testing

The default test suite uses isolated SQLite databases for fast API and worker-state checks:

```bash
pytest
ruff check .
ruff format --check .
```

The PostgreSQL-only integration tests verify real row-lock skipping, simultaneous worker claims, expired lease reclamation, and stale-token fencing. They run automatically in the `postgres-integration` GitHub Actions job against a disposable PostgreSQL 16 service. To run locally, start a disposable PostgreSQL database and set `FLUXQUEUE_POSTGRES_TEST_URL=postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE`, then run:

```bash
pytest -q tests/test_postgres_integration.py
```

Do not point these integration tests at a database containing data you need to keep: the fixture creates and drops the FluxQueue tables.

## Benchmarking

Run the included enqueue benchmark against a local or controlled deployment you own:

```powershell
$env:FLUXQUEUE_API_KEY = "your-test-key"
python scripts/benchmark_api.py --base-url http://127.0.0.1:8000 --requests 100 --concurrency 10
```

It reports request throughput, mean/p50/p95/p99 response latency, and HTTP status counts. It measures enqueue API latency only, not end-to-end job completion. Use a disposable environment and keep request volume below the configured active-job quota; do not run against production without an approved test window.

A local SQLite enqueue contention check and its reproducible limitations are recorded in [the 2026-12-07 report](benchmark-results/2026-12-07-local-sqlite-enqueue.md). It is development-mode evidence only; use PostgreSQL for multi-replica and production-like concurrency claims.

## Doppler-backed Compose startup

Configure Doppler project `fluxqueue`, config `dev`, and at least `POSTGRES_PASSWORD`, `APP_ENV`, and `API_KEYS`; `MAX_ACTIVE_JOBS_PER_TENANT` is optional. Authenticate using the Doppler CLI, then run from the repository root:

```bash
doppler login
doppler setup --no-interactive
doppler run -- python scripts/validate_doppler_config.py --require-doppler-env
doppler run -- docker compose up --build -d
curl --fail http://127.0.0.1:8000/health/ready
docker compose ps
```

The API and worker receive the same resolved database/application environment, while PostgreSQL receives `POSTGRES_PASSWORD`. The validator checks this wiring and emits only variable names and safe diagnostics. Do not print or commit secret values.

## Docker-first local staging smoke test

Use an isolated Compose project and loopback port for disposable staging validation. The command below uses test-only credentials:

```powershell
$env:FLUXQUEUE_API_PORT = "18005"
$env:POSTGRES_PASSWORD = "docker-staging-password"
$env:API_KEY = "docker-staging-test-key"
$env:APP_ENV = "development"
docker compose -p fluxqueue-staging up -d --build
curl.exe --fail http://127.0.0.1:18005/health/ready
docker compose -p fluxqueue-staging ps
```

Verify liveness/readiness, protected-route responses, a harmless authenticated job, `/metrics`, worker logs, and restart recovery. Stop only this isolated project with `docker compose -p fluxqueue-staging down`; this preserves the disposable `fluxqueue-staging_postgres_data` volume. The image excludes tests, docs, local environments, caches, and Git metadata through `.dockerignore` and runs as UID/GID `10001:10001`.
