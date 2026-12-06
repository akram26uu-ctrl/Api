"""Orders: keep the customer's own address text.

Adds nullable ``orders.address_text`` (VARCHAR 500). Nullable without default is
metadata-only on PostgreSQL; no backfill (old orders fall back to the normalized street).
"""

from alembic import op
import sqlalchemy as sa


revision = "a1c5e8b3d9f4"
down_revision = "d4a7b2e6c1f8"
branch_labels = None
depends_on = None


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if _is_pg():
        op.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    op.add_column("orders", sa.Column("address_text", sa.String(500), nullable=True))


def downgrade() -> None:
    if _is_pg():
        op.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    with op.batch_alter_table("orders") as batch:
        batch.drop_column("address_text")
