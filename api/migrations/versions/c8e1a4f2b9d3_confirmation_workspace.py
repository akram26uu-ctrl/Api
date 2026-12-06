"""Confirmation workspace: queue state, agent fields and merchant call policy.

Adds queue/claim columns to orders, actor/reason/callback/upsell columns to
order_confirmation_attempts and the retry policy columns to merchants.
Backfills attempt_count / last_attempt_at from existing no_answer attempts, for
pending orders only. Non-pending orders keep queue_state 'open': every reader checks
``status = pending`` first, so rewriting the whole orders table (an ACCESS EXCLUSIVE
lock held for seconds on a large table) is not needed.
"""

from alembic import op
import sqlalchemy as sa


revision = "c8e1a4f2b9d3"
down_revision = "e9b4c1a7d3f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # Fail fast instead of queueing every order read/write behind this migration
        # while a long transaction holds orders.
        op.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    with op.batch_alter_table("orders") as batch:
        batch.add_column(sa.Column("queue_state", sa.String(20), nullable=False, server_default="open"))
        batch.add_column(sa.Column("callback_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("assigned_to", sa.String(64), nullable=True))
        batch.add_column(sa.Column("claimed_by", sa.String(64), nullable=True))
        batch.add_column(sa.Column("claimed_until", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("claimed_by_name", sa.String(120), nullable=True))
        batch.add_column(sa.Column("edited_after_scoring", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("pending_upsell", sa.Numeric(12, 2), nullable=True))
    op.create_index(
        "ix_orders_queue", "orders", ["merchant_id", "environment", "queue_state", "callback_at"]
    )

    with op.batch_alter_table("order_confirmation_attempts") as batch:
        batch.add_column(sa.Column("actor_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("actor_name", sa.String(120), nullable=True))
        batch.add_column(sa.Column("reason_code", sa.String(40), nullable=True))
        batch.add_column(sa.Column("callback_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("upsell_amount", sa.Numeric(12, 2), nullable=True))
        batch.add_column(sa.Column("handle_seconds", sa.Integer(), nullable=True))

    with op.batch_alter_table("merchants") as batch:
        batch.add_column(sa.Column("confirmation_max_attempts", sa.Integer(), nullable=False, server_default="4"))
        batch.add_column(sa.Column("confirmation_retry_minutes", sa.Integer(), nullable=False, server_default="120"))
        batch.add_column(sa.Column("confirmation_call_start", sa.String(5), nullable=False, server_default="08:00"))
        batch.add_column(sa.Column("confirmation_call_end", sa.String(5), nullable=False, server_default="21:00"))
        batch.add_column(sa.Column("confirmation_on_max", sa.String(20), nullable=False, server_default="unreachable"))

    # Backfill from existing history (portable SQL: PostgreSQL and SQLite).
    op.execute(sa.text("""
        UPDATE orders SET
            attempt_count = (
                SELECT COUNT(*) FROM order_confirmation_attempts a
                WHERE a.order_id = orders.id AND a.outcome = 'no_answer'
            ),
            last_attempt_at = (
                SELECT MAX(a.created_at) FROM order_confirmation_attempts a
                WHERE a.order_id = orders.id AND a.outcome = 'no_answer'
            )
        WHERE orders.status = 'pending' AND EXISTS (
            SELECT 1 FROM order_confirmation_attempts a
            WHERE a.order_id = orders.id AND a.outcome = 'no_answer'
        )
    """))


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    with op.batch_alter_table("merchants") as batch:
        batch.drop_column("confirmation_on_max")
        batch.drop_column("confirmation_call_end")
        batch.drop_column("confirmation_call_start")
        batch.drop_column("confirmation_retry_minutes")
        batch.drop_column("confirmation_max_attempts")

    with op.batch_alter_table("order_confirmation_attempts") as batch:
        batch.drop_column("handle_seconds")
        batch.drop_column("upsell_amount")
        batch.drop_column("callback_at")
        batch.drop_column("reason_code")
        batch.drop_column("actor_name")
        batch.drop_column("actor_id")

    op.drop_index("ix_orders_queue", table_name="orders")
    with op.batch_alter_table("orders") as batch:
        batch.drop_column("pending_upsell")
        batch.drop_column("edited_after_scoring")
        batch.drop_column("claimed_by_name")
        batch.drop_column("claimed_until")
        batch.drop_column("claimed_by")
        batch.drop_column("assigned_to")
        batch.drop_column("last_attempt_at")
        batch.drop_column("attempt_count")
        batch.drop_column("callback_at")
        batch.drop_column("queue_state")
