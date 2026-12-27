"""add mcp oauth tables

Revision ID: 20261228_000001
Revises: 20261226_000001
Create Date: 2026-12-28 00:10:00
"""

from alembic import op
import sqlalchemy as sa


revision = "20261228_000001"
down_revision = "20261226_000001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mcp_oauth_clients",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.String(length=120), nullable=False),
        sa.Column("client_secret_hash", sa.String(length=64), nullable=True),
        sa.Column("client_name", sa.String(length=160), nullable=False),
        sa.Column("redirect_uris", sa.JSON(), nullable=False),
        sa.Column("is_dynamic", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_mcp_oauth_clients_client_id"),
        "mcp_oauth_clients",
        ["client_id"],
        unique=True,
    )

    op.create_table(
        "mcp_oauth_authorization_codes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.String(length=120), nullable=False),
        sa.Column("redirect_uri", sa.Text(), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("code_challenge", sa.String(length=255), nullable=True),
        sa.Column("code_challenge_method", sa.String(length=16), nullable=True),
        sa.Column("resource", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_mcp_oauth_authorization_codes_code_hash"),
        "mcp_oauth_authorization_codes",
        ["code_hash"],
        unique=True,
    )
    op.create_index(
        op.f("ix_mcp_oauth_authorization_codes_user_id"),
        "mcp_oauth_authorization_codes",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_mcp_oauth_authorization_codes_client_id"),
        "mcp_oauth_authorization_codes",
        ["client_id"],
        unique=False,
    )

    op.create_table(
        "mcp_oauth_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.String(length=120), nullable=False),
        sa.Column("access_token_prefix", sa.String(length=16), nullable=False),
        sa.Column("access_token_hash", sa.String(length=64), nullable=False),
        sa.Column("refresh_token_hash", sa.String(length=64), nullable=True),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("resource", sa.Text(), nullable=True),
        sa.Column("access_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("refresh_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_mcp_oauth_tokens_user_id"),
        "mcp_oauth_tokens",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_mcp_oauth_tokens_client_id"),
        "mcp_oauth_tokens",
        ["client_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_mcp_oauth_tokens_access_token_hash"),
        "mcp_oauth_tokens",
        ["access_token_hash"],
        unique=True,
    )
    op.create_index(
        op.f("ix_mcp_oauth_tokens_refresh_token_hash"),
        "mcp_oauth_tokens",
        ["refresh_token_hash"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_mcp_oauth_tokens_refresh_token_hash"), table_name="mcp_oauth_tokens")
    op.drop_index(op.f("ix_mcp_oauth_tokens_access_token_hash"), table_name="mcp_oauth_tokens")
    op.drop_index(op.f("ix_mcp_oauth_tokens_client_id"), table_name="mcp_oauth_tokens")
    op.drop_index(op.f("ix_mcp_oauth_tokens_user_id"), table_name="mcp_oauth_tokens")
    op.drop_table("mcp_oauth_tokens")

    op.drop_index(
        op.f("ix_mcp_oauth_authorization_codes_client_id"),
        table_name="mcp_oauth_authorization_codes",
    )
    op.drop_index(
        op.f("ix_mcp_oauth_authorization_codes_user_id"),
        table_name="mcp_oauth_authorization_codes",
    )
    op.drop_index(
        op.f("ix_mcp_oauth_authorization_codes_code_hash"),
        table_name="mcp_oauth_authorization_codes",
    )
    op.drop_table("mcp_oauth_authorization_codes")

    op.drop_index(op.f("ix_mcp_oauth_clients_client_id"), table_name="mcp_oauth_clients")
    op.drop_table("mcp_oauth_clients")
