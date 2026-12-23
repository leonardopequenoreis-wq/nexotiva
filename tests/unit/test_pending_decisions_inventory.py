# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inventário das marcações "DECISÃO PENDENTE" (6/12/2026).

Pedido do responsável pelo produto: "Corrija todas as pendências antes da próxima implementação".
O levantamento achou marcações que ainda diziam "pendente" sobre pontos já decididos (incrementos 12,
13, 67 e 75). Elas foram reescritas com a decisão tomada.

Este teste fixa a lista das que continuam de fato em aberto: cada uma corresponde a um item B
(decisão de produto ou ciência) ou C (espera uma revisão do esquema) do relatório
"Nexotiva_Lista_De_Pendencias_Para_Aprovacao_2026-12-06.md". Uma marcação nova, ou uma que sumiu
porque a decisão foi tomada, precisa ser registrada aqui. Assim a lista não fica desatualizada sem
que ninguém perceba.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARKER = "DECISÃO PENDENTE"

# (arquivo relativo à raiz, quantas marcações) -> item do relatório
OPEN: dict[tuple[str, int], str] = {
    # Inc 152 (S01) foi decidido em 12/12/2026 ("Uma linha com o total") e implementado no Inc 160.
    # A1-A4 decididos em 20/12/2026 e aplicados no Inc 219 (lista em test_decided_points_no_longer_say_pending).
    # D1 e D2 (rodada 5) decididos em 21/12/2026; D5 e D6 adiados para antes da segunda estação.
    ("src/coopera/domain/custody.py", 1): (
        "Rodada 6 de qualidade (22/12/2026): de qual entrega sai a liberação que não cita entrega. Por "
        "enquanto, a mais antiga primeiro; só muda a exibição por entrega, não o saldo do cooperado"
    ),
    ("src/coopera/application/dtos.py", 1): (
        "Rodada 6 (22/12/2026): limite de estoque baixo igual (10) para qualquer unidade, ou um por produto"
    ),
    ("src/coopera/presentation/dialogs/sale_deliveries_dialog.py", 1): (
        "Rodada 6 (22/12/2026): se a devolução deve reduzir o valor da venda; por enquanto a tela avisa que não"
    ),
    ("src/coopera/utils/validators.py", 1): (
        "Rodada 6 (22/12/2026): preço com 3 ou 4 casas, que exige mudar o banco; por enquanto é recusado"
    ),
    ("src/coopera/application/sale_service.py", 2): (
        "Inc 216 (revisão do PR #17): atestado líquido pode chegar antes das baixas descontadas "
        "(D5, 21/12/2026: manter até haver várias estações); "
        "teste real de 23/12/2026: como desfazer um aceite que já conta em contrato ou contribuição"
    ),
    ("src/coopera/infrastructure/repositories/sale_repo.py", 1): (
        "Inc 216 (revisão do PR #14): origem imutável das baixas para apontar duplicidade após adesão "
        "(D6, 21/12/2026: na próxima revisão do esquema, antes da segunda estação)"
    ),
    ("src/coopera/application/sync/reconciliation_service.py", 2): (
        "Inc 213 (revisão do PR #16): baixas antigas com responsável acima de 100 caracteres na adesão; "
        "Inc 215 (revisão do PR #18): pendências do Inc 211 sem a marca de espera por atualização"
    ),
    ("src/coopera/infrastructure/database/migrations/versions/024_sale_ledger_sync_metadata.py", 1): (
        "Inc 213 (revisão do PR #16): vazios do livro de baixas em base já ativada para sincronização"
    ),
}


def _markers() -> Counter[str]:
    found: Counter[str] = Counter()
    files = [*ROOT.joinpath("src").rglob("*.py"), *ROOT.joinpath("docs").rglob("*.md")]
    for path in files:
        count = path.read_text(encoding="utf-8").count(MARKER)
        if count:
            found[path.relative_to(ROOT).as_posix()] = count
    return found


def test_open_decisions_match_the_approved_list():
    expected = dict(OPEN.keys())  # chaves (arquivo, quantidade) -> {arquivo: quantidade}
    assert dict(_markers()) == expected


