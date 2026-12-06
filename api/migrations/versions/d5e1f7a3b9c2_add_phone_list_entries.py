"""Merchant phone block/trust lists and their two risk event types.

Additive: a new table and two new risk_event_type values.
"""

from alembic import op
import sqlalchemy as sa


revision = "d5e1f7a3b9c2"
down_revision = "c4d7e9a1b2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for value in ("phone_blocklisted", "phone_trustlisted"):
            op.execute(sa.text(f"ALTER TYPE risk_event_type ADD VALUE IF NOT EXISTS '{value}'"))
    op.create_table(
        "phone_list_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("merchant_id", sa.Uuid(), sa.ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("list_type", sa.String(10), nullable=False),
        sa.Column("note", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("merchant_id", "phone", name="uq_phone_list_entries_merchant_phone"),
        sa.CheckConstraint("list_type IN ('block', 'trust')", name="ck_phone_list_entries_list_type"),
    )


def downgrade() -> None:
    # Postgres cannot drop enum values; the two unused values stay harmlessly.
    op.drop_table("phone_list_entries")
