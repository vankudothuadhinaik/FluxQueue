# Local SQLite enqueue contention check (2026-12-07)

## Scope

This disposable local run checks whether a SQLite busy timeout prevents transient `database is locked` failures during concurrent job creation. It measures API enqueue responses only. It does not measure worker completion, PostgreSQL behavior, multiple application replicas, production capacity, or long-duration stability.

## Environment

- Windows 11 Home Single Language, build 26300
- Intel Core i5-1235U
- Python 3.12.16
- SQLite file-backed database on local storage
- FluxQueue API and benchmark client on the same machine
- Base revision: `6926788dc7e84b2a6867d84bcfdc2b282d6c7348`
- Change under review: SQLite connection timeout set to 30 seconds; PostgreSQL connection arguments are unchanged
- Request shape: 250 authenticated `POST /api/v1/jobs` requests per trial, concurrency 10

## Results

| Run | Requests | Accepted (HTTP 202) | Errors | Duration | Throughput | Mean | p50 | p95 | p99 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Before, base revision | 250 | 249 | 1 (HTTP 500, SQLite `database is locked`) | — | — | — | — | — | — |
| After, trial 1 | 250 | 250 | 0 | 8.135 s | 30.73 req/s | 318.99 ms | 155.64 ms | 1235.26 ms | 3426.11 ms |
| After, trial 2 | 250 | 250 | 0 | 7.862 s | 31.80 req/s | 299.65 ms | 132.25 ms | 1175.15 ms | 2975.32 ms |
| After, trial 3 | 250 | 250 | 0 | 8.369 s | 29.87 req/s | 320.65 ms | 178.86 ms | 1142.68 ms | 2285.50 ms |

The three post-change runs accepted all 750 requests. `/health/ready` reported ready, and an unauthenticated jobs request returned 401 as expected. This small local result supports the narrow claim that the timeout avoided the observed SQLite writer-lock error in these trials; it does not establish a general throughput improvement or guarantee.

## Reproduction

Use an isolated database and a local API instance; do not point the benchmark at the hosted demo or a database containing data you need. Apply migrations, configure a disposable API key, and start the API against the isolated SQLite file. Then run:

```powershell
python scripts/benchmark_api.py --base-url http://127.0.0.1:8000 --requests 250 --concurrency 10
```

Repeat three times and retain the tool output. Record the exact Git revision and runtime/environment details with any future comparison. Remove the disposable database after the run.

## Limits

- A single Windows machine and SQLite file are not representative of a deployed database or network.
- SQLite serializes writers. A longer timeout can make requests wait; this is not a substitute for PostgreSQL capacity testing.
- PostgreSQL integration tests require a disposable PostgreSQL service and were skipped in this local environment.
- No jobs were processed by a worker as part of this benchmark.
- The baseline had one failure in 250 requests, so the comparison is a diagnostic reproduction, not a statistically strong performance study.
