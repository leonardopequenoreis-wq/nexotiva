# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 213 — correções da revisão automática do PR #16 (Inc 211), 18/12/2026.

1. Tipos proibidos na sincronização (usuários, auditoria...) voltam a ser recusados: não ficam
   aguardando nem travam os registros seguintes da mesma estação.
2. Tipo de registro de uma versão mais nova aparece com aviso próprio e não pode ser descartado.
3. "Tentar aplicar de novo" reaplica a fila depois de atualizar, sem esperar outro pacote.
4. Operador antigo com login fora do formato continua editável; a regra vale ao criar o login.
Os achados sobre dados gravados antes do Inc 211 (responsável longo, vazios na 024) ficam como
DECISÃO PENDENTE: não há base em uso com eles.
"""

from decimal import Decimal
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox
from sqlalchemy import select

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import UserCreateDTO, UserUpdateDTO
from coopera.application.session_context import SessionContext
from coopera.application.sync import reconciliation_service
from coopera.application.sync.reconciliation_service import ReconciliationSummary
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import SalePaymentModel, SyncInboxEventModel, UserModel
from tests.integration.test_discard_waiting_on_refused import _pending, _view
from tests.integration.test_inc204_sale_payments import _cash, _receive, _send
from tests.integration.test_restore_admin_and_logging_inc166 import ADMIN_PASSWORD
from tests.integration.test_sale_payment_settlement import _seed_pending_sale
from tests.integration.test_ux_jornada_09_sincronizacao import (
    _activate_and_pair_via_services,
    _as_device,
    _make_user,
    two_stations,  # noqa: F401
)

ROOT = Path(__file__).resolve().parents[2]


def _payment_held_by_old_station(st, tmp_path, monkeypatch):
    """A sede recebe R$ 300; o posto, numa versão que não conhece baixas, guarda a baixa aguardando."""
    _activate_and_pair_via_services(st, tmp_path, monkeypatch)
    sv = build_application_services()
    sv.sale_service.finance_repo.ensure_default_categories()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    _send(st, "hub", "spoke", tmp_path / "sede.coopera-data")


def _receive_on_old_station(st, tmp_path, monkeypatch):
    full_map = reconciliation_service.ENTITY_MODEL_MAP
    old_station = {name: model for name, model in full_map.items() if name != "SalePayment"}
    monkeypatch.setattr(reconciliation_service, "ENTITY_MODEL_MAP", old_station)
    _receive(st, "hub", "spoke", tmp_path / "sede.coopera-data")
    monkeypatch.setattr(reconciliation_service, "ENTITY_MODEL_MAP", full_map)
    spoke = st["spoke_session"]
    spoke.expire_all()
    return spoke.scalars(
        select(SyncInboxEventModel).where(SyncInboxEventModel.entity_type == "SalePayment")
    ).one()


def test_newer_record_type_is_flagged_cannot_be_discarded_and_retry_applies_it(
    two_stations, tmp_path, monkeypatch  # noqa: F811
):
    st = two_stations
    _payment_held_by_old_station(st, tmp_path, monkeypatch)
    with _as_device(monkeypatch, st["spoke_id"]):
        held = _receive_on_old_station(st, tmp_path, monkeypatch)
        full_map = reconciliation_service.ENTITY_MODEL_MAP
        monkeypatch.setattr(
            reconciliation_service, "ENTITY_MODEL_MAP", {k: v for k, v in full_map.items() if k != "SalePayment"}
        )
        (pend,) = st["spoke_sync"].list_pending_dependency_events()
        assert (pend.entity_type, pend.needs_update) == ("SalePayment", True)
        with pytest.raises(ValidationError, match="versão mais nova do Nexotiva e não pode ser descartado"):
            st["spoke_sync"].reject_pending_dependency_event(pend.event_id, reason="Não sei o que é")
        spoke = st["spoke_session"]
        spoke.expire_all()
        assert spoke.scalar(select(SyncInboxEventModel.status).where(SyncInboxEventModel.event_id == held.event_id)) == "PENDING_DEPENDENCY"

        # Depois de atualizar: sem outro pacote, "Tentar aplicar de novo" aplica a baixa e o caixa.
        monkeypatch.setattr(reconciliation_service, "ENTITY_MODEL_MAP", full_map)
        summaries = st["spoke_sync"].retry_pending_events()
        assert sum(s.applied_count for s in summaries) >= 2
        spoke.expire_all()
        assert spoke.scalars(select(SalePaymentModel.amount)).all() == [Decimal("300.00")]
        assert _cash(spoke) == [Decimal("300.00")]
        assert st["spoke_sync"].list_pending_dependency_events() == []


def test_forbidden_record_type_is_refused_and_does_not_hold_the_station(
    two_stations, tmp_path, monkeypatch  # noqa: F811
):
    st = two_stations
    _payment_held_by_old_station(st, tmp_path, monkeypatch)
    with _as_device(monkeypatch, st["spoke_id"]):
        held = _receive_on_old_station(st, tmp_path, monkeypatch)
        spoke = st["spoke_session"]
        # Um registro de auditoria chegando por sincronização: nenhuma atualização o torna aplicável.
        held.entity_type = "AuditLog"
        spoke.commit()
        assert reconciliation_service.is_unknown_entity_type("AuditLog") is False
        st["spoke_sync"].retry_pending_events()
        spoke.expire_all()
        assert spoke.scalar(select(SyncInboxEventModel.status).where(SyncInboxEventModel.event_id == held.event_id)) == "REJECTED"
        assert st["spoke_sync"].list_pending_dependency_events() == []
        assert _cash(spoke) == [Decimal("300.00")]  # o que vinha depois não ficou preso


def test_pending_screen_explains_the_update_and_offers_retry_instead_of_discard(monkeypatch):
    pend = _pending(
        entity_type="SalePaymentV2", waiting_on_entity_type=None, waiting_on_entity_id=None,
        waiting_on_rejection_code=None, waiting_on_rejection_reason=None, needs_update=True,
    )
    view, service = _view(pend)
    assert view.table_pending.item(0, 6).text() == "Versão mais nova: atualize esta estação"
    assert "Atualize esta estação" in view.lbl_pending_explanation.text()
    assert "Não dá para descartar" in view.lbl_pending_explanation.text()
    assert not view.btn_reject_pending.isEnabled()
    assert "versão mais nova" in view.btn_reject_pending.toolTip()
    assert view.btn_retry_pending.isEnabled()

    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kw: shown.append(args[2]))
    service.retry_pending_events.return_value = [ReconciliationSummary("o", 2, 0, 0)]
    service.list_pending_dependency_events.return_value = []
    assert view.retry_pending() == 2
    service.retry_pending_events.assert_called_once_with()
    assert shown == ["2 alterações aplicadas.\n1 alteração continua aguardando na caixa de entrada."]
    assert not view.btn_retry_pending.isEnabled()
    view.close()

    view, _ = _view(_pending())  # pendência comum: o descarte continua disponível
    assert view.btn_reject_pending.isEnabled()
    view.close()


def test_old_operator_outside_the_login_format_can_still_be_edited(db_session):
    sv = build_application_services()
    with SessionContext.scope_user(_make_user(UserRole.ADMINISTRADOR, "admin.sede")):
        with pytest.raises(ValidationError, match="no máximo 100 caracteres"):
            sv.user_service.create_user(UserCreateDTO("c" * 101, "Caixa Antigo", UserRole.FINANCEIRO, ADMIN_PASSWORD))
        user = sv.user_service.create_user(UserCreateDTO("caixa.antigo", "Caixa", UserRole.FINANCEIRO, ADMIN_PASSWORD))
        db_session.get(UserModel, user.id).username = "c" * 101  # gravado antes do Inc 211
        db_session.commit()
        updated = sv.user_service.update_user(
            UserUpdateDTO(user.id, "Caixa do Posto", UserRole.FINANCEIRO, is_active=False)
        )
    assert (updated.full_name, updated.is_active) == ("Caixa do Posto", False)

    _, sale = _seed_pending_sale(sv)
    with SessionContext.scope_user(_make_user(UserRole.ADMINISTRADOR, "a" * 101)):
        with pytest.raises(ValidationError, match="Peça ao Administrador um novo login"):
            sv.sale_service.register_sale_payment(sale.id, received_amount="100,00")


def test_update_guide_explains_newer_records_and_retry():
    text = (ROOT / "docs" / "atualizacao.md").read_text(encoding="utf-8")
    assert "“Versão mais nova: atualize esta estação”. Ele não pode ser descartado." in text
    assert "use **Tentar aplicar de novo** nas pendências" in text
