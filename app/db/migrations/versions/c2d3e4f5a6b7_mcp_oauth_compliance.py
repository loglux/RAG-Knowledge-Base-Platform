"""MCP OAuth: resource indicators, grant families, client registration

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c2d3e4f5a6b7"
down_revision: Union[str, None] = "b1c2d3e4f5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("mcp_refresh_tokens", sa.Column("client_id", sa.String(512), nullable=True))
    op.add_column("mcp_refresh_tokens", sa.Column("resource", sa.String(2048), nullable=True))
    op.add_column("mcp_refresh_tokens", sa.Column("family_id", sa.String(36), nullable=True))
    op.create_index("ix_mcp_refresh_tokens_family_id", "mcp_refresh_tokens", ["family_id"])
    op.add_column("mcp_auth_codes", sa.Column("resource", sa.String(2048), nullable=True))
    op.add_column("mcp_auth_codes", sa.Column("family_id", sa.String(36), nullable=True))
    op.alter_column("mcp_auth_codes", "client_id", type_=sa.String(512))
    op.alter_column("mcp_auth_events", "client_id", type_=sa.String(512))
    op.create_table(
        "mcp_oauth_clients",
        sa.Column("client_id", sa.String(64), primary_key=True),
        sa.Column("client_name", sa.String(200), nullable=True),
        sa.Column("redirect_uris", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("mcp_oauth_clients")
    op.alter_column("mcp_auth_events", "client_id", type_=sa.String(255))
    op.alter_column("mcp_auth_codes", "client_id", type_=sa.String(255))
    op.drop_column("mcp_auth_codes", "family_id")
    op.drop_column("mcp_auth_codes", "resource")
    op.drop_index("ix_mcp_refresh_tokens_family_id", "mcp_refresh_tokens")
    op.drop_column("mcp_refresh_tokens", "family_id")
    op.drop_column("mcp_refresh_tokens", "resource")
    op.drop_column("mcp_refresh_tokens", "client_id")
