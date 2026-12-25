# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Dados que ficam só na estação onde foram lançados (A02, Inc 123).

Decisão do responsável pelo produto (9/12/2026, "Só na estação + trava" e "Aviso na tela"): as
tabelas criadas nos esquemas 013-018 não entram na sincronização entre estações. Para não deixar
registros soltos (apontando para vendas, recebimentos ou cooperados apagados na readesão), a estação
que tem esses lançamentos não entra nem readere. Registros inativados também contam, pois continuam
no banco.

Revisão de 25/12/2026: preparar o pacote só lê a base, e a estação nova fica igual à que já estava na
rede. A trava deixou de valer para quem prepara; a tela diz antes o que a outra estação não vai ver.

Fórmula da trava: bloqueia quando ``sum(count(*) de cada tabela de STATION_LOCAL_MODELS) > 0``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coopera.application.dtos import AUDIT_ENTITY_LABELS
from coopera.domain.exceptions import ValidationError
from coopera.infrastructure.database.models import (
    BankStatementEntryModel,
    CollectionPointModel,
    CollectionScheduleModel,
    CommercialContractItemModel,
    CommercialContractModel,
    CommercialOperationDeliveryModel,
    CommercialOperationModel,
    ContractItemSaleLinkModel,
    ContributionAssessmentModel,
    ContributionPolicyModel,
    CooperativeFeatureProfileModel,
    CustodyAuthorizationModel,
    DeliveryRejectionDestinationModel,
    FinancialTitleModel,
    FinancialTitleSettlementModel,
    MemberSupplyCommitmentModel,
    OperationalDocumentModel,
    PriceFixationModel,
    QualityInspectionModel,
    SaleDeliveryModel,
    SaleItemMemberOriginModel,
    StockReservationModel,
)

STATION_LOCAL_MODELS: tuple[tuple[str, Any], ...] = (
    ("FinancialTitle", FinancialTitleModel),
    ("FinancialTitleSettlement", FinancialTitleSettlementModel),
    ("ContributionPolicy", ContributionPolicyModel),
    ("ContributionAssessment", ContributionAssessmentModel),
    ("CommercialOperation", CommercialOperationModel),
    ("CustodyAuthorization", CustodyAuthorizationModel),
    ("StockReservation", StockReservationModel),
    ("SaleDelivery", SaleDeliveryModel),
    ("OperationalDocument", OperationalDocumentModel),
    ("BankStatementEntry", BankStatementEntryModel),
    ("CommercialContract", CommercialContractModel),
    ("CommercialContractItem", CommercialContractItemModel),
    ("MemberSupplyCommitment", MemberSupplyCommitmentModel),
    ("CollectionPoint", CollectionPointModel),
    ("CollectionSchedule", CollectionScheduleModel),
    ("PriceFixation", PriceFixationModel),
    ("QualityInspection", QualityInspectionModel),
    # A05 (Inc 126, esquema 019)
    ("ContractItemSaleLink", ContractItemSaleLinkModel),
    ("SaleItemMemberOrigin", SaleItemMemberOriginModel),
    ("CommercialOperationDelivery", CommercialOperationDeliveryModel),
    ("DeliveryRejectionDestination", DeliveryRejectionDestinationModel),
)

# DECISÃO (11/12/2026, responsável pelo produto: "Cada estação mantém o seu"): o perfil de módulos
# é só configuração desta estação (não aponta para outros registros), então não trava
# adesão/readesão e não é copiado de outra estação.
STATION_LOCAL_CONFIG_MODELS: tuple[Any, ...] = (CooperativeFeatureProfileModel,)

STATION_LOCAL_NOTICE = (
    "Atenção: títulos, contribuições, custódia, reservas, entregas, contratos, conciliação bancária, "
    "documentos, coleta, fixação de preço e laudos de qualidade ficam só nesta estação e não são "
    "enviados às outras. Lance esses módulos sempre na mesma estação. O preço só pode ser fixado na estação principal."
)


def station_local_counts(session: Session) -> dict[str, int]:
    """Quantidade de registros (inclusive inativados) por tabela local; só as que têm dados."""
    counts: dict[str, int] = {}
    for entity_name, model in STATION_LOCAL_MODELS:
        total = session.scalar(select(func.count()).select_from(model)) or 0
        if total:
            counts[entity_name] = int(total)
    return counts


def station_local_labels(session: Session) -> list[tuple[str, int]]:
    """As mesmas quantidades, com o nome que aparece na tela."""
    return [(AUDIT_ENTITY_LABELS.get(name, name), total) for name, total in station_local_counts(session).items()]


def raise_if_station_local_data(session: Session, *, action: str) -> None:
    """Recusa ``action`` (ex.: "entrar ou readerir na sincronização") se houver lançamentos só desta estação."""
    found = station_local_labels(session)
    if not found:
        return
    listed = "; ".join(f"{label}: {total}" for label, total in found)
    raise ValidationError(
        f"Não é possível {action}: esta estação tem lançamentos que ficam só nesta estação e não são "
        f"sincronizados ({listed}). Para não deixar registros soltos, só entra uma estação sem "
        "esses lançamentos."
    )
