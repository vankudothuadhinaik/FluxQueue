# Public demo on Render

FluxQueue includes a [Render Blueprint](../render.yaml) for a free public demo. It creates:

| Resource | Plan | Notes |
| --- | --- | --- |
| `fluxqueue-demo` web service | Free | Runs the API **and** the worker in one container (`RUN_WORKER=true`), because background workers are not offered on Render's free plan. Sleeps after 15 minutes without traffic; the first request afterwards takes 30 to 60 seconds. |
| `fluxqueue-demo-db` PostgreSQL | Free | 1 GB. Reachable only from Render services in the same workspace (`ipAllowList: []`). **Free Render Postgres databases expire 30 days after creation.** |

The demo runs with `APP_ENV=demo`, so production-only checks (certificate-verified database TLS) are not enforced. The connection stays on Render's private network. It is a demonstration environment, not a production deployment; see [deployment readiness](deployment-readiness.md) for the production gates.

## Deploy

1. In the Render dashboard choose **New > Blueprint** and select this repository.
2. When prompted for `API_KEYS`, enter a JSON object with one long random key for the public demo tenant, for example `{"<random-key>":"demo"}`. Generate the key with `python -c "import secrets; print(secrets.token_urlsafe(24))"`. Never commit it.
3. Apply the Blueprint. Render builds the Dockerfile, runs `alembic upgrade head`, then starts the worker and the API.
4. Check `https://<service>.onrender.com/health/ready`, then open `/docs`.

## Abuse limits

The demo key is shared publicly, so the demo tenant is limited to 50 active jobs (`MAX_ACTIVE_JOBS_PER_TENANT`), payloads are capped at 64 KiB, and only the built-in harmless handlers (`echo`, `add_numbers`, `uppercase`) run. Rotate the key in the dashboard if it is misused.

## Renewing the free database

When the free database expires, delete it in the dashboard and re-sync the Blueprint; Render creates a fresh database and the service re-runs migrations on start. Demo data is not preserved. To avoid the 30-day limit, point `DATABASE_URL` at another PostgreSQL provider instead (for example a free Neon project); `postgres://` and `postgresql://` URLs are accepted as given.
