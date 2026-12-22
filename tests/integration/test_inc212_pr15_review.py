# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Inc 212 — correções graves da revisão do PR #15 (saldo atestado).

1. Reatestar depois de estornar um atestado não soma de novo as baixas que ficaram no livro: o
   operador informa o total recebido até hoje (T), o livro já tem B, grava-se só A = T - B.
2. Venda com conflito de sincronização aberto não pode ser atestada (os recebimentos já não podiam).
3. Origem e motivo juntos são validados em 500 caracteres, sem corte silencioso.
"""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import func, select

from coopera.application.code_labels import ATTESTATION_ORIGIN_LABELS
from coopera.application.dtos import LegacyAttestationEvidenceDTO
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import AuditLogModel, SalePaymentModel
from coopera.presentation.dialogs.sale_payments_dialog import AttestLegacyBalanceDialog
from tests.integration.test_inc210_legacy_attestation import _as, _legacy_sale

ROOT = Path(__file__).resolve().parents[2]


def _attest(sv, sale_id, amount, reason="Extrato do banco", origin="CASH"):
    with _as(UserRole.GESTOR):
        return sv.sale_service.attest_legacy_balance(sale_id, amount=amount, origin=origin, reason=reason)


def _reverse(sv, payment_id, reason="Atestado com valor errado"):
    with _as(UserRole.GESTOR):
        return sv.sale_service.reverse_sale_payment(payment_id, reason=reason)


def _attested_then_paid_then_reversed(sv, sale):
    """Atesta R$ 500, recebe R$ 100 e estorna o atestado: sobra no livro só a baixa de R$ 100."""
    (attested,) = _attest(sv, sale.id, "500").entries
    sv.sale_service.register_sale_payment(sale.id, received_amount="100")
    ledger = _reverse(sv, attested.id)
    assert ledger.review_flags == ("LEGACY_UNVERIFIED",)
    (payment,) = [e for e in ledger.entries if e.kind != "ATTESTED"]
    return payment


def test_reattesting_after_reversal_does_not_count_later_payments_twice(db_session):
    sv, sale = _legacy_sale(db_session)
    payment = _attested_then_paid_then_reversed(sv, sale)
    with _as(UserRole.GESTOR):
        evidence = sv.sale_service.get_legacy_attestation_evidence(sale.id)
    assert evidence.ledger_paid == Decimal("100.00")

    ledger = _attest(sv, sale.id, "600,00")
    assert (ledger.received_amount, ledger.remaining_amount, ledger.review_flags) == (
        Decimal("600.00"), Decimal("625.00"), ()
    )
    new = next(e for e in ledger.entries if e.kind == "ATTESTED" and not e.reversed)
    assert new.amount == Decimal("500.00")  # A = T - B = 600 - 100
    assert sv.sale_service.get_sale_payment_progress(sale.id)[:2] == (Decimal("600.00"), Decimal("625.00"))
    log = db_session.scalars(select(AuditLogModel).where(AuditLogModel.entity_id == new.id)).one()
    details = json.loads(log.details_json)
    assert (details["attested_amount"], details["informed_total"], details["ledger_already"]) == (
        "500.00", "600.00", "100.00"
    )

    # A baixa de R$ 100 fazia parte do total informado: estorná-la tira os R$ 100 do recebido.
    assert _reverse(sv, payment.id, "Pagamento lançado na venda errada").received_amount == Decimal("500.00")


def test_reattesting_rejects_total_not_above_ledger(db_session):
    sv, sale = _legacy_sale(db_session)
    _attested_then_paid_then_reversed(sv, sale)
    before = db_session.scalar(select(func.count()).select_from(SalePaymentModel))
    for amount in ("100", "99,99"):
        with pytest.raises(ValidationError, match=r"maior que as baixas já registradas no livro \(R\$ 100,00\)"):
            _attest(sv, sale.id, amount)
    with pytest.raises(ValidationError, match="passar do total"):
        _attest(sv, sale.id, "1.225,01")
    assert db_session.scalar(select(func.count()).select_from(SalePaymentModel)) == before
    ledger = _attest(sv, sale.id, "100,01")
    assert ledger.received_amount == Decimal("100.01")


def test_attestation_is_blocked_while_the_sale_has_an_open_conflict(db_session, monkeypatch):
    sv, sale = _legacy_sale(db_session)
    repo = sv.sale_service.sale_repo
    monkeypatch.setattr(repo, "conflicting_sale_ids", lambda session=None: {sale.id})
    with pytest.raises(ValidationError, match=r"conflito nesta venda.*antes de atestar"):
        _attest(sv, sale.id, "500")
    assert db_session.scalar(select(func.count()).select_from(SalePaymentModel)) == 0
    monkeypatch.setattr(repo, "conflicting_sale_ids", lambda session=None: {"outra-venda"})
    assert _attest(sv, sale.id, "500").received_amount == Decimal("500.00")


def test_origin_and_reason_are_validated_together_not_truncated(db_session):
    sv, sale = _legacy_sale(db_session)
    prefix = f"Origem: {ATTESTATION_ORIGIN_LABELS['CASH']}. Motivo: "
    room = 500 - len(prefix)
    with pytest.raises(ValidationError, match=f"no máximo {room} caracteres"):
        _attest(sv, sale.id, "500", reason="x" * (room + 1))
    assert db_session.scalar(select(func.count()).select_from(SalePaymentModel)) == 0
    (entry,) = _attest(sv, sale.id, "500", reason="y" * room).entries
    assert entry.notes == prefix + "y" * room and len(entry.notes) == 500


def test_attestation_dialog_shows_ledger_payments_already_included():
    QApplication.instance() or QApplication([])

    def evidence(ledger_paid):
        return LegacyAttestationEvidenceDTO(
            sale_id="v1", buyer_name="Prefeitura", total_amount=Decimal("1225.00"),
            cash_entries=[], audit_lines=[], ledger_paid=Decimal(ledger_paid),
        )

    dlg = AttestLegacyBalanceDialog(evidence("100.00"))
    assert not dlg.lbl_ledger.isHidden()
    assert "R$ 100,00" in dlg.lbl_ledger.text() and "não serão somadas de novo" in dlg.lbl_ledger.text()
    dlg.close()
    dlg = AttestLegacyBalanceDialog(evidence("0.00"))
    assert dlg.lbl_ledger.isHidden()
    dlg.close()


def test_update_guide_explains_reattestation_and_conflict():
    text = (ROOT / "docs" / "atualizacao.md").read_text(encoding="utf-8")
    assert "com essas baixas incluídas: o sistema não as soma de novo" in text
    assert "conflito de sincronização aberto só pode ser atestada depois de resolvido" in text
