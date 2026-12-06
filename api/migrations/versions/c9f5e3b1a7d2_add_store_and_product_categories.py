"""Store product types and product category.

Additive: stores.product_categories (JSON list, default []), products.category (nullable).
"""

from alembic import op
import sqlalchemy as sa


revision = "c9f5e3b1a7d2"
down_revision = "b8e4d2a7c9f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("stores", sa.Column("product_categories", sa.JSON(), nullable=False, server_default="[]"))
    op.add_column("products", sa.Column("category", sa.String(50), nullable=True))


def downgrade() -> None:
    op.drop_column("products", "category")
    op.drop_column("stores", "product_categories")
