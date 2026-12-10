# FluxQueue

**A durable, multi-tenant job queue on PostgreSQL**, with leased workers, fencing tokens, bounded retries, idempotent submission and dead-letter handling.

[![CI](https://github.com/vankudothuadhinaik/FluxQueue/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/vankudothuadhinaik/FluxQueue/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB.svg)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-336791.svg)
[![Live demo](https://img.shields.io/badge/live%20demo-Render-46E3B7.svg)](https://fluxqueue-demo.onrender.com/docs)

![FluxQueue architecture](docs/fluxqueue-architecture.svg)

Background jobs fail in messy ways: workers crash mid-task, leases expire while a slow handler is still running, clients retry the same request. FluxQueue is built around those failures. Workers claim jobs with `SELECT ... FOR UPDATE SKIP LOCKED` and time-bound leases, renew them with heartbeats, and use lease tokens to **fence stale writes** from workers that lost their lease. Execution is at-least-once, with bounded exponential retry and a terminal `dead` state. See the [architecture](docs/architecture.md) and [failure model](docs/failure-model.md).

## Highlights

- **Reliable execution:** lease expiry and reclaim, heartbeat renewal, stale-token fencing, bounded retry, dead-letter state.
- **Multi-tenant by design:** tenant scope comes only from the API key; per-tenant reads, idempotency keys and active-job quotas (serialized across replicas with PostgreSQL advisory locks).
- **Safe submission:** validated payloads (64 KiB cap), `Idempotency-Key` support, delayed jobs up to 24 hours.
- **Operable:** `/health/live`, `/health/ready`, `/metrics` with counters shared across API and worker processes, payload-free lifecycle logs.
- **Hardened delivery:** non-root container, security headers, Alembic migrations, CodeQL, dependency audit and PostgreSQL concurrency tests in CI.
- **Client tools:** dependency-free Python SDK and CLI.

## Live demo

Try the running API, no install needed: **https://fluxqueue-demo.onrender.com/docs**

The demo runs on Render's free plan, so it sleeps after 15 minutes without traffic and the first request can take about a minute to wake it. It uses a shared public tenant limited to 50 active jobs; please don't send anything sensitive. The shared demo key is:

```text
fq_demo_WPua6ZtsWpP26ShAcxsr6tf0X1P0uZGU
```

In the interactive docs, open `POST /api/v1/jobs`, click **Try it out**, enter `Bearer fq_demo_WPua6ZtsWpP26ShAcxsr6tf0X1P0uZGU` in the `authorization` field and use this body:

```json
{"task_type": "uppercase", "payload": {"text": "hello"}}
```

Then call `GET /api/v1/jobs/{job_id}` with the returned `id`. A moment later the status is `succeeded` with `{"text": "HELLO"}`. Or from a terminal:

```bash
curl -X POST https://fluxqueue-demo.onrender.com/api/v1/jobs \
  -H 'authorization: Bearer fq_demo_WPua6ZtsWpP26ShAcxsr6tf0X1P0uZGU' \
  -H 'content-type: application/json' \
  -d '{"task_type":"uppercase","payload":{"text":"hello"}}'
```

The free database is recreated every 30 days, so demo jobs are not kept. See [public demo on Render](docs/deployment-render.md).

## Quick start

Requirements: Docker with Docker Compose.

```bash
git clone https://github.com/vankudothuadhinaik/FluxQueue.git
cd FluxQueue
docker compose up --build
```

Open http://localhost:8000/docs, or submit a job from the terminal:

```bash
curl -X POST http://localhost:8000/api/v1/jobs \
  -H 'content-type: application/json' \
  -H 'Idempotency-Key: demo-001' \
  -d '{"task_type":"add_numbers","payload":{"numbers":[1,2,3]},"queue":"default","priority":5,"max_attempts":3}'
```

The job is accepted as `queued`. Once a worker picks it up, `GET /api/v1/jobs/{job_id}` returns (shortened):

```json
{
  "task_type": "add_numbers",
  "status": "succeeded",
  "attempt_count": 1,
  "idempotency_key": "demo-001",
  "result_json": {"sum": 6},
  "last_error": null
}
```

Built-in task types are `echo`, `add_numbers` and `uppercase`. Set `delay_seconds` (0 to 86400) to schedule a job for later.

> The Compose setup uses development defaults. For anything shared, set `POSTGRES_PASSWORD` and configure per-tenant `API_KEYS`; see [operations](docs/operations.md#configuration-and-api-keys).

## API

- `POST /api/v1/jobs`
- `GET /api/v1/jobs`
- `GET /api/v1/jobs/{job_id}`
- `POST /api/v1/jobs/{job_id}/cancel`
- `GET /api/v1/queues`
- `GET /health/live` and `GET /health/ready`
- `GET /metrics` (keep this endpoint on a private monitoring network; it exposes aggregate counts, not payloads or credentials)

Authenticate with `Authorization: Bearer <key>`. Full request and response schemas are in the interactive docs at `/docs`.

## Python SDK and CLI

Install FluxQueue in the environment where you want to call the API:

```bash
python -m pip install -e .
```

The dependency-free synchronous Python client supports submit, get, list, cancel, and queue counts:

```python
from fluxqueue.sdk import FluxQueueClient

client = FluxQueueClient("http://127.0.0.1:8000", api_key="your-tenant-key")
job = client.submit(
    {"task_type": "echo", "payload": {"message": "hello"}},
    idempotency_key="example-001",
)
print(client.get_job(job["id"]))
print(client.list_jobs(status="queued", limit=20))
print(client.list_queues())
```

The CLI exposes the same operations. Configure `FLUXQUEUE_URL` and `FLUXQUEUE_API_KEY`, or pass `--base-url` and `--api-key`:

```bash
fluxqueue submit --json '{"task_type":"echo","payload":{"message":"hello"}}'
fluxqueue get JOB_ID
fluxqueue list --status queued --limit 20
fluxqueue cancel JOB_ID
fluxqueue queues
```

For production, the SDK requires HTTPS for non-local hosts; plain HTTP is accepted only for loopback development addresses. Do not put API keys in command history on shared machines; prefer environment variables or a secret manager. SDK HTTP errors raise `FluxQueueError`, which exposes the HTTP `status_code` when available.

## Technology

| Layer | Technology |
|---|---|
| API | Python 3.12+, FastAPI, Pydantic |
| Persistence | SQLAlchemy, PostgreSQL, Alembic |
| Worker | Leased background workers, registered handlers, bounded retry |
| Client | Synchronous Python SDK and CLI |
| Runtime | Docker, Docker Compose |
| Operations | Doppler-backed configuration, Nginx edge-policy example |
| Quality and security | Pytest, Ruff, CodeQL, dependency audit, GitHub Actions, optional Codecov |

## Reliability guarantees and limits

- Execution is **at-least-once**. Handlers with external side effects must be idempotent.
- Handlers time out after 30 seconds by default, with at most eight handler threads per worker. A timed-out thread can't be force-cancelled, so it may keep running after its lease expires and another worker reclaims the job.
- SQLite is for local development only; use PostgreSQL for multiple workers.

Details: [failure model](docs/failure-model.md#reliability-boundaries).

## Project status

FluxQueue passes its CI suite (unit/API tests, PostgreSQL concurrency tests, container smoke tests, CodeQL and dependency audit), but **it is not production-certified**. The open deployment gates and verification history are tracked in [deployment readiness](docs/deployment-readiness.md).

## Documentation

| Document | Purpose |
| --- | --- |
| [Architecture](docs/architecture.md) | State model and component boundaries |
| [Failure model](docs/failure-model.md) | Failure modes, recovery and reliability boundaries |
| [Development](docs/development.md) | Local setup, tests, benchmarks, Doppler and staging smoke tests |
| [Operations](docs/operations.md) | Key rotation, quotas, TLS, edge policy, recovery |
| [Deployment readiness](docs/deployment-readiness.md) | Release checklist, CI history and open gates |
| [Fault injection and soak tests](docs/fault-injection-and-soak-test.md) | Recovery and load-test runbook |
| [Integrations](docs/integrations.md) | GitHub Actions, Codecov, Doppler and other tooling |
| [Changelog](CHANGELOG.md) | Release history |
| [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md) | Contribution workflow and vulnerability reporting |

## License

MIT. See [LICENSE](LICENSE).
