# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""add users access control and audit tracking

Revision ID: 005_users_and_access_control
Revises: 004_production_costs
Create Date: 2026-10-06 22:00:00.000000

Adiciona must_change_password e last_login_at em users, índice único case-insensitive
(COLLATE NOCASE) e rastreamento de user_id na tabela audit_logs (COOPERA v0.7).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "005_users_and_access_control"
down_revision: str | None = "004_production_costs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()

    # 1. Verifica defensivamente se existem colisões pré-existentes de username
    try:
        collisions = bind.execute(
            sa.text(
                "SELECT lower(username), count(*) FROM users "
                "GROUP BY lower(username) HAVING count(*) > 1;"
            )
        ).fetchall()
        if collisions:
            dups = [row[0] for row in collisions]
            raise RuntimeError(
                f"Inconsistência detectada: existem usernames duplicados ({dups}). "
                "Abortando migração."
            )
    except Exception as exc:
        if "no such table: users" not in str(exc):
            raise

    # 2. Adiciona colunas na tabela users
    op.add_column(
        "users",
        sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.add_column(
        "users",
        sa.Column("last_login_at", sa.DateTime(), nullable=True),
    )

    # 3. Cria índice único case-insensitive no SQLite
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username_nocase ON users (username COLLATE NOCASE);")

    # 4. Adiciona user_id e índice na tabela audit_logs
    op.add_column(
        "audit_logs",
        sa.Column("user_id", sa.String(36), nullable=True),
    )
    op.create_index("ix_audit_logs_user_id", "audit_logs", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_audit_logs_user_id", table_name="audit_logs")
    op.drop_column("audit_logs", "user_id")
    op.execute("DROP INDEX IF EXISTS ix_users_username_nocase;")
    op.drop_column("users", "last_login_at")
    op.drop_column("users", "must_change_password")
