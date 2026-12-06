"""team members: per-member permissions and email invitations"""
from alembic import op
import sqlalchemy as sa

revision = "0005_team_members"
down_revision = "0004_encrypted_dashboard_credentials"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("memberships", sa.Column("permissions", sa.JSON(), nullable=True))
    op.add_column("memberships", sa.Column("invited_by_user_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_memberships_invited_by_user", "memberships", "users",
                          ["invited_by_user_id"], ["id"], ondelete="SET NULL")
    op.create_table(
        "team_invitations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("permissions", sa.JSON(), nullable=False),
        sa.Column("invited_by_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_team_invitations_organization_id", "team_invitations", ["organization_id"])
    op.create_index("ix_team_invitations_email", "team_invitations", ["email"])
    op.create_index("ix_team_invitations_token_hash", "team_invitations", ["token_hash"])


def downgrade():
    op.drop_table("team_invitations")
    op.drop_constraint("fk_memberships_invited_by_user", "memberships", type_="foreignkey")
    op.drop_column("memberships", "invited_by_user_id")
    op.drop_column("memberships", "permissions")
