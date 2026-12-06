"""Billing: paid plans and prepaid credits through Chargily Pay.

Adds merchants.plan_interval / plan_started_at / plan_expires_at and the tables
billing_payments and credit_lots. Ends the beta: drops merchants.beta_access and
puts every free merchant on the free plan's 20 live orders per month.
"""

from alembic import op
import sqlalchemy as sa


revision = "e9b4c1a7d3f2"
down_revision = "d3a8f6c2e5b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("merchants", sa.Column("plan_interval", sa.String(10), nullable=True))
    op.add_column("merchants", sa.Column("plan_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("merchants", sa.Column("plan_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_merchants_plan_expires_at", "merchants", ["plan_expires_at"])
    op.drop_column("merchants", "beta_access")
    op.alter_column("merchants", "monthly_order_limit", server_default="20")
    op.execute(sa.text("UPDATE merchants SET monthly_order_limit = 20 WHERE plan_code = 'free'"))

    op.create_table(
        "billing_payments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("merchant_id", sa.Uuid(), sa.ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("product_code", sa.String(50), nullable=False),
        sa.Column("interval", sa.String(10), nullable=True),
        sa.Column("orders_granted", sa.Integer(), nullable=False),
        sa.Column("amount_dzd", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("payment_method", sa.String(20), nullable=False),
        sa.Column("livemode", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("chargily_checkout_id", sa.String(100), nullable=True, unique=True),
        sa.Column("checkout_url", sa.String(1000), nullable=True),
        sa.Column("chargily_fees_dzd", sa.Integer(), nullable=True),
        sa.Column("last_event_id", sa.String(100), nullable=True),
        sa.Column("error", sa.String(255), nullable=True),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_billing_payments_merchant_id", "billing_payments", ["merchant_id"])
    op.create_index("ix_billing_payments_status", "billing_payments", ["status"])
    op.create_index("ix_billing_payments_merchant_created_at", "billing_payments", ["merchant_id", "created_at"])

    op.create_table(
        "credit_lots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("merchant_id", sa.Uuid(), sa.ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("payment_id", sa.Uuid(), sa.ForeignKey("billing_payments.id", ondelete="SET NULL"),
                  nullable=True, unique=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("remaining", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_credit_lots_merchant_id", "credit_lots", ["merchant_id"])
    op.create_index("ix_credit_lots_merchant_expires_at", "credit_lots", ["merchant_id", "expires_at"])


def downgrade() -> None:
    op.drop_table("credit_lots")
    op.drop_table("billing_payments")
    op.alter_column("merchants", "monthly_order_limit", server_default="1000")
    op.add_column("merchants", sa.Column("beta_access", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.drop_index("ix_merchants_plan_expires_at", table_name="merchants")
    op.drop_column("merchants", "plan_expires_at")
    op.drop_column("merchants", "plan_started_at")
    op.drop_column("merchants", "plan_interval")
