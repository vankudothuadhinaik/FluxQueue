# Deployment Readiness Checklist

FluxQueue is an early-stage job queue. Passing CI is necessary, but it does not make a deployment production-ready. Keep the service private until the required gates below are complete.

Local Docker-first staging evidence (2026-10-30): the isolated `fluxqueue-staging` Compose project built successfully, ran API/worker as UID/GID `10001:10001`, passed readiness/authentication/metrics checks, completed a harmless job, produced no test-secret log matches, and recovered a completed job after Compose restart. This is local evidence only; it is not a deployed staging or production validation.

## Before any shared environment

- [ ] Configure `API_KEYS` in the secret manager as a JSON mapping from high-entropy bearer keys to tenant IDs; use legacy `API_KEY` only for a single-tenant deployment.
- [ ] Set `APP_ENV=production`; verify startup fails when both `API_KEY` and `API_KEYS` are absent.
- [ ] Use managed PostgreSQL with TLS, backups, restricted network access, and a least-privilege database role.
- [ ] Replace all local-only database credentials; do not commit `.env` files or secrets.
- [ ] Restrict ingress to the intended private network or trusted reverse proxy. Terminate TLS at a configured proxy/load balancer and enable HSTS there after HTTPS is confirmed.
- [ ] Keep Compose development ports bound to loopback unless intentionally exposing them; review security headers and proxy forwarding settings.
- [ ] Keep the container running as UID/GID `10001:10001`; do not mount writable host paths unless required.
- [ ] Configure CPU/memory limits, restart policy, log retention, and a disk/connection budget.
- [ ] Confirm `/health/live` and `/health/ready` are reachable by the platform health checker, but do not expose administrative or database access publicly.

## Required before public production

- [ ] Verify tenant isolation and `MAX_ACTIVE_JOBS_PER_TENANT` enforcement on the latest successful CI run; implement and test key rotation/revocation.
- [ ] Configure edge rate limiting and request-body limits; review `deploy/nginx/fluxqueue.conf.example` as a single-proxy starting point. Its IP-based limit is not a substitute for distributed tenant-aware limiting in a multi-proxy deployment. The API enforces a PostgreSQL-serialized active-job quota per tenant; verify the configured limit matches capacity.
- [ ] Define and test secret rotation and revocation without logging credentials.
- [ ] Test database outage, worker termination during a handler, lease expiry, retry exhaustion, and recovery after restart.
- [ ] Verify every external side-effecting handler is idempotent; execution is at-least-once, not exactly-once.
- [ ] Export `/metrics` to a private monitoring system and add structured aggregation for database failures and lease-expiry alerts; FluxQueue supplies low-cardinality queue, outcome, age, and processing-duration metrics with database-persisted counters, but does not install an alert provider.
- [ ] Add alert thresholds, an on-call owner, backup restoration procedure, and a rollback procedure.
- [ ] Run `scripts/benchmark_api.py` against a controlled environment, then run a separate end-to-end load/soak test; record throughput, latency percentiles, worker concurrency, and database utilization.
- [ ] Review dependency/security scan results and resolve or explicitly accept findings.
- [ ] Confirm migration rollout and rollback behavior against a disposable copy of production-like data; CI also tests tenant migration against a populated legacy SQLite table.

## Release evidence

Record links to the exact commit, CI run, migration validation, PostgreSQL integration results, security scan, load-test report, and deployment configuration review. A workflow definition is not evidence that a workflow passed; mark a gate complete only after its result has been inspected.

## Current limitations

- API keys map to tenant IDs when `API_KEYS` is configured; this mapping takes precedence over the legacy `API_KEY`. The legacy key maps to `default` and is for single-tenant use only. Individual user identities and self-service key rotation are not implemented.
- Job execution is at-least-once. A worker can perform an external side effect and crash before acknowledging success.
- The repository's CI smoke test checks container startup, health endpoints, and protected-route authentication. It does not validate a real reverse proxy, TLS termination, production secret manager, backup restoration, or production traffic.


## CI status and verification history

The Doppler integration PR #17 was merged on 2026-10-29. Its original verification is [run 40943705556](https://github.com/vankudothuadhinaik/FluxQueue/actions/runs/40943705556), which is historical evidence. The most recent successful CI run on the default branch at this README update is [run 48363185407](https://github.com/vankudothuadhinaik/FluxQueue/actions/runs/48363185407) for commit `eda1133`; it passed after PR #32 added database-backed queue metrics. The merged branch includes a manually triggered deployment smoke workflow at [deployment-smoke.yml](../.github/workflows/deployment-smoke.yml). CI is evidence for automated checks, not a production-readiness certification:

- `test`: compilation, migration checks, Ruff, unit/API tests, Compose and Doppler wiring validation, Docker build, non-root check, container smoke test, and Codecov upload. The workflow also syntax-checks the example Nginx configuration with a temporary self-signed certificate; this does not verify a real certificate, public TLS, or live proxy routing.
- `postgres-integration`: PostgreSQL migration, locking, and lease-fencing checks.
- `dependency-audit`: resolved Python dependency audit.
- `security`: CodeQL analysis and SARIF publication.

The Docker-first local staging run and its detailed checks are recorded in [development](development.md#docker-first-local-staging-smoke-test) and [developer tooling and integrations](integrations.md). Earlier local verification recorded 73 passed and 4 skipped, plus 4 PostgreSQL integration tests passed; those local results are historical and are not claimed as freshly rerun during the final documentation update.

## Production readiness: still outstanding

**CI and local Docker success do not make FluxQueue production-ready.** The following deployment-owner gates remain open:

- Confirm Codecov credential rotation/revocation in provider settings; the replacement upload succeeded in CI, but secret values cannot be read back through GitHub.
- Validate Nginx syntax, certificates, TLS negotiation, and proxy behavior in an authorized disposable environment. The example is a starting point; `limit_req_zone` belongs in the Nginx `http {}` context.
- Verify managed PostgreSQL network restrictions and least-privilege credentials; test backup restoration and migration rollback against production-like data. Neon automatic snapshot scheduling is not enabled for this project, so a manual snapshot exists but automated backup scheduling is not configured.
- Exercise database outages, worker termination during handlers, lease expiry, retry exhaustion, and restart recovery.
- Verify idempotency for every external side-effecting handler.
- Configure and verify operational metrics, structured logs, alerts, on-call ownership, resource limits, log retention, and rollback procedures.
- Run controlled load and soak tests; record throughput, latency percentiles, worker concurrency, and database utilization.
- Implement and test API-key rotation/revocation workflow; self-service key management is not implemented.

Track evidence in [deployment readiness](deployment-readiness.md). A free-tier demo deployment is provisioned on Render with a dedicated Neon PostgreSQL project; the smoke test is reported green, but the deployment is not production staging. Free-tier sleep/usage limits and the remaining deployment-owner gates above still apply. PR #17 is merged; deployment-owner gates remain open.
  
