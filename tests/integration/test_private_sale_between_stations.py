# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Venda particular do cooperado em mais de uma estação (X-05 da auditoria independente de 27/12/2026).

O lançamento de caixa da baixa viaja, e o título não. O detalhe particular era gravado no caixa e escondido só na
tela, com a ajuda do título: no outro computador, sem o título, aparecia inteiro para qualquer perfil e até no
extrato em PDF que promete escondê-lo.

Regra: nenhum dado do título particular (política, taxa, cooperado, motivo) entra no lançamento de caixa. Quem pode
ver continua vendo na estação que fez a baixa. Valor, data, tipo e categoria não mudam em lugar nenhum.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from coopera.application import private_cash
from coopera.application.books_check_service import BooksCheckService
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    AuditLogFilterDTO,
    FinancialTitleSettlementCreateDTO,
    TransactionCreateDTO,
)
from coopera.application.report_service import ReportService
from coopera.application.sync import management_service as management
from coopera.domain.exceptions import ValidationError
from coopera.domain.value_objects import AuditAction, TransactionType, UserRole
from coopera.infrastructure.database.connection import DatabaseManager
from coopera.infrastructure.database.models import (
    FinancialTransactionModel,
    SyncEventModel,
    SyncInboxEventModel,
)
from coopera.infrastructure.repositories.audit_repo import AuditRepository
from coopera.infrastructure.repositories.finance_repo import FinanceRepository
from tests.integration.test_private_titles_and_documents_inc167 import WITH, WITHOUT, _as, _seed
from tests.integration.test_stage4_sync_r7 import Station, _screen, net  # noqa: F401 (fixture)

SETTLED, REVERSED = "Baixa de título (detalhe reservado)", "Estorno de baixa (detalhe reservado)"
PRIVATE, MEDIATED = Decimal("2.00"), Decimal("3.00")
REASON, UNDO = "Recebido em mãos na feira", "Pix devolvido ao comprador"
POLICY = "Taxa I167"
OPEN_SALE = "Contribuição operacional sobre venda mediada ("


class _Html:
    html = ""

    def render_html_to_pdf(self, html_content, output_path):
        self.html = html_content
        output_path.write_bytes(b"%PDF-1.4\n%fake\n")
        return output_path


