"""rules-v10 risk signals: remote delivery zone, unanswered confirmations,
cross-merchant phone trust, unverified address.

Additive: four risk_event_type values and three risk_profiles weight columns.
"""

from alembic import op
import sqlalchemy as sa


revision = "a6f2c8d4e1b7"
down_revision = "d5e1f7a3b9c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for value in ("remote_delivery_zone", "unanswered_confirmations", "global_phone_trust", "address_unverified"):
            op.execute(sa.text(f"ALTER TYPE risk_event_type ADD VALUE IF NOT EXISTS '{value}'"))
    op.add_column("risk_profiles", sa.Column("remote_wilaya_score", sa.Integer(), nullable=False, server_default="10"))
    op.add_column("risk_profiles", sa.Column("unanswered_confirmation_score", sa.Integer(), nullable=False, server_default="15"))
    op.add_column("risk_profiles", sa.Column("unverified_address_score", sa.Integer(), nullable=False, server_default="10"))


def downgrade() -> None:
    # Postgres cannot drop enum values; the unused values stay harmlessly.
    op.drop_column("risk_profiles", "unverified_address_score")
    op.drop_column("risk_profiles", "unanswered_confirmation_score")
    op.drop_column("risk_profiles", "remote_wilaya_score")
