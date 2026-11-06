"""Scope idempotency records by store.

Adds idempotency_records.store_id, backfills it from the linked order (a
non-destructive UPDATE), and replaces the (merchant, environment, key) unique
constraint with (merchant, environment, store, key). Records whose order is
unknown keep store_id NULL; they only live for the idempotency TTL.
"""

import sqlalchemy as sa
from alembic import op


revision = "a9d4e2c7b130"
down_revision = "f3c9a1d7e2b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("idempotency_records") as batch:
        batch.add_column(sa.Column("store_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_idempotency_records_store_id_stores", "stores", ["store_id"], ["id"], ondelete="CASCADE"
        )
        batch.create_index("ix_idempotency_records_store_id", ["store_id"])
    op.execute(
        sa.text(
            "UPDATE idempotency_records SET store_id = "
            "(SELECT orders.store_id FROM orders WHERE orders.id = idempotency_records.order_id) "
            "WHERE store_id IS NULL AND order_id IS NOT NULL"
        )
    )
    with op.batch_alter_table("idempotency_records") as batch:
        batch.drop_constraint("uq_idempotency_merchant_environment_key", type_="unique")
        batch.create_unique_constraint(
            "uq_idempotency_merchant_env_store_key",
            ["merchant_id", "environment", "store_id", "idempotency_key"],
        )


def downgrade() -> None:
    # Downgrading can fail if two stores now share a key; that is intentional
    # rather than silently deleting records.
    with op.batch_alter_table("idempotency_records") as batch:
        batch.drop_constraint("uq_idempotency_merchant_env_store_key", type_="unique")
        batch.create_unique_constraint(
            "uq_idempotency_merchant_environment_key", ["merchant_id", "environment", "idempotency_key"]
        )
        batch.drop_index("ix_idempotency_records_store_id")
        batch.drop_constraint("fk_idempotency_records_store_id_stores", type_="foreignkey")
        batch.drop_column("store_id")
