"""Operational metrics remain low-cardinality and secret-free."""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from fluxqueue.db import Base
from fluxqueue.metrics import increment, observe_processing, render
from fluxqueue.models import JobStatus
from fluxqueue.schemas import JobCreate
from fluxqueue.service import enqueue


def test_metrics_endpoint_exposes_safe_fixed_names(client):
    response = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "fluxqueue_jobs_total" in response.text
    assert "fluxqueue_oldest_queued_job_age_seconds" in response.text
    assert "Authorization" not in response.text


def test_metrics_render_handles_sqlite_naive_timestamps():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        session = sessionmaker(bind=engine)()
        assert "fluxqueue_jobs" in render(session)
        session.close()
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_metrics_are_shared_across_database_connections(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'metrics.db'}"
    worker_engine = create_engine(database_url)
    api_engine = create_engine(database_url)
    Base.metadata.create_all(worker_engine)
    worker_sessions = sessionmaker(bind=worker_engine, autoflush=False, expire_on_commit=False)
    api_sessions = sessionmaker(bind=api_engine, autoflush=False, expire_on_commit=False)
    try:
        with worker_sessions() as session:
            increment(session, "jobs_enqueued", shard_key="job-a")
            increment(session, "jobs_enqueued", shard_key="job-b")
            increment(session, "jobs_completed")
            increment(session, "jobs_failed")
            increment(session, "jobs_retried")
            increment(session, "jobs_dead")
            observe_processing(session, 1.25)
            session.commit()

        with api_sessions() as session:
            rendered = render(session)

        assert 'outcome="enqueued"} 2' in rendered
        assert 'outcome="completed"} 1' in rendered
        assert 'outcome="failed"} 1' in rendered
        assert 'outcome="retried"} 1' in rendered
        assert 'outcome="dead"} 1' in rendered
        assert "fluxqueue_job_processing_seconds_count 1" in rendered
        assert "fluxqueue_job_processing_seconds_sum 1.250000" in rendered
    finally:
        worker_engine.dispose()
        api_engine.dispose()


def test_worker_job_transitions_update_durable_metrics(tmp_path):
    from fluxqueue.worker import claim_next_job, complete_job, fail_job

    database_url = f"sqlite:///{tmp_path / 'worker-metrics.db'}"
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with sessions() as session:
            job = enqueue(session, JobCreate(task_type="echo"), None)
            job_id = job.id
        with sessions() as session:
            claimed = claim_next_job(session, "metrics-worker")
            assert claimed is not None
            assert complete_job(
                session,
                job_id,
                claimed["lease_token"],
                {"ok": True},
                processing_seconds=0.5,
            )

        with sessions() as session:
            dead_job = enqueue(session, JobCreate(task_type="echo", max_attempts=1), None)
            dead_claim = claim_next_job(session, "metrics-worker")
            assert dead_claim is not None and dead_claim["id"] == dead_job.id
            assert (
                fail_job(
                    session,
                    dead_job.id,
                    dead_claim["lease_token"],
                    "permanent failure",
                    processing_seconds=0.25,
                )
                == JobStatus.DEAD.value
            )

        with sessions() as session:
            retry_job = enqueue(session, JobCreate(task_type="echo", max_attempts=2), None)
            retry_claim = claim_next_job(session, "metrics-worker")
            assert retry_claim is not None and retry_claim["id"] == retry_job.id
            assert (
                fail_job(
                    session,
                    retry_job.id,
                    retry_claim["lease_token"],
                    "temporary failure",
                    retry_base_seconds=0,
                    retry_max_seconds=0,
                    jitter=False,
                    processing_seconds=0.25,
                )
                == JobStatus.RETRY_WAIT.value
            )

        with sessions() as session:
            rendered = render(session)
        assert 'outcome="enqueued"} 3' in rendered
        assert 'outcome="completed"} 1' in rendered
        assert 'outcome="failed"} 2' in rendered
        assert 'outcome="retried"} 1' in rendered
        assert 'outcome="dead"} 1' in rendered
        assert "fluxqueue_job_processing_seconds_count 3" in rendered
        assert "fluxqueue_job_processing_seconds_sum 1.000000" in rendered
    finally:
        engine.dispose()
