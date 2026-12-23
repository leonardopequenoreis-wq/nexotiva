# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Contribuição, título e retenção ligados pelo registro certo (D05, D09 e D13, 22/12/2026)."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from coopera.application.dtos import ContributionPolicyCreateDTO, FinancialTitleCreateDTO
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import CommercialModality, TitleOriginType, TitleStatus, TitleType
from tests.integration.test_numbers_on_paper_r6 import _Coop

D = Decimal
TODAY = date.today()


class _Contributions(_Coop):
    def __init__(self):
        super().__init__()
        self.service = self.svcs.contribution_service
        self.titles = self.svcs.title_service
        self.service.create_policy(
            ContributionPolicyCreateDTO(
                name="Taxa", applicable_modality="ALL", rate_percent=D("5"), effective_from=TODAY - timedelta(days=9)
            )
        )

    def assess(self, base="1000"):
        return self.service.assess_contribution(
            command_id=str(uuid4()), modality=CommercialModality.COOP_LED, operation_type="MANUAL",
            operation_id=str(uuid4()), member_id=self.member, operation_date=TODAY, base_amount=D(base),
        ).id

    def payout(self, amount="500"):
        return self.titles.create_title(
            FinancialTitleCreateDTO(
                title_type=TitleType.PAYABLE, issue_date=TODAY, first_due_date=TODAY, total_amount=D(amount),
                origin_type=TitleOriginType.MEMBER_SETTLEMENT, member_id=self.member, description="Acerto",
            )
        )[0].id

    def retain(self, assessment, title):
        return self.service.retain_in_settlement(
            command_id=str(uuid4()), assessment_id=assessment, payable_title_id=title, retention_date=TODAY
        )

    def undo(self, assessment):
        return self.service.reverse_retention(
            command_id=str(uuid4()), assessment_id=assessment, reason="Acerto errado", reversal_date=TODAY
        )

    def charge(self, assessment):
        return self.service.recognize_assessment(assessment, create_receivable_title=True)

    def settled(self, *titles):
        return [self.titles.get_title(t).settled_amount for t in titles]

    def retained_on(self, title):
        return [a.id for a in self.service.list_retentions_on_title(title)]

    def pending(self):
        report = self.service.build_accountability_report(TODAY, TODAY)
        return report.total_collected, report.total_pending


@pytest.fixture
def coop(db_session):
    app = QApplication.instance() or QApplication([])
    yield _Contributions()
    app.processEvents()


def _forget_settlement_ids(coop, monkeypatch):
    """Grava a auditoria como as versões anteriores, que não guardavam a baixa da retenção."""
    log = coop.service.audit_repo.log

    def old_log(*args, details=None, **kwargs):
        if isinstance(details, dict):
            details = {k: v for k, v in details.items() if k not in ("payable_settlement_id", "previous_status")}
        return log(*args, details=details, **kwargs)

    monkeypatch.setattr(coop.service.audit_repo, "log", old_log)


# --- D05 ---
@pytest.mark.parametrize("old_data", [False, True])
def test_undoing_a_retention_never_touches_another_of_the_same_amount(coop, monkeypatch, old_data):
    if old_data:
        _forget_settlement_ids(coop, monkeypatch)
    first, second, a, b = coop.assess(), coop.assess(), coop.payout(), coop.payout()
    coop.retain(first, a)
    coop.undo(first)
    coop.retain(first, b)
    coop.retain(second, a)
    monkeypatch.undo()
    assert (coop.retained_on(a), coop.retained_on(b)) == ([second], [first])

    coop.undo(first)
    assert coop.settled(a, b) == [D(50), D(0)]
    coop.undo(second)
    assert coop.settled(a, b) == [D(0), D(0)]


