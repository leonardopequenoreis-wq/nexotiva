# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Etapa 4 do exame duplo-cego (24/12/2026): S-08, S-10, S-12 e S-19.

O documento segue a permissão do registro a que pertence, a decisão de conflito diz quem a tomou, a instalação
alternativa traz todas as bibliotecas e o log técnico não deixa passar senha nem frase-senha.
"""

from __future__ import annotations

import ast
import logging
import re
import tomllib
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QComboBox, QDialog, QLabel
from sqlalchemy import select, update

from coopera.application.dtos import OperationalDocumentCreateDTO, UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import EntityNotFoundError, PermissionDeniedError
from coopera.domain.value_objects import DocumentEntityType, DocumentStatus, UserRole
from coopera.infrastructure.database.connection import get_session_factory
from coopera.infrastructure.database.models import AuditLogModel, OperationalDocumentModel
from coopera.presentation.views.documents_panel import DocumentsPanel
from coopera.utils.logging import SanitizingFormatter, SensitiveDataFilter
from tests.integration.test_bank_matching_r6 import _Bank

ROOT = Path(__file__).parents[2]
MEMBER, SALE, OPERATION, COOPERATIVE = (
    DocumentEntityType.MEMBER, DocumentEntityType.SALE, DocumentEntityType.COMMERCIAL_OPERATION,
    DocumentEntityType.COOPERATIVE,
)
WRITES = {
    UserRole.ADMINISTRADOR: {MEMBER, SALE, OPERATION, COOPERATIVE},
    UserRole.GESTOR: {MEMBER, SALE, OPERATION, COOPERATIVE},
    UserRole.FINANCEIRO: {SALE, OPERATION, COOPERATIVE},
    UserRole.TECNICO: {MEMBER},
    UserRole.CONSULTA: set(),
}
READS = {role: set(DocumentEntityType) for role in WRITES} | {UserRole.TECNICO: {MEMBER, COOPERATIVE}}


def login(role: UserRole) -> UserDTO:
    user = UserDTO(id=str(uuid4()), username=f"u.{role.value.lower()}", full_name="Operador", role=role)
    SessionContext.set_current_user(user)
    return user


# --- S-08: a permissão segue o vínculo do documento -----------------------------------------------------------
class _Papers(_Bank):
    def __init__(self):
        super().__init__()
        self.service = self.svcs.document_service
        self.ids = {kind: self._paper(kind) for kind in DocumentEntityType}

    def _paper(self, kind: DocumentEntityType) -> str:
        """Todos nascem no cooperado, e o vínculo é trocado no banco: aqui só interessa a permissão."""
        paper = self.service.create_document(self.dto(MEMBER, title=kind.value))
        with get_session_factory()() as session:
            session.execute(update(OperationalDocumentModel).where(OperationalDocumentModel.id == paper.id).values(
                entity_type=kind.value
            ))
            session.commit()
        return paper.id

    def dto(self, kind, title="Novo"):
        return OperationalDocumentCreateDTO(
            entity_type=kind.value, entity_id=None if kind is COOPERATIVE else self.member, doc_type="Outro", title=title
        )

    def titles(self):
        return {paper.title for paper in self.service.list_documents()}


@pytest.fixture
def papers(db_session):
    return _Papers()


@pytest.mark.parametrize("role", list(WRITES), ids=lambda role: role.value)
def test_each_role_reaches_only_the_papers_of_records_it_works_with(papers, role):
    login(role)
    assert papers.titles() == {kind.value for kind in READS[role]}
    for kind, paper in papers.ids.items():
        assert papers.service.can_write(kind) == (kind in WRITES[role])
        if kind in WRITES[role]:
            assert papers.service.update_status(paper, DocumentStatus.VALIDATED).status == DocumentStatus.VALIDATED.value
            papers.service.delete_document(paper)
            continue
        hidden = kind not in READS[role]
        refusal = EntityNotFoundError if hidden and WRITES[role] else PermissionDeniedError
        with pytest.raises(refusal):
            papers.service.update_status(paper, DocumentStatus.EXPIRED)
        with pytest.raises(refusal):
            papers.service.delete_document(paper)
        with pytest.raises(PermissionDeniedError):
            papers.service.create_document(papers.dto(kind))
    login(UserRole.ADMINISTRADOR)
    kept = {paper.title: paper.status for paper in papers.service.list_documents()}
    assert kept == {kind.value: DocumentStatus.PENDING.value for kind in set(DocumentEntityType) - WRITES[role]}


def test_the_panel_offers_only_what_the_role_can_do(papers, qtbot_or_app, monkeypatch):
    login(UserRole.FINANCEIRO)
    panel = DocumentsPanel(papers.service, papers.svcs.member_service)
    panel.refresh()
    seen = {}
    for row, paper in enumerate(panel._docs):
        panel.table.selectRow(row)
        seen[paper.entity_type] = (panel.btn_validate.isEnabled(), panel.btn_delete.isEnabled())
        if paper.entity_type == MEMBER.value:
            assert "deste vínculo" in panel.btn_delete.toolTip()
    assert seen == {kind.value: (kind is not MEMBER,) * 2 for kind in DocumentEntityType}
    assert panel.btn_new.isEnabled()

    def offered():
        found = []

        def read(dialog):
            boxes = {box.accessibleName(): box for box in dialog.findChildren(QComboBox)}
            links = boxes["Vínculo do documento"]
            found.extend(links.itemData(i) for i in range(links.count()))
            found.append("Cooperado:" in {label.text() for label in dialog.findChildren(QLabel)})
            return 0

        monkeypatch.setattr(QDialog, "exec", read)
        panel._on_new_document()
        return found

    assert offered() == [COOPERATIVE.value, False]
    login(UserRole.GESTOR)
    assert offered() == [COOPERATIVE.value, MEMBER.value, True]


@pytest.fixture
def qtbot_or_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_the_dashboard_counts_the_papers_the_list_shows(papers):
    for role in (UserRole.ADMINISTRADOR, UserRole.FINANCEIRO, UserRole.CONSULTA):
        login(role)
        [alert] = [a for a in papers.svcs.dashboard_service.get_actionable_alerts(reference_date=date.today())
                   if a.code == "DOCUMENT_ALERTS"]
        assert alert.count == len(papers.service.list_documents(only_alerts=True))


# --- S-10: quem decidiu ---------------------------------------------------------------------------------------
def test_every_audit_line_written_by_the_program_names_its_author():
    """Quem grava em ``audit_logs`` informa ``user`` e ``user_id``; sem eles, a linha sai como "sistema"."""
    silent = []
    for path in (ROOT / "src" / "coopera").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "log"):
                continue
            given = {k.arg: k.value for k in node.keywords}
            named = {"user", "user_id"} <= {name for name, value in given.items() if not isinstance(value, ast.Constant)}
            if "entity_name" in given and not named:
                silent.append(ast.unparse(node))
    # Só quando ainda não há operador: a criação do primeiro administrador e a senha recusada.
    assert len(silent) == 2
    for known in ("initial_bootstrap", "LOGIN_FAILED"):
        assert any(known in call for call in silent)


def test_recovering_the_identity_of_the_station_names_the_operator(db_session, tmp_path, monkeypatch):
    from coopera.application.sync.device_recovery_service import DeviceRecoveryService

    user = login(UserRole.ADMINISTRADOR)
    DeviceRecoveryService(db_session).reset_and_revoke_for_re_pairing(tmp_path / "device_id", reason="Troca de disco")
    [line] = db_session.scalars(select(AuditLogModel).where(AuditLogModel.entity_name == "DeviceIdentity"))
    assert (line.user, line.user_id) == (user.username, user.id)


# --- S-12: a instalação alternativa ---------------------------------------------------------------------------
def _names(lines) -> set[str]:
    return {re.split(r"[<>=!~\[ ]", line.strip())[0].lower() for line in lines if line.strip() and line[0] != "#"}


def test_requirements_and_notice_list_every_library_of_the_project():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    needed = set(project["dependencies"])
    listed = {line.strip() for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()}
    assert needed <= listed
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8").lower()
    assert [name for name in _names(needed) if name not in notice] == []


# --- S-19: o log técnico --------------------------------------------------------------------------------------
PHRASE = "açaí brisa canoa dendê estrela farinha garoa"


def _logged(message: str, *args, error: Exception | None = None) -> str:
    """O que chega ao arquivo: filtro e formatador, como em ``setup_technical_logging``."""
    record = logging.LogRecord("coopera", logging.ERROR, __file__, 1, message, args, None)
    if error is not None:
        record.exc_info = (type(error), error, None)
    assert SensitiveDataFilter().filter(record)
    return SanitizingFormatter("%(message)s").format(record)


@pytest.mark.parametrize("text", [
    f"passphrase={PHRASE}", f"passphrase='{PHRASE}'", f'passphrase = "{PHRASE}"', f"recovery_phrase={PHRASE}",
    f"recovery_phrase: '{PHRASE}'", f"frase_senha={PHRASE}", f"frase-senha: {PHRASE}", f"Frase-senha de recuperação: {PHRASE}",
    f"backup_passphrase='{PHRASE}'", f"passphrase_confirm='{PHRASE}'", f"senha='{PHRASE}'", f"nova_senha={PHRASE}",
    f"password2={PHRASE}", f"passphrase=b'{PHRASE}'", f'{{"passphrase": "{PHRASE}"}}', f"{{'recovery_phrase': '{PHRASE}'}}",
    f"passphrase='{PHRASE}", f"passphrase='d'água {PHRASE}'", f"passphrase='{PHRASE}, {PHRASE}'", f"senha=x, {PHRASE}",
    f"Backup(path='a', passphrase='{PHRASE}', count=3)", f"phrase='{PHRASE}'", f"typed_phrase={PHRASE}",
    f"senha    = {PHRASE}", f"password:       '{PHRASE}'", f"passphrase=x: {PHRASE}", f"passphrase=x y= {PHRASE}",
    f'"{{\\"passphrase\\": \\"{PHRASE}\\"}}"', f"[('passphrase', '{PHRASE}')]", f"senhaAtual={PHRASE}",
    f"Frase-senha (7 palavras): {PHRASE}", f"https://sede/entrar?token={PHRASE}",
])
def test_no_word_of_a_secret_reaches_the_log(text):
    for written in (_logged(text), _logged("Falha: %s", text), _logged("Falha.", error=ValueError(text))):
        assert "[PROTEGIDO]" in written
        assert [word for word in PHRASE.split() if word in written] == []


def test_the_secret_given_as_argument_is_hidden_and_the_line_is_written():
    """``"senha=%s"`` era protegido antes de receber o argumento: a linha se perdia, e o segredo ia para o terminal."""
    assert _logged("senha=%s", PHRASE) == "senha=[PROTEGIDO]"
    assert _logged("usuario=%s senha=%s tentativa=%d", "ana", PHRASE, 3) == "usuario=ana senha=[PROTEGIDO]"
    assert PHRASE not in _logged("Dados: %s", {"recovery_phrase": PHRASE, "etapa": 2})
    assert _logged("Dados: %(etapa)s", {"passphrase": PHRASE, "etapa": 2}) == "Dados: 2"


def test_an_object_that_cannot_be_written_does_not_stop_who_logs(tmp_path, monkeypatch):
    class Broken:
        def __str__(self):
            raise RuntimeError("sem texto")

    monkeypatch.setattr(logging, "raiseExceptions", False)
    handler = logging.FileHandler(tmp_path / "log.txt", encoding="utf-8")
    handler.addFilter(SensitiveDataFilter())
    handler.setFormatter(SanitizingFormatter("%(message)s"))
    logger = logging.getLogger("coopera.teste_etapa4")
    monkeypatch.setattr(logger, "propagate", False)
    logger.addHandler(handler)
    logger.error("Objeto: %s", Broken())
    logger.error("Segue.")
    handler.close()
    assert (tmp_path / "log.txt").read_text(encoding="utf-8") == "Segue.\n"


def test_what_is_not_a_secret_stays_readable():
    text = "Backup(path='C:/copia', passphrase='a b', count=3) falhou: disco cheio"
    assert _logged(text) == "Backup(path='C:/copia', passphrase='[PROTEGIDO]', count=3) falhou: disco cheio"
    for plain in ("Secretaria: reunião às 9h", "A senha não confere.", "Falha ao abrir a cópia: disco cheio", "100% pronto"):
        assert _logged(plain) == plain
    assert _logged("{'token': None, 'estado': 'novo'}") == "{'token': [PROTEGIDO], 'estado': 'novo'}"


def test_a_long_line_does_not_stop_the_program():
    from time import perf_counter

    for text in ("senha=" + "a " * 50_000, "senha='" * 10_000, "senha=" + ", " * 50_000, "senha" + " " * 90_000, "senha=\'\\\\" * 9_000, "frase (" * 20_000, "a" * 200_000, "senha_" * 20_000):
        start = perf_counter()
        SensitiveDataFilter.sanitize_text(text)
        assert perf_counter() - start < 5
