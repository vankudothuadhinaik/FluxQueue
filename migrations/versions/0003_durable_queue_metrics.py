"""Persist aggregate queue metrics across API and worker processes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0003_durable_queue_metrics"
down_revision = "0002_tenant_isolation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "queue_metrics" not in inspect(bind).get_table_names():
        op.create_table(
            "queue_metrics",
            sa.Column("shard_id", sa.Integer(), primary_key=True),
            sa.Column("jobs_enqueued", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("jobs_completed", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("jobs_failed", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("jobs_retried", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("jobs_dead", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("processing_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("processing_seconds_sum", sa.Float(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "queue_metrics" in inspect(bind).get_table_names():
        op.drop_table("queue_metrics")
