"""Unique (carrier_account_id, external_product_id) on product_carrier_links.

Safe by construction: if existing rows already contain duplicate mappings the
index is NOT created and nothing is deleted or rewritten. The API rejects new
duplicates with HTTP 409 either way. Resolve duplicates manually, then re-run
this migration's SQL (see RELEASE_RUNBOOK.md).
"""

import logging

import sqlalchemy as sa
from alembic import op


revision = "b3e8f1d2c4a7"
down_revision = "a9d4e2c7b130"
branch_labels = None
depends_on = None

INDEX = "uq_product_carrier_links_account_external"
log = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    duplicates = op.get_bind().execute(sa.text(
        "SELECT carrier_account_id, external_product_id, COUNT(*) FROM product_carrier_links "
        "GROUP BY carrier_account_id, external_product_id HAVING COUNT(*) > 1"
    )).fetchall()
    if duplicates:
        log.warning(
            "%s not created: %d duplicate carrier product mapping(s) exist. "
            "No rows were changed; resolve them manually.", INDEX, len(duplicates),
        )
        return
    op.create_index(INDEX, "product_carrier_links", ["carrier_account_id", "external_product_id"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    if INDEX in {ix["name"] for ix in sa.inspect(bind).get_indexes("product_carrier_links")}:
        op.drop_index(INDEX, table_name="product_carrier_links")
