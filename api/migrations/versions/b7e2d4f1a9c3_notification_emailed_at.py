"""notifications.emailed_at: billing/quota alerts are emailed once by the worker (additive)

Existing rows are marked as already handled so history is never emailed.
"""
from alembic import op
import sqlalchemy as sa

revision = "b7e2d4f1a9c3"
down_revision = "a1c5e8b3d9f4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("notifications", sa.Column("emailed_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE notifications SET emailed_at = created_at")


def downgrade():
    op.drop_column("notifications", "emailed_at")
