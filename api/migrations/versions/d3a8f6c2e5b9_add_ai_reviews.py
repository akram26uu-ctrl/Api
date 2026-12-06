"""Language-model order reviews: outbox table, per-merchant mode, event type.

Additive: table ai_reviews, risk_profiles.ai_review_mode, one risk_event_type value.
"""

from alembic import op
import sqlalchemy as sa


revision = "d3a8f6c2e5b9"
down_revision = "c9f5e3b1a7d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(sa.text("ALTER TYPE risk_event_type ADD VALUE IF NOT EXISTS 'ai_review'"))
    op.add_column("risk_profiles", sa.Column("ai_review_mode", sa.String(10), nullable=False, server_default="shadow"))
    op.create_table(
        "ai_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.Uuid(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("merchant_id", sa.Uuid(), sa.ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("environment", sa.String(10), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(255), nullable=True),
        sa.Column("model", sa.String(100), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("rules_score", sa.Integer(), nullable=True),
        sa.Column("rules_decision", sa.String(10), nullable=True),
        sa.Column("applied", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('queued', 'processing', 'done', 'failed', 'skipped')", name="ck_ai_reviews_status"),
        sa.CheckConstraint("mode IN ('shadow', 'active')", name="ck_ai_reviews_mode"),
    )
    op.create_index("ix_ai_reviews_status_next", "ai_reviews", ["status", "next_attempt_at"])
    op.create_index("ix_ai_reviews_merchant_id", "ai_reviews", ["merchant_id"])


def downgrade() -> None:
    # Postgres cannot drop enum values; the unused value stays harmlessly.
    op.drop_index("ix_ai_reviews_merchant_id", table_name="ai_reviews")
    op.drop_index("ix_ai_reviews_status_next", table_name="ai_reviews")
    op.drop_table("ai_reviews")
    op.drop_column("risk_profiles", "ai_review_mode")