def test_two_old_retentions_on_the_same_payout_are_each_found(coop, monkeypatch):
    _forget_settlement_ids(coop, monkeypatch)
    first, second, title = coop.assess(), coop.assess(), coop.payout()
    coop.retain(first, title)
    coop.retain(second, title)
    monkeypatch.undo()
    original = [s.id for s in coop.titles.list_settlements(title)]
    coop.undo(second)
    undone = [s.reversed_settlement_id for s in coop.titles.list_settlements(title) if s.is_reversal]
    assert undone == [original[1]]
    coop.undo(first)
    assert coop.settled(title) == [D(0)]


def test_old_retention_that_cannot_be_told_apart_is_refused_with_an_explanation(coop, monkeypatch):
    from datetime import UTC, datetime

    from coopera.application import title_service

    _forget_settlement_ids(coop, monkeypatch)
    first, second, title = coop.assess(), coop.assess(), coop.payout()
    same_moment = datetime.now(UTC)
    monkeypatch.setattr(title_service, "utc_now", lambda: same_moment)
    coop.retain(first, title)
    coop.retain(second, title)
    monkeypatch.undo()
    with pytest.raises(ValidationError, match="mais de uma retenção de mesmo valor"):
        coop.undo(first)
    assert coop.settled(title) == [D(100)]
    assert coop.retained_on(title) == [first, second]


# --- D13 ---
def test_contribution_can_be_charged_or_retained_after_its_title_is_cancelled(coop):
    charged, kept, payout = coop.assess(), coop.assess("2000"), coop.payout()
    for assessment in (charged, kept):
        title = coop.charge(assessment).title_id
        coop.titles.cancel_title(title, reason="Emitido por engano")
        again = coop.service.get_assessment(assessment)
        assert (again.status.value, again.title_id) == ("CALCULATED", None)
    assert coop.pending() == (D(0), D(150))

    new_title = coop.titles.get_title(coop.charge(charged).title_id)
    assert (new_title.status, new_title.original_amount) == (TitleStatus.OPEN, D(50))
    coop.retain(kept, payout)
    assert coop.settled(payout) == [D(100)]
    assert coop.undo(kept).status.value == "CALCULATED"  # não volta a "Reconhecida" sem título
    assert coop.pending() == (D(0), D(150))


def test_contribution_already_stuck_by_an_old_cancellation_is_freed(coop, db_session):
    from coopera.infrastructure.database.models import FinancialTitleModel

    charged, kept, payout = coop.assess(), coop.assess(), coop.payout()
    for assessment in (charged, kept):  # o cancelamento antigo só mudava o título
        db_session.get(FinancialTitleModel, coop.charge(assessment).title_id).status = TitleStatus.CANCELLED.value
        db_session.commit()
    assert {a.status.value for a in coop.service.list_assessments()} == {"CALCULATED"}  # a tela libera o botão
    assert coop.titles.get_title(coop.charge(charged).title_id).status == TitleStatus.OPEN
    coop.retain(kept, payout)
    assert coop.settled(payout) == [D(50)]
    assert coop.undo(kept).status.value == "CALCULATED"


def test_screen_charges_again_after_the_title_is_cancelled(coop, monkeypatch):
    from coopera.presentation.views.contribution_panel import ContributionPolicyPanel

    assessment = coop.assess()
    coop.titles.cancel_title(coop.charge(assessment).title_id, reason="Emitido por engano")
    panel = ContributionPolicyPanel(coop.service, coop.svcs.member_service)
    panel.refresh()
    panel.assessments_table.selectRow(0)
    assert panel.btn_recognize.isEnabled()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    panel.btn_recognize.click()
    assert coop.service.get_assessment(assessment).status.value == "RECOGNIZED"


# --- D09 ---
def test_retained_or_already_charged_contribution_is_not_charged_again(coop):
    retained, charged, payout = coop.assess(), coop.assess(), coop.payout()
    coop.retain(retained, payout)
    coop.charge(charged)
    count = len(coop.titles.list_titles())
    with pytest.raises(ValidationError, match="já foi retida"):
        coop.charge(retained)
    with pytest.raises(ValidationError, match="já foi reconhecida"):
        coop.charge(charged)
    assert len(coop.titles.list_titles()) == count
    assert coop.settled(payout) == [D(50)]
