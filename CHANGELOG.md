# Changelog

## Unreleased

- Fixed startup with managed PostgreSQL providers: bare `postgres://` and `postgresql://` URLs now use the installed psycopg 3 driver instead of failing on a missing psycopg2.
- The container now exits if database migrations fail, instead of starting an API without its schema.
- Added a Render Blueprint (`render.yaml`) and guide for a free public demo.
- Seeded the initial FastAPI and SQLAlchemy API foundation.
- Added queue-scoped idempotent enqueue, listing/filtering, queue counts, health checks, and queued-job cancellation.
- Added Docker Compose, CI, API tests, and architecture/security documentation.
