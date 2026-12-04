"""Low-cardinality durable metrics shared by API and worker processes."""

from __future__ import annotations

import math
from hashlib import blake2s

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from fluxqueue.models import Job, JobStatus, QueueMetrics

_COUNTERS = {
    "jobs_enqueued": QueueMetrics.jobs_enqueued,
    "jobs_completed": QueueMetrics.jobs_completed,
    "jobs_failed": QueueMetrics.jobs_failed,
    "jobs_retried": QueueMetrics.jobs_retried,
    "jobs_dead": QueueMetrics.jobs_dead,
}
_METRIC_SHARDS = 64


def _shard_id(shard_key: str) -> int:
    """Map a job ID to a stable counter shard across processes and restarts."""
    digest = blake2s(shard_key.encode("utf-8"), digest_size=4).digest()
    return int.from_bytes(digest, "big") % _METRIC_SHARDS


def _ensure_metrics_row(session: Session, shard_id: int) -> None:
    """Create a shard lazily for fresh databases and isolated test schemas."""
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise RuntimeError(f"Unsupported metrics database dialect: {dialect}")

    statement = (
        insert(QueueMetrics)
        .values(shard_id=shard_id)
        .on_conflict_do_nothing(index_elements=[QueueMetrics.shard_id])
    )
    session.execute(statement)


def increment(session: Session, name: str, value: int = 1, *, shard_key: str = "global") -> None:
    """Increment a fixed-name counter in the caller's job transaction."""
    column = _COUNTERS.get(name)
    if column is None:
        raise ValueError(f"Unknown queue metric: {name}")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("metric increments must be non-negative integers")
    shard_id = _shard_id(shard_key)
    _ensure_metrics_row(session, shard_id)
    session.execute(
        update(QueueMetrics)
        .where(QueueMetrics.shard_id == shard_id)
        .values({column.key: column + value})
    )


def observe_processing(session: Session, seconds: float, *, shard_key: str = "global") -> None:
    """Add a completed handler duration in the caller's job transaction."""
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("processing duration must be finite and non-negative")
    shard_id = _shard_id(shard_key)
    _ensure_metrics_row(session, shard_id)
    session.execute(
        update(QueueMetrics)
        .where(QueueMetrics.shard_id == shard_id)
        .values(
            processing_count=QueueMetrics.processing_count + 1,
            processing_seconds_sum=QueueMetrics.processing_seconds_sum + seconds,
        )
    )


def render(session: Session) -> str:
    """Render durable counters and current database-backed queue gauges."""
    counts = dict(session.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    oldest_queued = session.scalar(
        select(func.min(Job.created_at)).where(Job.status == JobStatus.QUEUED.value)
    )
    totals = session.execute(
        select(
            func.coalesce(func.sum(QueueMetrics.jobs_enqueued), 0),
            func.coalesce(func.sum(QueueMetrics.jobs_completed), 0),
            func.coalesce(func.sum(QueueMetrics.jobs_failed), 0),
            func.coalesce(func.sum(QueueMetrics.jobs_retried), 0),
            func.coalesce(func.sum(QueueMetrics.jobs_dead), 0),
            func.coalesce(func.sum(QueueMetrics.processing_count), 0),
            func.coalesce(func.sum(QueueMetrics.processing_seconds_sum), 0.0),
        )
    ).one()
    lines = [
        "# HELP fluxqueue_jobs_total Jobs accepted or processed by outcome.",
        "# TYPE fluxqueue_jobs_total counter",
        f'fluxqueue_jobs_total{{outcome="enqueued"}} {totals[0]}',
        f'fluxqueue_jobs_total{{outcome="completed"}} {totals[1]}',
        f'fluxqueue_jobs_total{{outcome="failed"}} {totals[2]}',
        f'fluxqueue_jobs_total{{outcome="retried"}} {totals[3]}',
        f'fluxqueue_jobs_total{{outcome="dead"}} {totals[4]}',
        "# HELP fluxqueue_job_processing_seconds Job processing duration.",
        "# TYPE fluxqueue_job_processing_seconds summary",
        f"fluxqueue_job_processing_seconds_count {totals[5]}",
        f"fluxqueue_job_processing_seconds_sum {totals[6]:.6f}",
        "# HELP fluxqueue_jobs Gauge of jobs by current state.",
        "# TYPE fluxqueue_jobs gauge",
    ]
    for status in (status.value for status in JobStatus):
        lines.append(f'fluxqueue_jobs{{status="{status}"}} {counts.get(status, 0)}')
    oldest_age = 0.0
    if oldest_queued is not None:
        from datetime import UTC, datetime

        if oldest_queued.tzinfo is None:
            oldest_queued = oldest_queued.replace(tzinfo=UTC)
        oldest_age = max(0.0, (datetime.now(UTC) - oldest_queued).total_seconds())
    lines.extend(
        [
            "# HELP fluxqueue_oldest_queued_job_age_seconds Age of the oldest queued job.",
            "# TYPE fluxqueue_oldest_queued_job_age_seconds gauge",
            f"fluxqueue_oldest_queued_job_age_seconds {oldest_age:.6f}",
        ]
    )
    return "\n".join(lines) + "\n"
