# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 218 — categorias financeiras padrão no pacote de adesão (achado do Inc 208).

Antes, cada estação criava as categorias padrão com identificador próprio na primeira consulta.
Se a principal ainda não tinha consultado o caixa ao gerar a adesão, as duas criavam as suas; as da
estação nova eram recusadas na principal por nome repetido, e os lançamentos de caixa dela ficavam
aguardando a categoria para sempre (a baixa chegava, o caixa não). Agora a principal cria as
categorias padrão antes de gerar o pacote, e a estação nova as recebe.
"""

from decimal import Decimal

from sqlalchemy import select

from coopera.application.bootstrap import build_application_services
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import (
    FinancialCategoryModel,
    FinancialTransactionModel,
    SyncInboxEventModel,
)
from tests.integration.test_inc204_sale_payments import _receive, _send, _spoke
from tests.integration.test_sale_payment_settlement import _seed_pending_sale
from tests.integration.test_ux_jornada_09_sincronizacao import (
    _activate_and_pair_via_services,
    _as_device,
    _make_user,
    two_stations,  # noqa: F401
)


def _categories(session):
    return sorted(session.execute(select(FinancialCategoryModel.id, FinancialCategoryModel.name)).all())


def test_join_package_carries_default_categories_so_spoke_cash_reaches_the_hub(
    two_stations, tmp_path, monkeypatch  # noqa: F811
):
    st = two_stations
    assert _categories(st["hub_session"]) == []  # a principal nunca consultou o caixa
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)

    hub_categories = _categories(st["hub_session"])
    assert len(hub_categories) == 12
    assert _categories(st["spoke_session"]) == hub_categories  # mesmos identificadores

    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    _send(st, "hub", "spoke", tmp_path / "venda.coopera-data")
    with _as_device(monkeypatch, st["spoke_id"]):
        _receive(st, "hub", "spoke", tmp_path / "venda.coopera-data")
        with SessionContext.scope_user(_make_user(UserRole.FINANCEIRO, "caixa.posto")):
            _spoke(st).register_sale_payment(sale.id, received_amount="200,00")
        assert _categories(st["spoke_session"]) == hub_categories  # a consulta não criou outras
        _send(st, "spoke", "hub", tmp_path / "posto.coopera-data")
    _receive(st, "spoke", "hub", tmp_path / "posto.coopera-data")

    waiting = st["hub_session"].scalars(
        select(SyncInboxEventModel.entity_type).where(SyncInboxEventModel.status != "APPLIED")
    ).all()
    assert waiting == []
    hub_cash = st["hub_session"].scalars(select(FinancialTransactionModel.amount)).all()
    assert hub_cash == [Decimal("200.00")]
    assert sv.sale_service.get_sale_payment_progress(sale.id)[0] == Decimal("200.00")


def test_join_does_not_duplicate_categories_the_hub_already_has(two_stations, tmp_path, monkeypatch):  # noqa: F811
    st = two_stations
    sv = build_application_services()
    # R5-05: a consulta não cria mais as categorias; o primeiro lançamento (escrita explícita) cria.
    with SessionContext.scope_user(_make_user(UserRole.FINANCEIRO, "caixa.sede")):
        assert sv.finance_service.ensure_default_categories() == 12
        before = [c.name for c in sv.finance_service.list_categories()]
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    assert sorted(n for _, n in _categories(st["hub_session"])) == sorted(before)
    assert _categories(st["spoke_session"]) == _categories(st["hub_session"])
