"""WhatsApp messages: a kind column so one order can have two distinct messages.

Adds ``kind`` (confirmation | unreachable) and replaces the unique(order_id)
constraint with unique(order_id, kind). whatsapp_messages is small and the column
has a constant default (metadata-only on PostgreSQL), so no table rewrite.
"""

from alembic import op
import sqlalchemy as sa


revision = "d4a7b2e6c1f8"
down_revision = "c8e1a4f2b9d3"
branch_labels = None
depends_on = None

_PG_OLD_UNIQUE = "whatsapp_messages_order_id_key"
_NEW_UNIQUE = "uq_whatsapp_messages_order_kind"


def _sqlite_table(with_kind: bool) -> sa.Table:
    """SQLite cannot drop the unnamed unique(order_id) by reflection: describe the table."""
    meta = sa.MetaData()
    cols = [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.Uuid(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
    ]
    if with_kind:
        cols.append(sa.Column("kind", sa.String(20), nullable=False, server_default="confirmation"))
    cols += [
        sa.Column("merchant_id", sa.Uuid(), sa.ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("store_id", sa.Uuid(), sa.ForeignKey("stores.id", ondelete="SET NULL"), nullable=True),
        sa.Column("environment", sa.String(10), nullable=False),
        sa.Column("to_phone", sa.String(20), nullable=False),
        sa.Column("template_name", sa.String(100), nullable=False),
        sa.Column("template_language", sa.String(10), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reply_token", sa.String(64), nullable=False, unique=True),
        sa.Column("provider_message_id", sa.String(128), nullable=True, unique=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(255), nullable=True),
        sa.Column("reply_outcome", sa.String(30), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]
    table = sa.Table("whatsapp_messages", meta, *cols)
    if with_kind:
        table.append_constraint(sa.UniqueConstraint("order_id", "kind", name=_NEW_UNIQUE))
    else:
        table.append_constraint(sa.UniqueConstraint("order_id", name="uq_whatsapp_messages_order_id"))
    sa.Index("ix_whatsapp_messages_status", table.c.status)
    sa.Index("ix_whatsapp_messages_status_next", table.c.status, table.c.next_attempt_at)
    sa.Index("ix_whatsapp_messages_merchant_store", table.c.merchant_id, table.c.store_id)
    return table


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if _is_pg():
        op.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
        op.add_column("whatsapp_messages", sa.Column("kind", sa.String(20), nullable=False, server_default="confirmation"))
        op.drop_constraint(_PG_OLD_UNIQUE, "whatsapp_messages", type_="unique")
        op.create_unique_constraint(_NEW_UNIQUE, "whatsapp_messages", ["order_id", "kind"])
    else:
        with op.batch_alter_table("whatsapp_messages", copy_from=_sqlite_table(False), recreate="always") as batch:
            batch.add_column(sa.Column("kind", sa.String(20), nullable=False, server_default="confirmation"))
            batch.drop_constraint("uq_whatsapp_messages_order_id", type_="unique")
            batch.create_unique_constraint(_NEW_UNIQUE, ["order_id", "kind"])


def downgrade() -> None:
    if _is_pg():
        op.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
        # Unreachable rows would violate unique(order_id): they carry no data worth keeping.
        op.execute(sa.text("DELETE FROM whatsapp_messages WHERE kind <> 'confirmation'"))
        op.drop_constraint(_NEW_UNIQUE, "whatsapp_messages", type_="unique")
        op.create_unique_constraint(_PG_OLD_UNIQUE, "whatsapp_messages", ["order_id"])
        op.drop_column("whatsapp_messages", "kind")
    else:
        op.execute(sa.text("DELETE FROM whatsapp_messages WHERE kind <> 'confirmation'"))
        with op.batch_alter_table("whatsapp_messages", copy_from=_sqlite_table(True), recreate="always") as batch:
            batch.drop_constraint(_NEW_UNIQUE, type_="unique")
            batch.create_unique_constraint("uq_whatsapp_messages_order_id", ["order_id"])
            batch.drop_column("kind")
