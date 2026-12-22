# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Persist authentication generations and recent login failures."""

import sqlalchemy as sa
from alembic import op

revision = "008_auth_session_protection"
down_revision = "007_sync_v09_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("session_generation", sa.String(36), nullable=False, server_default="legacy"),
    )
    op.create_table(
        "auth_login_failures",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("sync_status", sa.String(32), nullable=False),
        sa.Column("username_key", sa.String(64), nullable=False),
    )
    op.create_index("ix_auth_login_failures_created_at", "auth_login_failures", ["created_at"])
    op.create_index("ix_auth_login_failures_username_key", "auth_login_failures", ["username_key"])


def downgrade() -> None:
    op.drop_table("auth_login_failures")
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("session_generation")