@contextmanager
def _at(station: Station, role: UserRole = UserRole.ADMINISTRADOR):
    """Todos os serviços do programa, gravando na base desta estação, com este perfil."""
    factory = sessionmaker(bind=station.session.get_bind(), autoflush=False, autocommit=False, expire_on_commit=False)
    station.session.rollback()
    with station.here(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(DatabaseManager, "_session_factory", factory)
        _as(role)
        yield build_application_services()
    _as(UserRole.ADMINISTRADOR)
    station.session.expire_all()


def _sell(station: Station, *, reverse: bool = True) -> dict:
    """Baixa um título particular e um mediado do mesmo cooperado, e estorna o particular."""
    with _at(station):
        seed = _seed()
        titles = seed["svcs"].title_service

        def settle(title: str, amount: Decimal):
            return titles.settle_title(FinancialTitleSettlementCreateDTO(
                title_id=title, command_id=str(uuid4()), settlement_date=date(2026, 12, 10), amount=amount, reason=REASON,
            ))

        seed["settlement"] = settle(seed["private_title"], PRIVATE)
        settle(seed["mediated_title"], MEDIATED)
        if reverse:
            titles.reverse_settlement(
                seed["settlement"].id, command_id=str(uuid4()), reason=UNDO, reversal_date=date(2026, 12, 11))
        seed["description"] = titles.get_title(seed["private_title"]).description
        assert POLICY in seed["description"]
    return seed


def _rows(station: Station, amount: Decimal = PRIVATE) -> list[tuple]:
    station.session.expire_all()
    return sorted(
        (row.description, row.member_id, row.notes, row.transaction_type)
        for row in station.session.scalars(select(FinancialTransactionModel)) if row.amount == amount
    )


CLEAN = [(SETTLED, None, None, "ENTRADA"), (REVERSED, None, None, "SAIDA")]


def _payloads(station: Station) -> list[str]:
    """Tudo o que esta estação guarda do que enviou e recebeu sobre o caixa."""
    station.session.expire_all()
    return [
        str(row.payload_json) for model in (SyncEventModel, SyncInboxEventModel)
        for row in station.session.scalars(select(model)) if row.entity_type == "FinancialTransaction"
    ]


def _write_like_before(station: Station, seed: dict) -> None:
    """Devolve ao caixa o detalhe, como o programa gravava até 27/12/2026."""
    with _at(station) as svcs:
        repo = FinanceRepository()
        for shown in svcs.finance_service.list_transactions():
            row = repo.get_transaction_by_id(shown.id)
            row.description, row.member_id, row.notes = shown.description, shown.member_id, shown.notes
            row.description = row.description.replace(OPEN_SALE, "Contribuição operacional (")
            row.updated_at = datetime.now(UTC)
            repo.update_transaction(row)
    assert {row[1] for row in _rows(station)} == {seed["member"].id}
    assert all(seed["description"] in row[0] for row in _rows(station))


def _send_like_before(monkeypatch, sender: Station, receiver: Station) -> None:
    with monkeypatch.context() as old:
        old.setattr(management, "correct_contribution_cash", lambda _session: 0)
        sender.send(receiver)


def _cash(station: Station, role: UserRole, amount: Decimal = PRIVATE) -> list:
    with _at(station, role) as svcs:
        return sorted(
            (t for t in svcs.finance_service.list_transactions() if t.amount == amount), key=lambda t: t.description)


# ------------------------------------------------------------------ o que sai do computador
@pytest.mark.parametrize("origin", ["hub", "post"])
def test_nothing_of_the_private_sale_leaves_the_station(net, origin):  # noqa: F811
    hub, a, b = net
    source = hub if origin == "hub" else a
    seed = _sell(source)
    assert _rows(source) == CLEAN, "já é gravado assim, sem esperar a exportação"
    if source is a:
        a.send(hub)
    else:
        hub.send(a)
    hub.send(b)
    for station in (hub, a, b):
        assert _rows(station) == CLEAN
        sent = [text for text in _payloads(station) if SETTLED in text or REVERSED in text]
        assert sent, "o lançamento precisa ter viajado"
        for text in sent:
            for secret in (POLICY, "5,00%", REASON, UNDO, seed["member"].id, seed["private_title"][:8]):
                assert secret not in text


@pytest.mark.parametrize("role", [*WITH, *WITHOUT])  # o Técnico não abre o caixa
def test_the_other_station_shows_no_detail_to_any_profile(net, role, tmp_path):  # noqa: F811
    hub, a, _b = net
    seed = _sell(hub)
    hub.send(a)
    for entry in _cash(a, role):
        assert entry.description in (SETTLED, REVERSED)
        assert (entry.member_id, entry.member_name, entry.notes) == (None, None, None)
    with _at(a, role) as svcs:
        page = _Html()
        ReportService(pdf_renderer=page).generate_financial_statement_pdf(None, None, tmp_path / "caixa.pdf")
        assert SETTLED in page.html and REVERSED in page.html
        assert page.html.count(POLICY) == page.html.count(OPEN_SALE) == 1, "só a mediada"
        report = svcs.management_service.analyze(date(2026, 12, 1), date(2026, 12, 31))
        assert sorted(row.description for row in report.entries) == [
            SETTLED, f"Baixa de título: {OPEN_SALE}5,00%) — {POLICY}", REVERSED]
        if role is not UserRole.CONSULTA:
            ReportService(pdf_renderer=page).generate_member_statement_pdf(
                seed["member"].id, None, None, tmp_path / "extrato.pdf")
            assert "R$ 2,00" not in page.html


def test_the_totals_are_the_same_everywhere(net):  # noqa: F811
    hub, a, b = net
    _sell(hub)
    hub.send(a)
    hub.send(b)
    totals = set()
    for station in (hub, a, b):
        for role in (UserRole.ADMINISTRADOR, UserRole.FINANCEIRO):
            with _at(station, role) as svcs:
                summary = svcs.finance_service.get_period_summary(date(2026, 12, 1), date(2026, 12, 31))
                totals.add((summary.total_income, summary.total_expenses, summary.net_balance))
    assert len(totals) == 1
    ((income, _expense, balance),) = totals
    assert balance == MEDIATED and income >= MEDIATED


# ------------------------------------------------------------------ a estação que fez a baixa
@pytest.mark.parametrize("role", WITH)
def test_who_may_see_it_still_sees_it_where_it_was_settled(net, role):  # noqa: F811
    hub, _a, _b = net
    seed = _sell(hub)
    settled, undone = _cash(hub, role)
    assert (settled.description, undone.description) == (
        f"Baixa de título: {seed['description']}", f"Estorno de baixa: {seed['description']}")
    assert settled.member_name == undone.member_name == seed["member"].name
    assert settled.notes == REASON and UNDO in undone.notes and seed["settlement"].id[:8] in undone.notes


def test_the_books_check_accepts_the_entry_without_the_member(net):  # noqa: F811
    hub, _a, _b = net
    _sell(hub)
    with _at(hub):
        assert [line for item in BooksCheckService().run().items for line in item.problems] == []


def test_nobody_writes_the_member_back(net):  # noqa: F811
    hub, a, _b = net
    seed = _sell(hub, reverse=False)
    hub.send(a)
    entry = _cash(hub, UserRole.ADMINISTRADOR)[0]
    with _at(hub) as svcs, pytest.raises(ValidationError, match="venda particular"):
        svcs.finance_service.update_transaction_member(entry.id, seed["member"].id)
    with _at(a) as svcs:
        finance = svcs.finance_service
        with pytest.raises(ValidationError, match="não está nesta estação"):
            finance.update_transaction_member(entry.id, seed["member"].id)
        with pytest.raises(ValidationError):
            finance.annul_transaction(entry.id, reason="engano de lançamento")
        with pytest.raises(ValidationError):
            finance.correct_transaction(
                entry.id, TransactionCreateDTO(
                    transaction_date=date(2026, 12, 10), description="Outra", amount=PRIVATE,
                    transaction_type=TransactionType.ENTRADA, category_id=entry.category_id,
                ), reason="engano de lançamento")
    assert _rows(hub) == _rows(a) == CLEAN[:1]


# ------------------------------------------------------------------ o que as versões antigas já gravaram
@pytest.mark.parametrize("role", WITHOUT)
def test_detail_already_received_is_hidden_at_once(net, role, monkeypatch, tmp_path):  # noqa: F811
    hub, a, _b = net
    seed = _sell(hub)
    _write_like_before(hub, seed)
    _send_like_before(monkeypatch, hub, a)
    assert all(seed["description"] in row[0] for row in _rows(a)), "o posto recebeu o detalhe, como acontecia antes"
    for entry in _cash(a, role):
        assert entry.description in (SETTLED, REVERSED) and entry.member_id is None and entry.notes is None
    with _at(a, UserRole.ADMINISTRADOR):
        page = _Html()
        ReportService(pdf_renderer=page).generate_member_statement_pdf(
            seed["member"].id, None, None, tmp_path / "extrato.pdf")
        assert POLICY not in page.html, "o extrato sem particulares não mostra o que não dá para conferir daqui"


def test_the_next_package_cleans_every_station(net, monkeypatch):  # noqa: F811
    hub, a, b = net
    seed = _sell(hub)
    _write_like_before(hub, seed)
    _send_like_before(monkeypatch, hub, a)
    before = {row.id: (row.amount, row.transaction_date, row.transaction_type, row.category_id)
              for row in hub.session.scalars(select(FinancialTransactionModel))}
    hub.send(a)
    hub.send(b)
    for station in (hub, a, b):
        assert _rows(station) == CLEAN
        assert (station.conflicts(), station.waiting()) == (0, 0)
        after = {row.id: (row.amount, row.transaction_date, row.transaction_type, row.category_id)
                 for row in station.session.scalars(select(FinancialTransactionModel))}
        assert after == before, "valor, data, tipo e categoria não mudam"
    assert [hub.export(a)[1].events_count, hub.export(b)[1].events_count] == [0, 0], "corrige uma vez só"
    assert [t.member_name for t in _cash(hub, UserRole.GESTOR)] == [seed["member"].name] * 2


def test_a_new_station_starts_clean(net, tmp_path):  # noqa: F811
    hub, _a, _b = net
    seed = _sell(hub)
    _write_like_before(hub, seed)
    with hub.here():
        hub.sync.export_join_package(
            spoke_device_id="estacao-posto-c-0001", spoke_device_name="Posto C", hub_device_name="Sede",
            output_path=tmp_path / "c.coopera-join")
    assert _rows(hub) == CLEAN


def test_a_failed_package_changes_nothing(net, monkeypatch, tmp_path):  # noqa: F811
    """A limpeza e o pacote valem juntos: sem o arquivo, a base fica como estava."""
    hub, a, _b = net
    seed = _sell(hub)
    _write_like_before(hub, seed)
    before = _rows(hub)
    with hub.here(), pytest.raises(Exception):  # noqa: B017, PT011 (a causa depende do Windows)
        hub.sync.export_peer_package(peer_id=a.id, output_path=tmp_path)  # uma pasta no lugar do arquivo
    assert _rows(hub) == before


def test_an_old_wrong_member_can_be_removed(net):  # noqa: F811
    """Antes, um lançamento podia ficar em nome de outra pessoa. A conferência avisa e o vínculo sai."""
    hub, _a, _b = net
    seed = _sell(hub, reverse=False)
    _write_like_before(hub, seed)
    with _at(hub) as svcs:
        other = hub.shared
        row = FinanceRepository().session.scalars(
            select(FinancialTransactionModel).where(FinancialTransactionModel.amount == PRIVATE)).one()
        tx_id = row.id
        hub.session.rollback()
        repo = FinanceRepository()
        entry = repo.get_transaction_by_id(tx_id)
        entry.member_id = other
        repo.update_transaction(entry)
        found = [line for item in BooksCheckService().run().items for line in item.problems]
        assert len(found) == 1 and "venda particular" in found[0] and "Vincular Cooperado" in found[0]
        svcs.finance_service.update_transaction_member(tx_id, None)
        assert [line for item in BooksCheckService().run().items for line in item.problems] == []
    with _at(hub, UserRole.CONSULTA) as svcs:
        logs = [log for log in svcs.audit_service.query_logs(AuditLogFilterDTO(limit=500))
                if log.entity_name == "FinancialTransaction" and log.entity_id == tx_id]
        assert logs and all(other not in (log.details_json or "") for log in logs)
        assert all(POLICY not in (log.details_json or "") for log in logs)


# ------------------------------------------------------------------ a contribuição da venda mediada não é segredo
@pytest.mark.parametrize("role", [*WITH, *WITHOUT])
def test_the_mediated_contribution_is_seen_everywhere(net, role, tmp_path):  # noqa: F811
    hub, a, _b = net
    seed = _sell(a)
    a.send(hub)
    for station in (hub, a):
        (entry,) = _cash(station, role, MEDIATED)
        assert (entry.member_name, entry.notes) == (seed["member"].name, REASON)
        assert entry.description == f"Baixa de título: {OPEN_SALE}5,00%) — {POLICY}"
        if role is not UserRole.CONSULTA:
            page = _statement(station, role, seed, tmp_path)
            assert "R$ 3,00" in page and "fora deste extrato" not in page


def _statement(station: Station, role: UserRole, seed: dict, folder) -> str:
    page = _Html()
    with _at(station, role):
        ReportService(pdf_renderer=page).generate_member_statement_pdf(
            seed["member"].id, None, None, folder / f"{uuid4()}.pdf")
    return page.html


@pytest.mark.parametrize("role", [UserRole.ADMINISTRADOR, UserRole.FINANCEIRO])
def test_the_statement_says_what_it_leaves_out_until_the_other_station_updates(net, role, monkeypatch, tmp_path):  # noqa: F811
    """A mediada com o texto antigo não se distingue da particular: fica fora do total, e o extrato avisa."""
    hub, a, _b = net
    seed = _sell(a)
    _write_like_before(a, seed)
    _send_like_before(monkeypatch, a, hub)
    before = _statement(hub, role, seed, tmp_path)
    assert "no período, 3 lançamentos, somando todos os cooperados" in before
    assert "R$ 3,00" not in before and POLICY not in before
    assert "sem cooperado vinculado" not in before, "não manda vincular o que o programa recusa vincular"
    a.send(hub)
    after = _statement(hub, role, seed, tmp_path)
    assert "R$ 3,00" in after and "fora deste extrato" not in after and "R$ 2,00" not in after


@pytest.mark.parametrize("role", WITHOUT)
def test_each_old_entry_keeps_its_own_kind(net, role, monkeypatch):  # noqa: F811
    """A baixa e o estorno recebidos com o texto antigo não trocam de rótulo."""
    hub, a, _b = net
    seed = _sell(hub)
    _write_like_before(hub, seed)
    _send_like_before(monkeypatch, hub, a)
    assert [(t.description, t.transaction_type) for t in _cash(a, role)] == [
        (SETTLED, TransactionType.ENTRADA), (REVERSED, TransactionType.SAIDA)]


@pytest.mark.parametrize("role", WITHOUT)
def test_the_old_text_does_not_hide_what_this_station_can_prove(net, role):  # noqa: F811
    """Na estação que fez a baixa, a mediada com o texto antigo aparece inteira; a particular, com qualquer texto, não."""
    hub, _a, _b = net
    seed = _sell(hub, reverse=False)
    _write_like_before(hub, seed)
    with _at(hub):
        repo = FinanceRepository()
        row = next(t for t in repo.list_transactions() if t.amount == PRIVATE)
        row.description = f"{POLICY} de {seed['member'].name}"
        repo.update_transaction(row)
    (mediated,) = _cash(hub, role, MEDIATED)
    assert (mediated.description, mediated.member_name) == (f"Baixa de título: {seed['description']}", seed["member"].name)
    (private,) = _cash(hub, role)
    assert (private.description, private.member_id, private.notes) == (SETTLED, None, None)
    with _at(hub, role) as svcs:
        report = svcs.management_service.analyze(date(2026, 12, 1), date(2026, 12, 31))
        assert all(seed["member"].name not in entry.description for entry in report.entries)


def test_an_unusual_text_alone_is_also_hidden(net):  # noqa: F811
    """Sem nenhuma outra baixa na lista: a proteção não depende do começo da descrição."""
    hub, _a, _b = net
    seed = _sell(hub, reverse=False)
    with _at(hub):
        repo = FinanceRepository()
        for row in repo.list_transactions():
            row.description = f"{POLICY} de {seed['member'].name}" if row.amount == PRIVATE else "Contribuição"
            repo.update_transaction(row)
    assert [t.description for t in _cash(hub, UserRole.FINANCEIRO)] == [SETTLED]


# ------------------------------------------------------------------ pela tela de Sincronização
def test_the_screen_sends_the_correction_even_without_new_entries(net, monkeypatch):  # noqa: F811
    """O juiz da correção (27/12/2026): a tela contava zero pendentes e saía antes de corrigir."""
    hub, a, _b = net
    seed = _sell(hub)
    _write_like_before(hub, seed)
    _send_like_before(monkeypatch, hub, a)
    assert hub.pending(a) == 3, "a baixa e o estorno particulares e a mediada sem o tipo da venda"
    with hub.here():
        view, said = _screen(hub, a, monkeypatch)
        view._on_export_package()
        view.close()
    assert not any("Não há lançamentos novos" in text for text in said)
    assert _rows(hub) == CLEAN
    (package,) = [p for p in hub.folder.glob("*.coopera-data") if p.stat().st_mtime_ns == max(
        q.stat().st_mtime_ns for q in hub.folder.glob("*.coopera-data"))]
    assert a.load(hub, package).conflict_count == 0
    assert _rows(a) == CLEAN and hub.pending(a) == 3, "falta só o comprovante"


@pytest.mark.parametrize("field", ["member_id", "notes"])
def test_a_leftover_in_one_field_is_enough_to_correct(net, field):  # noqa: F811
    hub, a, _b = net
    seed = _sell(hub, reverse=False)
    hub.send(a)
    with _at(hub):
        repo = FinanceRepository()
        row = repo.get_transaction_by_id(_cash(hub, UserRole.ADMINISTRADOR)[0].id)
        setattr(row, field, seed["member"].id if field == "member_id" else REASON)
        repo.update_transaction(row)
    assert _rows(hub) != CLEAN[:1]
    hub.send(a)
    assert _rows(hub) == _rows(a) == CLEAN[:1]


def test_the_old_audit_record_is_masked(net):  # noqa: F811
    """Um registro de versão antiga não leva a modalidade: vale o começo da descrição."""
    hub, _a, _b = net
    seed = _sell(hub, reverse=False)
    with _at(hub) as svcs:
        AuditRepository().log(
            action=AuditAction.UPDATE, entity_name="FinancialTransaction", entity_id="antigo", user="alguém",
            details={"description": f"Baixa de título: {seed['description']}", "new_member_id": seed["member"].id})
    for role, hidden in ((UserRole.CONSULTA, True), (UserRole.ADMINISTRADOR, False)):
        with _at(hub, role) as svcs:
            (log,) = [x for x in svcs.audit_service.query_logs(AuditLogFilterDTO(limit=500)) if x.entity_id == "antigo"]
        assert (POLICY not in (log.details_json or "")) is hidden


def test_the_audit_of_the_correction_has_no_detail(net):  # noqa: F811
    hub, a, _b = net
    seed = _sell(hub)
    _write_like_before(hub, seed)
    hub.send(a)
    with _at(hub) as svcs:
        logs = [log for log in svcs.audit_service.query_logs(AuditLogFilterDTO(limit=500))
                if "venda particular retirado" in (log.details_json or "")]
    assert len(logs) == 2
    assert all(json.loads(log.details_json)["description"] in (SETTLED, REVERSED) for log in logs)
    assert all(seed["member"].id not in log.details_json for log in logs)


def test_the_text_that_marks_a_contribution_is_the_one_in_use(net):  # noqa: F811
    """A regra da outra estação lê o começo da descrição: se o texto mudar num lugar só, este teste avisa."""
    hub, _a, _b = net
    seed = _sell(hub)
    assert seed["description"].startswith(private_cash.CONTRIBUTION_TITLE_PREFIX)
