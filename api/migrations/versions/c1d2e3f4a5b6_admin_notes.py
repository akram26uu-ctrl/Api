"""admin_notes: operator notes per merchant, written by the ordi CLI (additive)"""
from alembic import op
import sqlalchemy as sa

revision = "c1d2e3f4a5b6"
down_revision = "b7e2d4f1a9c3"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "admin_notes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("merchant_id", sa.Uuid(), sa.ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("body", sa.String(1000), nullable=False),
        sa.Column("by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_admin_notes_merchant_id", "admin_notes", ["merchant_id"])
    op.create_index("ix_admin_notes_created_at", "admin_notes", ["created_at"])


def downgrade():
    op.drop_index("ix_admin_notes_created_at", table_name="admin_notes")
    op.drop_index("ix_admin_notes_merchant_id", table_name="admin_notes")
    op.drop_table("admin_notes")
