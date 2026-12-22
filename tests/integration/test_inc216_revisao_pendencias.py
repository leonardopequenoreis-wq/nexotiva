# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 216 — comentários ainda abertos das revisões dos PRs #14, #15 e #17, 20/12/2026.

1. Motivo e comprovante com caracteres de controle são recusados aqui, como a outra estação faz.
2. Estorno e conferência recebidos têm de bater com as baixas citadas (mesma venda, mesmo valor).
3. Saldo atestado recebido precisa de origem conhecida e motivo não vazio.
4. Venda com possível baixa em duplicidade não conferida não pode ser atestada.
5. Evidências do atestado mostram o horário local; o valor não vem sugerido.
6. Livro de venda parcial antiga mostra recebido e saldo "a conferir".
7. A justificativa do atestado aparece na tela; com várias candidatas, o gestor escolhe a outra baixa.
"""

import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QInputDialog
from sqlalchemy import select

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import LegacyAttestationEvidenceDTO, SaleDTO
from coopera.application.sync.projections import project_sync_payload
from coopera.application.sync.reconciliation_service import (
    SyncReconciliationService,
    validate_sale_payment_record,
)
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import AuditAction, UserRole
from coopera.infrastructure.database.models import (
    AuditLogModel,
    SalePaymentModel,
    SalePaymentReversalModel,
    SalePaymentReviewModel,
)
from coopera.presentation.dialogs.sale_payments_dialog import (
    AttestLegacyBalanceDialog,
    SalePaymentsDialog,
)
from tests.integration.test_inc210_legacy_attestation import _as, _legacy_sale
from tests.integration.test_inc212_pr15_review import _attest, _reverse
from tests.integration.test_sale_payment_settlement import _seed_pending_sale


def _apply(db_session, entity_type, row_model, **changes):
    (row,) = db_session.scalars(select(row_model)).all()
    columns = {c.name: getattr(row, c.name) for c in row_model.__table__.columns}
    new_id = str(uuid.uuid4())
    payload = project_sync_payload(entity_type, columns | {"id": new_id, **changes})
    SyncReconciliationService(db_session)._apply_payload_to_orm(
        entity_type=entity_type, entity_id=new_id, payload=payload, device_id="dev-remoto", now=datetime.now(UTC)
    )


def test_control_characters_in_reason_or_receipt_are_refused_before_saving(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    (payment,) = sv.sale_service.get_payment_ledger(sale.id).entries
    with _as(UserRole.GESTOR):
        with pytest.raises(ValidationError, match="motivo do estorno não pode ter caracteres de controle"):
            sv.sale_service.reverse_sale_payment(payment.id, reason="Pix\x00 devolvido")
        with pytest.raises(ValidationError, match="comprovante não pode ter caracteres de controle"):
            sv.sale_service.reverse_sale_payment(payment.id, reason="Pix devolvido", receipt_reference="E2E\x01")
    assert db_session.scalars(select(SalePaymentReversalModel)).all() == []


def test_remote_reversal_or_review_must_match_the_cited_payments(db_session):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    _, other_sale = _seed_pending_sale(sv, suffix="2")
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    sv.sale_service.register_sale_payment(sale.id, received_amount="300,00")
    first, second = sv.sale_service.get_payment_ledger(sale.id).entries
    db_session.get(SalePaymentModel, second.id).device_id = "outra-estacao"
    db_session.commit()
    with _as(UserRole.GESTOR):
        sv.sale_service.confirm_distinct_payments(first.id, second.id, reason="Dois Pix diferentes")
        sv.sale_service.reverse_sale_payment(second.id, reason="Devolvido")

    with pytest.raises(ValidationError, match="venda ou valor diferente"):
        _apply(db_session, "SalePaymentReversal", SalePaymentReversalModel, sale_id=other_sale.id)
    db_session.rollback()
    with pytest.raises(ValidationError, match="venda ou valor diferente"):
        _apply(db_session, "SalePaymentReversal", SalePaymentReversalModel, amount="100.00")
    db_session.rollback()
    with pytest.raises(ValidationError, match="baixa de outra venda"):
        _apply(db_session, "SalePaymentReview", SalePaymentReviewModel, sale_id=other_sale.id)
    db_session.rollback()
    # Estorno que confere com a baixa (mesma venda, valor inteiro) continua aceito.
    _apply(db_session, "SalePaymentReversal", SalePaymentReversalModel)
    db_session.rollback()


@pytest.mark.parametrize(("notes", "ok"), [
    ("Origem: Comprovantes. Motivo: Dois recibos assinados", True),
    ("Origem: Comprovantes. Motivo:  ", False),
    ("Origem: Inventada. Motivo: Qualquer coisa", False),
    ("Recebido em dinheiro", False),
])
def test_remote_attestation_needs_known_origin_and_reason(notes, ok):
    record = {
        "id": str(uuid.uuid4()), "sale_id": str(uuid.uuid4()), "amount": "500.00", "kind": "ATTESTED",
        "payment_method": "OUTRO", "recorded_by": "gestor.sede", "notes": notes, "version": 1,
        "deleted_at": None, "financial_transaction_id": None,
    }
    if ok:
        validate_sale_payment_record(record)
    else:
        with pytest.raises(ValidationError, match="origem conhecida e de um motivo"):
            validate_sale_payment_record(record)


def test_sale_with_unreviewed_possible_duplicate_cannot_be_attested(db_session):
    sv, sale = _legacy_sale(db_session)
    (attested,) = _attest(sv, sale.id, "500").entries
    sv.sale_service.register_sale_payment(sale.id, received_amount="100")
    sv.sale_service.register_sale_payment(sale.id, received_amount="100")
    ledger = _reverse(sv, attested.id)
    dup = next(e for e in ledger.entries if e.kind != "ATTESTED" and e.id != attested.id)
    db_session.get(SalePaymentModel, dup.id).device_id = "outra-estacao"
    db_session.commit()
    with pytest.raises(ValidationError, match="possível baixa em duplicidade"):
        _attest(sv, sale.id, "600")
    with _as(UserRole.GESTOR):
        sv.sale_service.reverse_sale_payment(dup.id, reason="Era o mesmo Pix")
    ledger = _attest(sv, sale.id, "600")
    assert (ledger.received_amount, ledger.review_flags) == (Decimal("600.00"), ())


def test_attestation_evidence_shows_local_time_and_no_suggested_amount(db_session, monkeypatch):
    sv, sale = _legacy_sale(db_session)
    db_session.add(AuditLogModel(
        id=str(uuid.uuid4()), user="caixa", action=AuditAction.UPDATE.value, entity_name="Sale",
        entity_id=sale.id, timestamp=datetime(2026, 12, 5, 1, 0, tzinfo=UTC),  # 22h do dia 4 em Belém
    ))
    db_session.commit()
    monkeypatch.setattr("coopera.utils.formatting.local_timezone", lambda: timezone(timedelta(hours=-3)))
    with _as(UserRole.GESTOR):
        evidence = sv.sale_service.get_legacy_attestation_evidence(sale.id)
    assert any(line.startswith("04/12/2026 22:00") for line in evidence.audit_lines), evidence.audit_lines

    QApplication.instance() or QApplication([])
    dlg = AttestLegacyBalanceDialog(LegacyAttestationEvidenceDTO(
        sale_id=sale.id, buyer_name="Comprador", total_amount=Decimal("1225.00"),
        cash_entries=evidence.cash_entries or [Mock(formatted="01/12 Recebimento R$ 300,00", amount=Decimal(300))],
        audit_lines=[], ledger_paid=Decimal("0.00"),
    ))
    assert dlg.amount_input.text() == ""
    assert "pode incluir baixas já estornadas" in dlg.lbl_cash.text()
    dlg.close()


def _dialog(sv, sale) -> SalePaymentsDialog:
    QApplication.instance() or QApplication([])
    dto = sv.sale_service.get_sale(sale.id)
    assert isinstance(dto, SaleDTO)
    return SalePaymentsDialog(sv.sale_service, dto)


def test_legacy_ledger_shows_balance_to_check_and_attestation_reason(db_session):
    sv, sale = _legacy_sale(db_session)
    ledger = sv.sale_service.get_payment_ledger(sale.id)
    assert ledger.received_unknown is True
    with _as(UserRole.GESTOR):
        dlg = _dialog(sv, sale)
        assert "Recebido: a conferir · Saldo: a conferir" in dlg.lbl_summary.text()
        dlg.close()
    _attest(sv, sale.id, "500", reason="Dois recibos assinados", origin="RECEIPT")
    with _as(UserRole.GESTOR):
        dlg = _dialog(sv, sale)
        assert "R$ 500,00" in dlg.lbl_summary.text() and "a conferir" not in dlg.lbl_summary.text()
        assert dlg.table.item(0, 5).toolTip() == "Origem: Comprovantes. Motivo: Dois recibos assinados"
        dlg.close()


def test_manager_chooses_the_other_payment_among_several_candidates(db_session, monkeypatch):
    sv = build_application_services()
    _, sale = _seed_pending_sale(sv)
    for _ in range(3):
        sv.sale_service.register_sale_payment(sale.id, received_amount="100,00")
    ids = [e.id for e in sv.sale_service.get_payment_ledger(sale.id).entries]
    stations = ("aaaa1111-estacao", "bbbb2222-estacao", "cccc3333-estacao")
    for pid, station in zip(ids, stations, strict=True):
        db_session.get(SalePaymentModel, pid).device_id = station
    db_session.commit()
    with _as(UserRole.GESTOR):
        dlg = _dialog(sv, sale)
        row = next(r for r in range(dlg.table.rowCount()) if dlg.table.item(r, 0).data(Qt.ItemDataRole.UserRole).station == stations[2])
        dlg.table.selectRow(row)
        entry = dlg._selected_entry()
        assert len(entry.duplicate_of) == 2
        asked: list[list[str]] = []

        def pick_b(*args, **kwargs):
            asked.append(args[3])
            return next(t for t in args[3] if "Estação bbbb2222" in t), True

        monkeypatch.setattr(QInputDialog, "getItem", pick_b)
        chosen = dlg._choose_counterpart(entry)
        monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: ("", False))
        assert dlg._choose_counterpart(entry) is None  # cancelar não confere nada
        dlg.close()
    assert len(asked[0]) == 2 and all("Estação" in t for t in asked[0])
    assert db_session.get(SalePaymentModel, chosen).device_id == stations[1]


def test_update_guide_explains_the_inc216_rules():
    """Inc 217: o roteiro de atualização descreve o que mudou para o operador no Inc 216."""
    guide = (Path(__file__).resolve().parents[2] / "docs" / "atualizacao.md").read_text(encoding="utf-8")
    assert "pergunta com qual delas comparar e mostra a estação de cada uma" in guide
    assert "O valor não vem preenchido" in guide
    assert '"Recebido: a conferir · Saldo: a conferir"' in guide
    assert 'venda com "Possível duplicidade" ainda não conferida só pode ser atestada' in guide
