"""Job operations and tenant-scoped idempotency rules."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from fastapi import HTTPException
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from fluxqueue.config import settings
from fluxqueue.metrics import increment
from fluxqueue.models import Job, JobStatus
from fluxqueue.schemas import JobCreate


class JobPage(NamedTuple):
    items: list[Job]
    total: int


def _find_idempotent_job(
    session: Session,
    data: JobCreate,
    idempotency_key: str | None,
    tenant_id: str,
    digest: str,
) -> Job | None:
    if not idempotency_key:
        return None
    existing = session.scalar(
        select(Job).where(
            Job.tenant_id == tenant_id,
            Job.queue_name == data.queue,
            Job.idempotency_key == idempotency_key,
        )
    )
    if existing and existing.payload_fingerprint != digest:
        raise HTTPException(status_code=409, detail="Idempotency key reused with different request")
    return existing


def _lock_tenant(session: Session, tenant_id: str) -> None:
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:tenant_id, 0))"),
            {"tenant_id": tenant_id},
        )


def _ensure_quota(session: Session, tenant_id: str) -> None:
    active_jobs = (
        session.scalar(
            select(func.count())
            .select_from(Job)
            .where(
                Job.tenant_id == tenant_id,
                Job.status.in_(
                    [
                        JobStatus.QUEUED.value,
                        JobStatus.RUNNING.value,
                        JobStatus.RETRY_WAIT.value,
                    ]
                ),
            )
        )
        or 0
    )
    if active_jobs >= settings.max_active_jobs_per_tenant:
        session.rollback()
        raise HTTPException(status_code=429, detail="Tenant active job quota exceeded")


def fingerprint(data: JobCreate) -> str:
    canonical = json.dumps(data.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def enqueue(
    session: Session,
    data: JobCreate,
    idempotency_key: str | None,
    tenant_id: str = "default",
) -> Job:
    digest = fingerprint(data)
    existing = _find_idempotent_job(session, data, idempotency_key, tenant_id, digest)
    if existing:
        return existing

    # PostgreSQL advisory locks serialize quota checks for the same tenant across API replicas.
    _lock_tenant(session, tenant_id)
    # Recheck idempotency after the lock: another replica may have committed while we waited.
    existing = _find_idempotent_job(session, data, idempotency_key, tenant_id, digest)
    if existing:
        return existing
    _ensure_quota(session, tenant_id)

    now = datetime.now(UTC)
    job = Job(
        tenant_id=tenant_id,
        queue_name=data.queue,
        task_type=data.task_type,
        payload=data.payload,
        priority=data.priority,
        max_attempts=data.max_attempts,
        idempotency_key=idempotency_key,
        payload_fingerprint=digest,
        run_at=now + timedelta(seconds=data.delay_seconds) if data.delay_seconds else None,
    )
    session.add(job)
    try:
        session.flush()
        increment(session, "jobs_enqueued", shard_key=job.id)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if idempotency_key:
            existing = session.scalar(
                select(Job).where(
                    Job.tenant_id == tenant_id,
                    Job.queue_name == data.queue,
                    Job.idempotency_key == idempotency_key,
                )
            )
            if existing and existing.payload_fingerprint == digest:
                return existing
        raise HTTPException(status_code=409, detail="Conflicting idempotency key") from exc
    session.refresh(job)
    return job


def get_job(session: Session, job_id: str, tenant_id: str = "default") -> Job:
    job = session.scalar(select(Job).where(Job.id == job_id, Job.tenant_id == tenant_id))
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def list_jobs(
    session: Session,
    *,
    status: str | None,
    queue: str | None,
    limit: int,
    offset: int,
    tenant_id: str = "default",
) -> JobPage:
    query = select(Job).where(Job.tenant_id == tenant_id)
    count_query = select(func.count()).select_from(Job).where(Job.tenant_id == tenant_id)
    if status:
        query = query.where(Job.status == status)
        count_query = count_query.where(Job.status == status)
    if queue:
        query = query.where(Job.queue_name == queue)
        count_query = count_query.where(Job.queue_name == queue)
    total = session.scalar(count_query) or 0
    items = session.scalars(
        query.order_by(Job.created_at.desc(), Job.id).limit(limit).offset(offset)
    ).all()
    return JobPage(items=list(items), total=total)


def cancel_queued_job(session: Session, job_id: str, tenant_id: str = "default") -> Job:
    now = datetime.now(UTC)
    result = session.execute(
        update(Job)
        .where(
            Job.id == job_id,
            Job.tenant_id == tenant_id,
            Job.status.in_([JobStatus.QUEUED.value, JobStatus.RETRY_WAIT.value]),
        )
        .values(
            status=JobStatus.CANCELLED.value,
            finished_at=now,
            updated_at=now,
            run_at=None,
        )
    )
    if result.rowcount != 1:
        session.rollback()
        job = get_job(session, job_id, tenant_id)
        raise HTTPException(status_code=409, detail=f"Cannot cancel job in state '{job.status}'")
    session.commit()
    return get_job(session, job_id, tenant_id)
