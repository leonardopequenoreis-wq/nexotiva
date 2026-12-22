# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Add missing performance indexes and active CPF partial unique index."""

import sqlalchemy as sa
from alembic import op

revision = "009_performance_indexes_and_cpf_uniqueness"
down_revision = "008_auth_session_protection"
branch_labels = None
depends_on = None

_PERFORMANCE_INDEXES = (
    ("ix_sales_sale_date", "sales", "sale_date"),
    ("ix_sales_payment_status", "sales", "payment_status"),
    ("ix_audit_logs_user", "audit_logs", "user"),
    ("ix_audit_logs_action", "audit_logs", "action"),
    ("ix_audit_logs_entity_id", "audit_logs", "entity_id"),
    ("ix_buyers_buyer_type", "buyers", "buyer_type"),
    ("ix_production_records_lot_or_location", "production_records", "lot_or_location"),
    ("ix_inventory_movements_created_at", "inventory_movements", "created_at"),
)


_NORMALIZED_CPF_SQL = (
    "replace(replace(replace(replace(trim(cpf), '.', ''), '-', ''), ' ', ''), '/', '')"
)


def _mask_cpf(value: object) -> str:
    """Mascara CPF para diagnóstico sem expor dado pessoal completo em logs/stderr."""
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) >= 4:
        return f"***.***.*{digits[-4:-2]}-{digits[-2:]}"
    return "***"


def upgrade() -> None:
    bind = op.get_bind()

    # Pré-verificação explícita de colisões de CPF normalizado ANTES de criar índices,
    # evitando deixar índices parciais quando houver duplicidade a regularizar.
    duplicates = bind.execute(
        # Semgrep: _NORMALIZED_CPF_SQL é constante deste arquivo; nada vem do usuário.
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
        sa.text(
            f"SELECT {_NORMALIZED_CPF_SQL} AS norm_cpf, COUNT(*) AS cnt "
            "FROM members "
            "WHERE cpf IS NOT NULL AND trim(cpf) != '' AND deleted_at IS NULL "
            f"GROUP BY {_NORMALIZED_CPF_SQL} "
            "HAVING COUNT(*) > 1;"
        )
    ).fetchall()
    if duplicates:
        sample = ", ".join(f"{_mask_cpf(row[0])} ({row[1]}x)" for row in duplicates[:5])
        raise RuntimeError(
            "Não foi possível aplicar a migração 009 porque existem cooperados cadastrados "
            "(não excluídos, incluindo inativos) com o mesmo CPF (após normalização de dígitos): "
            f"{sample}. Revise e regularize os cadastros duplicados manualmente antes de repetir "
            "a migração; nenhum índice foi criado e nenhum registro foi removido automaticamente."
        )

    for idx_name, table_name, column_name in _PERFORMANCE_INDEXES:
        bind.execute(
            # Semgrep: índice, tabela e coluna vêm da tupla fixa _PERFORMANCE_INDEXES acima.
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
            sa.text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table_name} ({column_name});")
        )

    # Índice único parcial sobre CPF normalizado para impedir duplicidade concorrente
    # entre cooperados ativos, independente de pontuação (ex.: 123.456.789-01 vs 12345678901).
    bind.execute(
        # Semgrep: _NORMALIZED_CPF_SQL é constante deste arquivo; nada vem do usuário.
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_members_cpf_active "
            f"ON members ({_NORMALIZED_CPF_SQL}) "
            "WHERE cpf IS NOT NULL AND trim(cpf) != '' AND deleted_at IS NULL;"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("DROP INDEX IF EXISTS ux_members_cpf_active;"))
    for idx_name, _table_name, _column_name in reversed(_PERFORMANCE_INDEXES):
        # Semgrep: o nome do índice vem da tupla fixa _PERFORMANCE_INDEXES acima.
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
        bind.execute(sa.text(f"DROP INDEX IF EXISTS {idx_name};"))
