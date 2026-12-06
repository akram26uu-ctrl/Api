"""Index shipments for analytics: merchant + environment + creation time.

Store analytics filter shipments by merchant, TEST/LIVE environment and a
created_at window; only merchant_id was indexed. Additive and reversible.
"""

from alembic import op


revision = "c4d7e9a1b2f3"
down_revision = "b3e8f1d2c4a7"
branch_labels = None
depends_on = None

INDEX = "ix_shipments_merchant_env_created"


def upgrade() -> None:
    op.create_index(INDEX, "shipments", ["merchant_id", "environment", "created_at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index(INDEX, table_name="shipments", if_exists=True)