def test_decided_points_no_longer_say_pending():
    decided = {
        "src/coopera/application/sync/management_service.py": "exclude_divergent",  # inc. 13
        "src/coopera/domain/entities.py": (
            "Data como escrita",  # inc. 67
            "Criar a baixa junto",  # A1, inc. 219
            "Alertar Conferir",  # A2, inc. 219
        ),
        "src/coopera/application/sale_service.py": (
            "Manter Outras despesas",  # A3, inc. 219
            "Decisão D1",  # rodada 5, R5-03: recusar cancelamento com baixa ativa
        ),
        "src/coopera/presentation/views/sales_view.py": "decisão D1",  # rodada 5, R5-03
        "src/coopera/domain/money_dates.py": "Manter o aviso no piloto",  # D2, rodada 5, R5-06
        "src/coopera/presentation/components/sidebar.py": "Manter oculto",  # A4, inc. 219
        "tests/integration/test_sale_date_two_stations_multiprocess.py": "Descartar todas de uma vez",  # inc. 75
        "tests/integration/test_recovery_apply.py": "exclude_divergent",  # inc. 13
        "tests/integration/test_peer_revocation.py": "declaração escrita do administrador",  # inc. 12
        "src/coopera/application/receiving_service.py": "Exigir observação",  # B1 / D-07, inc. 77
        "src/coopera/domain/receiving.py": "Exigir observação",  # B1 / D-07, inc. 77
        "src/coopera/application/report_service.py": (
            "As duas, separadas",  # B2, inc. 78
            "Agrupar abaixo de 5",  # extrator, inc. 173
        ),
        "src/coopera/domain/calculations.py": "Manter e explicar",  # B3, inc. 79
        "src/coopera/application/audit_service.py": "Manter as duas",  # B4, inc. 80
        "src/coopera/application/sync/refusal_messages.py": "Varrer e completar",  # B5, inc. 82
        "src/coopera/application/sync/spoke_join.py": (
            "Manter rigoroso",  # B7, inc. 83
            '"C3-a"',  # C3, inc. 146 (migração 020)
        ),
        "src/coopera/infrastructure/repositories/cooperative_repo.py": '"C1-a"',  # C1, inc. 146
        "docs/offline-first.md": '"C3-a"',  # C3 (documentação), inc. 146
        "src/coopera/application/sync/recovery_evidence.py": (
            "Vale até a geração mudar",  # B8, inc. 84
            "Mostrar, sem recusar",  # B9, inc. 85
        ),
        "src/coopera/application/sync/recovery_quarantine.py": "Devolver tudo",  # B10, inc. 86
        "src/coopera/application/sync/local_mutation_coordinator.py": "Manter recusa e explicar",  # B11, inc. 87
        "src/coopera/domain/device_identity.py": "Manter recusa e explicar",  # B11, inc. 87
        "docs/atualizacao.md": "Deixar como está",  # B12, inc. 88
        "src/coopera/presentation/styles/tokens.py": "Corrigir só ao ativar o tema",  # B13, inc. 89
        "src/coopera/application/automatic_contribution_service.py": (
            "Manter ordem de registro",  # A05 R2 origens, inc. 141
            "Manter sem registro",  # A05 R2 recusa na mediada, inc. 141
        ),
        "src/coopera/application/sale_delivery_service.py": (
            "Manter bloqueado",  # A05 R1 devolução após aceite, inc. 141
            "Manter em dois passos",  # A05 R1 reentrega, inc. 141
        ),
        "src/coopera/application/contract_fulfillment_service.py": "Manter saldo do contrato",  # A05 R1, inc. 143
        "src/coopera/application/logistics_service.py": "Manter um recebimento",  # A05 coleta coletiva, inc. 143
        "src/coopera/domain/value_objects.py": "Manter sem acesso",  # A04, inc. 144
        "src/coopera/application/custody_authorization_service.py": (
            "Só Reprovado bloqueia",  # A06 laudo condicional/pendente, inc. 144
            "Manter sem bloqueio",  # A06 estoque próprio com laudo reprovado, inc. 144
        ),
        "src/coopera/application/sync/station_local.py": "Cada estação mantém o seu",  # A02, inc. 145
        "src/coopera/application/contribution_service.py": (
            "Uma linha com o total",  # S01, inc. 160
            "Só Admin e Gestor",  # apuração particular, inc. 163
        ),
        "src/coopera/utils/private_storage.py": "Restringir novas + avisar",  # S09, inc. 163
        "src/coopera/application/storage_security_service.py": "Restringir novas + avisar",  # S09, inc. 163
        "src/coopera/application/commercial_operation_service.py": "Só Admin e Gestor",  # S01b, inc. 160
        "src/coopera/application/price_fixation_service.py": "Bloquear como custódia",  # N12b, inc. 171
        "src/coopera/application/auth_service.py": "Contar como no login",  # N11, inc. 172
        "src/coopera/application/dashboard_service.py": "Manter o total",  # alerta do painel, inc. 173
        "src/coopera/presentation/views/production_view.py": "Manter só apontamento",  # U1, inc. 223
    }
    still_open = dict(OPEN.keys())
    for relative, decision in decided.items():
        text = ROOT.joinpath(relative).read_text(encoding="utf-8")
        assert text.count(MARKER) == still_open.get(relative, 0), relative
        for phrase in decision if isinstance(decision, tuple) else (decision,):
            assert phrase in text, (relative, phrase)
