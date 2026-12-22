# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 211 — metadados de sincronização obrigatórios no livro de baixas (revisão do PR #13).

As migrações 022 e 023 criaram ``sale_payments``, ``sale_payment_reversals`` e
``sale_payment_reviews`` aceitando vazio em ``created_at``, ``updated_at``, ``version`` e
``sync_status``. O modelo (``SyncMixin``) e as tabelas da 017 exigem esses campos. Esta migração
alinha o banco ao modelo:

* preenche os vazios que existirem (data de criação ou de atualização conhecida, versão 1 e
  ``LOCAL_ONLY``);
* torna os quatro campos obrigatórios. ``device_id`` e ``deleted_at`` continuam opcionais, como
  no modelo.

O SQLite reconstrói cada tabela; índices, chaves estrangeiras e a restrição "valor maior que zero"
vêm junto da tabela original (sem duplicar).
A descida só volta a aceitar vazio: nenhum dado é apagado.

DECISÃO PENDENTE (Inc 213, revisão do PR #16): numa base já ativada para sincronização, preencher
um vazio muda o registro sem atualizar a cabeça de sincronização, e a adesão seguinte acusaria
divergência. Hoje não há base em uso com vazios no livro de baixas (só dados sintéticos); se houver,
decidir a reparação coordenada antes de atualizar.
"""

import sqlalchemy as sa
from alembic import op

revision = "024_sale_ledger_sync_metadata"
down_revision = "023_sale_payment_reversals"
branch_labels = None
depends_on = None

TABLES = ("sale_payments", "sale_payment_reversals", "sale_payment_reviews")


def _alter(table: str, *, nullable: bool) -> None:
    with op.batch_alter_table(table, recreate="always") as batch:
        batch.alter_column("created_at", existing_type=sa.DateTime(), nullable=nullable)
        batch.alter_column("updated_at", existing_type=sa.DateTime(), nullable=nullable)
        batch.alter_column("version", existing_type=sa.Integer(), nullable=nullable)
        batch.alter_column("sync_status", existing_type=sa.String(32), nullable=nullable)


def upgrade() -> None:
    for table in TABLES:
        t = sa.table(
            table, sa.column("created_at"), sa.column("updated_at"), sa.column("version"), sa.column("sync_status")
        )
        now = sa.func.current_timestamp()
        op.execute(
            t.update().values(
                created_at=sa.func.coalesce(t.c.created_at, t.c.updated_at, now),
                updated_at=sa.func.coalesce(t.c.updated_at, t.c.created_at, now),
                version=sa.func.coalesce(t.c.version, 1),
                sync_status=sa.func.coalesce(t.c.sync_status, "LOCAL_ONLY"),
            )
        )
        _alter(table, nullable=False)


def downgrade() -> None:
    for table in TABLES:
        _alter(table, nullable=True)
