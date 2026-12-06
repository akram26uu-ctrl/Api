"""Learned risk model (LightGBM, silent): frozen per-order features and model versions.

Additive: two new tables.
"""

from alembic import op
import sqlalchemy as sa


revision = "b8e4d2a7c9f1"
down_revision = "a6f2c8d4e1b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "risk_model_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="candidate"),
        sa.Column("feature_schema_version", sa.String(30), nullable=False),
        sa.Column("model", sa.JSON(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("trained_on", sa.Integer(), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('candidate', 'active', 'retired')", name="ck_risk_model_versions_status"),
    )
    op.create_index("ix_risk_model_versions_status", "risk_model_versions", ["status"])
    op.create_index(
        "uq_risk_model_versions_one_active", "risk_model_versions", ["status"], unique=True,
        postgresql_where=sa.text("status = 'active'"), sqlite_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "risk_model_features",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.Uuid(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("merchant_id", sa.Uuid(), sa.ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("environment", sa.String(10), nullable=False),
        sa.Column("schema_version", sa.String(30), nullable=False),
        sa.Column("features", sa.JSON(), nullable=False),
        sa.Column("rules_score", sa.Integer(), nullable=False),
        sa.Column("ml_probability", sa.Float(), nullable=True),
        sa.Column(
            "ml_model_version_id", sa.Uuid(),
            sa.ForeignKey("risk_model_versions.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_risk_model_features_merchant_id", "risk_model_features", ["merchant_id"])
    op.create_index("ix_risk_model_features_created_at", "risk_model_features", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_risk_model_features_created_at", table_name="risk_model_features")
    op.drop_index("ix_risk_model_features_merchant_id", table_name="risk_model_features")
    op.drop_table("risk_model_features")
    op.drop_index("uq_risk_model_versions_one_active", table_name="risk_model_versions")
    op.drop_index("ix_risk_model_versions_status", table_name="risk_model_versions")
    op.drop_table("risk_model_versions")
