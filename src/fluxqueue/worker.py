"""Worker claim, lease, completion, and retry primitives."""

import logging
import math
import os
import queue
import random
import socket
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore, Event, Thread
from typing import Any
from uuid import uuid4

from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session

from fluxqueue.db import SessionLocal
from fluxqueue.metrics import increment, observe_processing
from fluxqueue.models import Job, JobStatus

DEFAULT_LEASE_SECONDS = 60
DEFAULT_HANDLER_TIMEOUT_SECONDS = 30.0
MAX_CONCURRENT_HANDLER_THREADS = 8
MAX_RETRY_DELAY_SECONDS = 300
_HANDLER_EXECUTION_SLOTS = BoundedSemaphore(MAX_CONCURRENT_HANDLER_THREADS)
logger = logging.getLogger(__name__)


def claim_next_job(
    session: Session,
    worker_id: str,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> dict[str, Any] | None:
    """Atomically claim one eligible job; expired leases can be reclaimed."""
    now = datetime.now(UTC)
    eligible = or_(
        (
            Job.status.in_([JobStatus.QUEUED.value, JobStatus.RETRY_WAIT.value])
            & or_(Job.run_at.is_(None), Job.run_at <= now)
        ),
        (
            (Job.status == JobStatus.RUNNING.value)
            & Job.lease_expires_at.is_not(None)
            & (Job.lease_expires_at <= now)
        ),
    )
    job = session.scalar(
        select(Job)
        .where(eligible)
        .order_by(Job.priority.asc(), Job.created_at.asc(), Job.id.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is None:
        return None

    # A worker that died after exhausting its final attempt must not loop forever.
    if job.status == JobStatus.RUNNING.value and job.attempt_count >= job.max_attempts:
        job.status = JobStatus.DEAD.value
        job.last_error = job.last_error or "Worker lease expired after final attempt"
        job.finished_at = now
        job.locked_by = None
        job.lease_token = None
        job.lease_expires_at = None
        increment(session, "jobs_failed", shard_key=job.id)
        increment(session, "jobs_dead", shard_key=job.id)
        session.commit()
        return None

    if job.status == JobStatus.RUNNING.value:
        increment(session, "jobs_failed", shard_key=job.id)
        increment(session, "jobs_retried", shard_key=job.id)

    token = str(uuid4())
    job.status = JobStatus.RUNNING.value
    job.attempt_count += 1
    job.locked_by = worker_id
    job.lease_token = token
    job.lease_expires_at = now + timedelta(seconds=lease_seconds)
    job.run_at = None
    job.updated_at = now
    session.commit()
    session.refresh(job)
    return {
        "id": job.id,
        "queue_name": job.queue_name,
        "task_type": job.task_type,
        "payload": job.payload,
        "attempt_count": job.attempt_count,
        "max_attempts": job.max_attempts,
        "lease_token": token,
    }


def renew_lease(session: Session, job_id: str, token: str, *, lease_seconds: int) -> bool:
    """Extend a lease only if this worker still owns the current token."""
    now = datetime.now(UTC)
    result = session.execute(
        update(Job)
        .where(
            Job.id == job_id,
            Job.status == JobStatus.RUNNING.value,
            Job.lease_token == token,
            Job.lease_expires_at.is_not(None),
            Job.lease_expires_at > now,
        )
        .execution_options(synchronize_session="fetch")
        .values(lease_expires_at=now + timedelta(seconds=lease_seconds), updated_at=now)
    )
    session.commit()
    return result.rowcount == 1


def complete_job(
    session: Session,
    job_id: str,
    token: str,
    result_json: dict[str, Any],
    *,
    processing_seconds: float = 0.0,
) -> bool:
    """Acknowledge success only when the lease token still matches."""
    now = datetime.now(UTC)
    result = session.execute(
        update(Job)
        .where(
            Job.id == job_id,
            Job.status == JobStatus.RUNNING.value,
            Job.lease_token == token,
            Job.lease_expires_at.is_not(None),
            Job.lease_expires_at > now,
        )
        .execution_options(synchronize_session="fetch")
        .values(
            status=JobStatus.SUCCEEDED.value,
            result_json=result_json,
            last_error=None,
            finished_at=now,
            updated_at=now,
            locked_by=None,
            lease_token=None,
            lease_expires_at=None,
            run_at=None,
        )
    )
    if result.rowcount != 1:
        session.rollback()
        return False
    increment(session, "jobs_completed", shard_key=job_id)
    observe_processing(session, processing_seconds, shard_key=job_id)
    session.commit()
    return True


def _record_failure_metrics(
    session: Session,
    job_id: str,
    state: str,
    processing_seconds: float,
) -> None:
    increment(session, "jobs_failed", shard_key=job_id)
    increment(
        session,
        "jobs_dead" if state == JobStatus.DEAD.value else "jobs_retried",
        shard_key=job_id,
    )
    observe_processing(session, processing_seconds, shard_key=job_id)


def fail_job(
    session: Session,
    job_id: str,
    token: str,
    error: str,
    *,
    retry_base_seconds: float = 1.0,
    retry_max_seconds: float = MAX_RETRY_DELAY_SECONDS,
    jitter: bool = True,
    processing_seconds: float = 0.0,
) -> str | None:
    """Record failure with bounded retry; a stale token cannot change the job."""
    now = datetime.now(UTC)
    job = session.scalar(
        select(Job)
        .where(
            Job.id == job_id,
            Job.status == JobStatus.RUNNING.value,
            Job.lease_token == token,
            Job.lease_expires_at.is_not(None),
            Job.lease_expires_at > now,
        )
        .with_for_update()
    )
    if job is None:
        session.rollback()
        return None
    error_text = error[:2000]
    if job.attempt_count >= job.max_attempts:
        state = JobStatus.DEAD.value
        finished_at = now
        run_at = None
    else:
        state = JobStatus.RETRY_WAIT.value
        finished_at = None
        delay = min(
            retry_max_seconds,
            retry_base_seconds * (2 ** max(0, job.attempt_count - 1)),
        )
        if jitter and delay > 0:
            delay = random.uniform(delay * 0.5, delay)
        run_at = now + timedelta(seconds=delay)

    # Keep the token predicate in the write itself as a second fence against races.
    result = session.execute(
        update(Job)
        .where(
            Job.id == job_id,
            Job.status == JobStatus.RUNNING.value,
            Job.lease_token == token,
            Job.lease_expires_at.is_not(None),
            Job.lease_expires_at > now,
        )
        .execution_options(synchronize_session="fetch")
        .values(
            status=state,
            last_error=error_text,
            updated_at=now,
            finished_at=finished_at,
            run_at=run_at,
            locked_by=None,
            lease_token=None,
            lease_expires_at=None,
        )
    )
    if result.rowcount != 1:
        session.rollback()
        return None
    _record_failure_metrics(session, job_id, state, processing_seconds)
    session.commit()
    return state


def _echo(payload: dict[str, Any]) -> dict[str, Any]:
    return {"payload": payload}


def _add_numbers(payload: dict[str, Any]) -> dict[str, Any]:
    numbers = payload.get("numbers")
    if (
        not isinstance(numbers, list)
        or not numbers
        or any(
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or (isinstance(value, float) and not math.isfinite(value))
            for value in numbers
        )
    ):
        raise ValueError("payload.numbers must be a non-empty list of finite numbers")
    total = sum(numbers)
    if isinstance(total, float) and not math.isfinite(total):
        raise ValueError("payload.numbers sum must be finite")
    return {"sum": total}


def _uppercase(payload: dict[str, Any]) -> dict[str, Any]:
    value = payload.get("text")
    if not isinstance(value, str):
        raise ValueError("payload.text must be a string")
    return {"text": value.upper()}


HANDLERS = {
    "echo": _echo,
    "add_numbers": _add_numbers,
    "uppercase": _uppercase,
}


def _heartbeat(job_id: str, token: str, stop: Event, lease_seconds: int) -> None:
    interval = max(1.0, lease_seconds / 3)
    while not stop.wait(interval):
        try:
            with SessionLocal() as session:
                if not renew_lease(session, job_id, token, lease_seconds=lease_seconds):
                    return
        except Exception:
            # A transient database outage should not silently kill lease renewal.
            # Keep retrying until ownership is lost or execution has stopped.
            logger.warning("Lease heartbeat failed for job %s; retrying", job_id)


def _invoke_handler(handler: Any, payload: dict[str, Any]) -> tuple[bool, Any]:
    """Run a handler and capture its result for the waiting worker thread."""
    try:
        return True, handler(payload)
    except Exception as exc:
        return False, exc


def _execute_handler(
    handler: Any,
    payload: dict[str, Any],
    job_id: str,
    timeout_seconds: float,
) -> tuple[bool, Any, float]:
    """Run one handler with a deadline; its thread releases the execution slot."""
    outcome: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)
    started = time.monotonic()

    def target() -> None:
        try:
            outcome.put(_invoke_handler(handler, payload))
        finally:
            # A timed-out thread retains its slot until it actually exits.
            _HANDLER_EXECUTION_SLOTS.release()

    execution = Thread(target=target, name=f"fluxqueue-handler-{job_id}", daemon=True)
    try:
        execution.start()
    except Exception:
        _HANDLER_EXECUTION_SLOTS.release()
        raise
    succeeded, value = outcome.get(timeout=timeout_seconds)
    return succeeded, value, max(0.0, time.monotonic() - started)


def run_once(
    *,
    worker_id: str,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    handler_timeout_seconds: float = DEFAULT_HANDLER_TIMEOUT_SECONDS,
) -> bool:
    """Claim and execute at most one job with bounded handler waiting."""
    if handler_timeout_seconds <= 0:
        raise ValueError("handler_timeout_seconds must be positive")
    if not _HANDLER_EXECUTION_SLOTS.acquire(blocking=False):
        return False

    slot_transferred = False
    heartbeat_started = False
    stop = Event()
    heartbeat: Thread | None = None
    job: dict[str, Any] | None = None
    handler_started: float | None = None
    try:
        with SessionLocal() as session:
            job = claim_next_job(session, worker_id, lease_seconds=lease_seconds)
        if job is None:
            return False

        logger.info(
            "Claimed job %s (attempt %s of %s)",
            job["id"],
            job["attempt_count"],
            job["max_attempts"],
        )
        handler = HANDLERS.get(job["task_type"])
        if handler is None:
            raise ValueError(f"Unregistered task type: {job['task_type']}")

        heartbeat = Thread(
            target=_heartbeat,
            args=(job["id"], job["lease_token"], stop, lease_seconds),
            daemon=True,
        )
        heartbeat.start()
        heartbeat_started = True
        handler_started = time.monotonic()
        slot_transferred = True
        try:
            succeeded, value, processing_seconds = _execute_handler(
                handler, job["payload"], job["id"], handler_timeout_seconds
            )
        except queue.Empty:
            # Do not acknowledge or retry while the handler may still be running.
            # Stop renewing the lease so another worker can reclaim it after expiry.
            logger.warning(
                "Job %s exceeded the %.2fs handler deadline; lease will expire for recovery",
                job["id"],
                handler_timeout_seconds,
            )
            return True

        if not succeeded:
            raise value

        with SessionLocal() as session:
            completed = complete_job(
                session,
                job["id"],
                job["lease_token"],
                value,
                processing_seconds=processing_seconds,
            )
        if completed:
            logger.info("Job %s completed successfully", job["id"])
        else:
            logger.warning(
                "Job %s completion rejected because its lease is no longer current",
                job["id"],
            )
    except Exception as exc:  # Task exceptions are persisted as job failures.
        if job is None:
            raise
        with SessionLocal() as session:
            state = fail_job(
                session,
                job["id"],
                job["lease_token"],
                f"{type(exc).__name__}: {exc}",
                processing_seconds=(
                    max(0.0, time.monotonic() - handler_started)
                    if handler_started is not None
                    else 0.0
                ),
            )
        if state is not None:
            logger.warning(
                "Job %s failed with %s; next state is %s",
                job["id"],
                type(exc).__name__,
                state,
            )
        else:
            logger.warning(
                "Job %s failure rejected because its lease is no longer current",
                job["id"],
            )
    finally:
        if heartbeat_started and heartbeat is not None:
            stop.set()
            heartbeat.join(timeout=2)
        if not slot_transferred:
            _HANDLER_EXECUTION_SLOTS.release()
    return True


class _HealthHandler(BaseHTTPRequestHandler):
    """Minimal health endpoints so a worker can run on a web-service free tier."""

    def do_GET(self) -> None:
        if self.path == "/health/live":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"alive"}')
            return
        if self.path == "/health/ready":
            try:
                with SessionLocal() as session:
                    session.execute(text("SELECT 1"))
            except Exception:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b'{"status":"not_ready"}')
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"ready","database":"reachable"}')
            return
        self.send_error(404)

    def log_message(self, _format: str, *_args: object) -> None:
        return


def _start_health_server() -> None:
    """Bind the Render-assigned port when the worker is deployed as a web service."""
    if os.environ.get("WORKER_HEALTH_SERVER", "").lower() != "true":
        return
    port = os.environ.get("PORT")
    if not port:
        return
    server = ThreadingHTTPServer(("0.0.0.0", int(port)), _HealthHandler)
    Thread(target=server.serve_forever, name="worker-health-server", daemon=True).start()


def main() -> None:
    """Poll until interrupted; each worker has a unique lease identity."""
    import signal

    _start_health_server()
    worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"
    poll_seconds = 1.0
    shutdown = Event()

    def request_shutdown(signum: int, _frame: Any) -> None:
        logger.info("Worker shutdown requested by signal %s", signum)
        shutdown.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    while not shutdown.is_set():
        try:
            if not run_once(worker_id=worker_id):
                shutdown.wait(poll_seconds)
        except Exception:
            # A transient database failure should not kill the worker process.
            shutdown.wait(min(10.0, poll_seconds * 2))


if __name__ == "__main__":
    main()
