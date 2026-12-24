# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Jornada UX 02 — Cadastro de cooperado (simulação exploratória com dados sintéticos).

Percorre na interface real (PySide6 offscreen) as tarefas de cadastro, busca,
edição, inativação/reativação e consulta da conta individual de cooperados:
1. Caminho feliz: cadastro com CPF com máscara, sem máscara e sem CPF; edição;
   inativação com filtro "Apenas ativos"; reativação; consulta de conta individual;
   verificação de perfil CONSULTA.
2. Desvios realistas: nome vazio, CPF inválido, CPF duplicado (com e sem máscara),
   cancelamento no meio da edição/inativação e recusa de escrita para perfis sem
   MEMBER_WRITE.
3. Asserções de atritos encontrados (J2-01 a J2-07), que documentam o comportamento
   esperado antes de qualquer correção em src/.
"""

from __future__ import annotations

import os

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import MemberCreateDTO, MemberUpdateDTO, UserDTO
from coopera.application.session_context import SessionContext
from coopera.domain.exceptions import (
    DuplicateEntityError,
    PermissionDeniedError,
    ValidationError,
)
from coopera.domain.value_objects import UserRole
from coopera.infrastructure.database.models import MemberModel
from coopera.presentation.dialogs.member_account_dialog import MemberAccountDialog
from coopera.presentation.dialogs.member_dialog import MemberDialog
from coopera.presentation.views.members_view import MembersView


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _synthetic_cpf(seed9: str, *, masked: bool = False) -> str:
    """Gera um CPF sintético matematicamente válido a partir de 9 dígitos de teste."""
    assert len(seed9) == 9 and seed9.isdigit()
    nums = [int(ch) for ch in seed9]
    s1 = sum(nums[i] * (10 - i) for i in range(9))
    d1 = 0 if (s1 % 11) < 2 else 11 - (s1 % 11)
    nums.append(d1)
    s2 = sum(nums[i] * (11 - i) for i in range(10))
    d2 = 0 if (s2 % 11) < 2 else 11 - (s2 % 11)
    nums.append(d2)
    raw = "".join(str(n) for n in nums)
    if masked:
        return f"{raw[:3]}.{raw[3:6]}.{raw[6:9]}-{raw[9:]}"
    return raw


@pytest.fixture
def captured_boxes(monkeypatch):
    """Captura textos de QMessageBox exibidos ao operador durante a simulação."""
    boxes: dict[str, list[tuple[str, str]]] = {
        "warning": [],
        "critical": [],
        "information": [],
        "question": [],
    }
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda parent, title, text, *a, **k: (
            boxes["warning"].append((title, text)),
            QMessageBox.StandardButton.Ok,
        )[1],
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text, *a, **k: (
            boxes["critical"].append((title, text)),
            QMessageBox.StandardButton.Ok,
        )[1],
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda parent, title, text, *a, **k: (
            boxes["information"].append((title, text)),
            QMessageBox.StandardButton.Ok,
        )[1],
    )
    return boxes


def _user(role: UserRole, username: str) -> UserDTO:
    return UserDTO(
        id=f"u-j2-{role.value.lower()}",
        username=username,
        full_name=f"Operador {role.value}",
        role=role,
        is_active=True,
    )


# ---------------------------------------------------------------------------
# 1. Caminho feliz da Jornada 02
# ---------------------------------------------------------------------------


def test_jornada_02_caminho_feliz_cadastro_edicao_inativacao_e_busca(
    db_session, monkeypatch, captured_boxes
):
    """Caminho feliz: cadastra, edita, busca, inativa, reativa e consulta conta individual."""
    app = _qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.TECNICO, "pedro.tecnico"))

    view = MembersView(
        member_service=svcs.member_service,
        member_account_service=svcs.member_account_service,
    )
    view.refresh()
    assert view.table.rowCount() == 0

    cpf_masked = _synthetic_cpf("123456789", masked=True)
    cpf_plain = _synthetic_cpf("987654321", masked=False)

    # 1. Cadastro de 3 cooperados via MemberDialog (CPF com máscara, sem máscara e opcional vazio)
    specs = [
        ("João Conceição", "COOP-001", cpf_masked, "93991234567", "Igarapé-Açu"),
        ("Maria Nazaré", "COOP-002", cpf_plain, "(93) 98111-2233", "Santarém"),
        ("Raimundo Nonato", "", "", "", "Óbidos"),
    ]
    for name, code, cpf, phone, comm in specs:
        dlg = MemberDialog(parent=view)
        dlg.name_input.setText(name)
        dlg.code_input.setText(code)
        dlg.cpf_input.setText(cpf)
        dlg.phone_input.setText(phone)
        dlg.community_input.setText(comm)
        dlg._on_save()
        dto = dlg.get_create_dto()
        svcs.member_service.create_member(dto)
        dlg.close()

    view.refresh()
    assert view.table.rowCount() == 3
    # Na tabela, ambos os CPFs são exibidos formatados
    displayed_cpfs = {view.table.item(r, 2).text() for r in range(view.table.rowCount())}
    assert cpf_masked in displayed_cpfs
    assert _synthetic_cpf("987654321", masked=True) in displayed_cpfs
    assert "-" in displayed_cpfs

    # 2. Busca por nome (exato com acento) e código
    view.search_input.setText("COOP-002")
    view._execute_search_now()
    assert view.table.rowCount() == 1
    assert view.table.item(0, 1).text() == "Maria Nazaré"

    view.search_input.clear()
    view._execute_search_now()
    assert view.table.rowCount() == 3

    # 3. Edição via MemberDialog preservando dados e registrando trilha
    view.table.selectRow(0)
    selected = view._get_selected_member()
    assert selected is not None
    edit_dlg = MemberDialog(member=selected, parent=view)
    edit_dlg.notes_input.setPlainText("Produtor de açaí e castanha")
    edit_dlg._on_save()
    updated = svcs.member_service.update_member(edit_dlg.get_update_dto())
    edit_dlg.close()
    assert updated.notes == "Produtor de açaí e castanha"
    view.refresh()  # a tela recarrega depois de editar; sobre a lista velha, inativar é recusado

    # 4. Inativação com cancelamento no meio e depois confirmação
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *a, **k: QMessageBox.StandardButton.No,
    )
    view.toggle_member_status()
    assert svcs.member_service.get_member(selected.id).is_active is True

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *a, **k: QMessageBox.StandardButton.Yes,
    )
    view.toggle_member_status()
    assert svcs.member_service.get_member(selected.id).is_active is False

    # Filtro "Apenas ativos" oculta o inativo
    view.active_only_check.setChecked(True)
    app.processEvents()
    assert view.table.rowCount() == 2

    # Desmarca filtro e reativa o cooperado
    view.active_only_check.setChecked(False)
    app.processEvents()
    assert view.table.rowCount() == 3
    for row in range(view.table.rowCount()):
        if view.table.item(row, 1).text() == selected.name:
            view.table.selectRow(row)
            break
    view.toggle_member_status()
    assert svcs.member_service.get_member(selected.id).is_active is True

    # 5. Para TECNICO (sem FINANCE_READ), Conta Individual fica bloqueada (DP-05 / Inc 199)
    assert not view.btn_member_account.isEnabled()

    # 6. Perfil CONSULTA vê a tabela e abre Conta Individual, mas não pode criar/editar/inativar
    SessionContext.set_current_user(_user(UserRole.CONSULTA, "joao.consulta"))
    view.refresh()
    view.table.selectRow(0)
    assert not view.btn_new.isEnabled()
    assert not view.btn_edit.isEnabled()
    assert not view.btn_toggle_active.isEnabled()
    assert view.btn_member_account.isEnabled()
    acct_dlg = MemberAccountDialog(svcs.member_account_service, selected, parent=view)
    assert acct_dlg.statement is not None
    acct_dlg.close()
    with pytest.raises(PermissionDeniedError):
        svcs.member_service.create_member(MemberCreateDTO(name="Sem Permissão"))

    view.close()


# ---------------------------------------------------------------------------
# 2. Desvios realistas da Jornada 02
# ---------------------------------------------------------------------------


def test_jornada_02_desvios_realistas_cpf_invalido_duplicado_e_permissoes(
    db_session, monkeypatch, captured_boxes
):
    """Desvios: nome vazio, CPF inválido, CPF duplicado (formatos distintos) e perfil sem escrita."""
    _qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR, "maria.admin"))

    # 1. Nome vazio recusado no diálogo
    dlg = MemberDialog()
    dlg.name_input.setText("   ")
    dlg._on_save()
    assert len(captured_boxes["warning"]) == 1
    assert "nome" in captured_boxes["warning"][-1][1].lower()

    # 2. CPFs inválidos (sequência repetida, dígito verificador errado, incompleto)
    for bad_cpf in ("111.111.111-11", "123.456.789-00", "12345"):
        dlg.name_input.setText("Produtor Teste")
        dlg.cpf_input.setText(bad_cpf)
        before = len(captured_boxes["warning"])
        dlg._on_save()
        assert len(captured_boxes["warning"]) == before + 1
        assert "cpf" in captured_boxes["warning"][-1][1].lower()
    dlg.close()

    # 3. CPF duplicado recusado mesmo alternando entre máscara e só dígitos
    cpf_masked = _synthetic_cpf("246813579", masked=True)
    cpf_plain = _synthetic_cpf("246813579", masked=False)
    svcs.member_service.create_member(MemberCreateDTO(name="Cooperado Um", cpf=cpf_masked))
    with pytest.raises(DuplicateEntityError):
        svcs.member_service.create_member(MemberCreateDTO(name="Cooperado Dois", cpf=cpf_plain))

    # 4. Perfil FINANCEIRO (sem MEMBER_WRITE) não pode cadastrar nem inativar
    SessionContext.set_current_user(_user(UserRole.FINANCEIRO, "carlos.fin"))
    with pytest.raises(PermissionDeniedError):
        svcs.member_service.create_member(MemberCreateDTO(name="Bloqueado"))


# ---------------------------------------------------------------------------
# 3. Asserções dos atritos encontrados (documentam o comportamento esperado)
# ---------------------------------------------------------------------------


def test_atrito_j2_01_busca_sem_acento_e_caixa_acentuada(db_session, captured_boxes):
    """J2-01 (ERRO): buscar sem acento ou com maiúscula acentuada encontra cooperados preservando grafia."""
    _qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR, "maria.admin"))

    svcs.member_service.create_member(
        MemberCreateDTO(name="João Conceição", internal_code="COOP-001", community="Igarapé-Açu")
    )
    svcs.member_service.create_member(
        MemberCreateDTO(name="Ângela Souza", community="Santarém")
    )
    svcs.member_service.create_member(
        MemberCreateDTO(
            name="José Pedro",
            cpf=_synthetic_cpf("001200300", masked=False),
            community="Óbidos",
        )
    )

    assert [m.name for m in svcs.member_service.search_members("joao")] == ["João Conceição"]
    assert [m.name for m in svcs.member_service.search_members("igarape")] == ["João Conceição"]
    assert [m.name for m in svcs.member_service.search_members("IGARAPÉ")] == ["João Conceição"]
    assert [m.name for m in svcs.member_service.search_members("santarem")] == ["Ângela Souza"]
    assert [m.name for m in svcs.member_service.search_members("óbidos")] == ["José Pedro"]
    # Grafia original preservada
    joao = svcs.member_service.search_members("joao")[0]
    assert joao.name == "João Conceição"
    assert joao.community == "Igarapé-Açu"
    # Código alfanumérico não deve casar por engano com dígitos de CPF alheio
    assert [m.name for m in svcs.member_service.search_members("COOP-001")] == ["João Conceição"]


def test_atrito_j2_02_busca_por_cpf_com_ou_sem_mascara(db_session, captured_boxes):
    """J2-02 (ERRO): grava 11 dígitos, aceita máscara/'CPF:', trata legado sem regravar e bloqueia duplicidade."""
    _qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR, "maria.admin"))

    # 1. Registro legado já salvo no banco com máscara (não deve ser regravado)
    legacy_plain = _synthetic_cpf("777888999", masked=False)
    legacy_masked = _synthetic_cpf("777888999", masked=True)
    legacy_row = MemberModel(
        id="legacy-member-cpf-190",
        name="Cooperado Legado",
        cpf=legacy_masked,
        community="Alenquer",
        is_active=True,
    )
    db_session.add(legacy_row)
    db_session.commit()

    # 2. Novo cooperado salvo com máscara -> gravado com 11 dígitos sem máscara
    cpf_a_plain = _synthetic_cpf("321654987", masked=False)
    cpf_a_masked = _synthetic_cpf("321654987", masked=True)
    created_a = svcs.member_service.create_member(
        MemberCreateDTO(name="Cooperado Novo Máscara", cpf=cpf_a_masked)
    )
    assert created_a.cpf == cpf_a_plain

    # 3. Novo cooperado com prefixo colado "CPF: ..." -> aceito e gravado com 11 dígitos
    cpf_b_plain = _synthetic_cpf("654987321", masked=False)
    cpf_b_masked = _synthetic_cpf("654987321", masked=True)
    created_b = svcs.member_service.create_member(
        MemberCreateDTO(name="Cooperado Prefixo", cpf=f"CPF: {cpf_b_masked}")
    )
    assert created_b.cpf == cpf_b_plain

    # 4. Edição com máscara -> gravado com 11 dígitos
    cpf_b_new_plain = _synthetic_cpf("654987322", masked=False)
    cpf_b_new_masked = _synthetic_cpf("654987322", masked=True)
    updated_b = svcs.member_service.update_member(
        MemberUpdateDTO(id=created_b.id, name=created_b.name, cpf=cpf_b_new_masked, is_active=True)
    )
    assert updated_b.cpf == cpf_b_new_plain

    # 5. Busca por CPF legado (com máscara, sem máscara e com prefixo CPF:) sem regravar histórico
    assert [m.name for m in svcs.member_service.search_members(legacy_plain)] == ["Cooperado Legado"]
    assert [m.name for m in svcs.member_service.search_members(legacy_masked)] == ["Cooperado Legado"]
    assert [m.name for m in svcs.member_service.search_members(f"CPF: {legacy_masked}")] == ["Cooperado Legado"]
    db_session.expire_all()
    assert db_session.get(MemberModel, "legacy-member-cpf-190").cpf == legacy_masked

    # 6. Busca por CPF gravado em 11 dígitos usando formato com máscara (e vice-versa)
    assert [m.name for m in svcs.member_service.search_members(cpf_a_masked)] == ["Cooperado Novo Máscara"]
    assert [m.name for m in svcs.member_service.search_members(cpf_a_plain)] == ["Cooperado Novo Máscara"]

    # 7. Duplicidade bloqueada entre formas com e sem máscara (inclusive contra registro legado)
    for dup_val in (legacy_plain, legacy_masked, f"CPF: {legacy_masked}"):
        with pytest.raises(DuplicateEntityError):
            svcs.member_service.create_member(MemberCreateDTO(name="Dup Legado", cpf=dup_val))
    with pytest.raises(DuplicateEntityError):
        svcs.member_service.create_member(MemberCreateDTO(name="Dup Novo", cpf=cpf_a_masked))
    with pytest.raises(DuplicateEntityError):
        svcs.member_service.update_member(
            MemberUpdateDTO(id=created_b.id, name=created_b.name, cpf=legacy_plain, is_active=True)
        )

    # 8. Prefixo não reconhecido (lixo) é recusado
    with pytest.raises(ValidationError):
        svcs.member_service.create_member(MemberCreateDTO(name="Lixo CPF", cpf=f"RG {cpf_b_plain}"))


def test_atrito_j2_03_checkbox_ativo_nao_e_ignorado_no_novo_cooperado(db_session, captured_boxes):
    """J2-03 (ERRO): 'Novo Cooperado' oculta 'Cooperado Ativo'; edição mantém o controle visível."""
    _qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR, "maria.admin"))

    dlg_new = MemberDialog()
    assert dlg_new.active_check.isHidden(), (
        "J2-03: MemberDialog exibe 'Cooperado Ativo' em modo criação, mas MemberCreateDTO ignora o valor."
    )
    dlg_new.close()

    member = svcs.member_service.create_member(MemberCreateDTO(name="Cooperada Ativa"))
    assert member.is_active is True
    dlg_edit = MemberDialog(member=member)
    assert not dlg_edit.active_check.isHidden()
    dlg_edit.close()


def test_atrito_j2_04_cpf_duplicado_na_tela_abre_warning_e_nao_critical(
    db_session, monkeypatch, captured_boxes
):
    """J2-04 (CONFUSÃO): erro de domínio abre warning e falha inesperada abre critical (criação, edição, status)."""
    _qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR, "maria.admin"))

    cpf = _synthetic_cpf("112233445", masked=True)
    orig = svcs.member_service.create_member(MemberCreateDTO(name="Cooperado Original", cpf=cpf))
    other = svcs.member_service.create_member(MemberCreateDTO(name="Outro Cooperado"))

    view = MembersView(member_service=svcs.member_service)
    view.refresh()

    # 1. Criação com CPF duplicado -> warning (não critical)
    calls_new = {"n": 0}

    def _fake_exec_new(self: MemberDialog) -> int:
        calls_new["n"] += 1
        if calls_new["n"] == 1:
            self.name_input.setText("Cooperado Repetido")
            self.cpf_input.setText(cpf)
            return QDialog.DialogCode.Accepted
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(MemberDialog, "exec", _fake_exec_new)
    view.open_new_member_dialog()
    assert captured_boxes["critical"] == [], "J2-04: CPF duplicado abriu QMessageBox.critical."
    assert len(captured_boxes["warning"]) == 1
    assert "cpf" in captured_boxes["warning"][0][1].lower()

    # 2. Edição com CPF duplicado -> warning (não critical)
    for r in range(view.table.rowCount()):
        if view.table.item(r, 1).text() == other.name:
            view.table.selectRow(r)
            break
    calls_edit = {"n": 0}

    def _fake_exec_edit(self: MemberDialog) -> int:
        calls_edit["n"] += 1
        if calls_edit["n"] == 1:
            self.cpf_input.setText(cpf)
            return QDialog.DialogCode.Accepted
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(MemberDialog, "exec", _fake_exec_edit)
    view.open_edit_member_dialog()
    assert captured_boxes["critical"] == []
    assert len(captured_boxes["warning"]) == 2

    # 3. Alteração de status: erro de domínio -> warning; erro inesperado -> critical
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(
        svcs.member_service,
        "deactivate_member",
        lambda _mid, **_kw: (_ for _ in ()).throw(ValidationError("Bloqueio de domínio simulado.")),
    )
    view.toggle_member_status()
    assert len(captured_boxes["warning"]) == 3
    assert "domínio simulado" in captured_boxes["warning"][-1][1]
    assert captured_boxes["critical"] == []

    monkeypatch.setattr(
        svcs.member_service,
        "deactivate_member",
        lambda _mid, **_kw: (_ for _ in ()).throw(RuntimeError("falha inesperada simulada")),
    )
    view.toggle_member_status()
    assert len(captured_boxes["critical"]) == 1
    assert "Nada foi gravado" in captured_boxes["critical"][-1][1]  # rodada 6: o texto técnico vai para o log
    assert "simulada" not in captured_boxes["critical"][-1][1]
    assert orig.id != other.id
    view.close()


def test_atrito_j2_05_comunidade_com_autocompletar_e_espacos_normalizados(db_session, captured_boxes):
    """J2-05 (ATRITO): comunidade sugere localidades (sem acento/caixa), colapsa espaços e preserva digitação livre."""
    _qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR, "maria.admin"))

    created = svcs.member_service.create_member(
        MemberCreateDTO(name="Produtora Clara", community="Vila   Santa   Maria")
    )
    assert created.community == "Vila Santa Maria"

    svcs.member_service.create_member(MemberCreateDTO(name="Produtor B", community="Igarapé-Açu"))
    svcs.member_service.create_member(MemberCreateDTO(name="Produtor C", community="Santarém"))

    communities = svcs.member_service.list_communities()
    assert "Igarapé-Açu" in communities
    assert "Santarém" in communities

    dlg = MemberDialog(communities=communities)
    completer = dlg.community_input.completer()
    assert completer is not None, (
        "J2-05: campo Comunidade não oferece autocompletar com comunidades já cadastradas."
    )

    # Digitar sem acento filtra sugestões ignorando acento e caixa
    dlg.community_input.setText("igarape")
    model = completer.completionModel()
    suggestions = [model.index(r, 0).data() for r in range(model.rowCount())]
    assert suggestions == ["Igarapé-Açu"]

    # Sem escolher a sugestão, a grafia digitada pelo operador é preservada (só colapsando espaços ao salvar)
    dlg.name_input.setText("Produtor Grafia Livre")
    dlg.community_input.setText("Igarape   Acu")
    dto = dlg.get_create_dto()
    saved_free = svcs.member_service.create_member(dto)
    assert saved_free.community == "Igarape Acu"
    dlg.close()


def test_atrito_j2_06_rodape_concordancia_busca_vazia_e_dica_botoes(db_session, captured_boxes):
    """J2-06 (ATRITO): rodapé com concordância singular/plural, busca vazia clara e dica nos botões."""
    _qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR, "maria.admin"))
    svcs.member_service.create_member(MemberCreateDTO(name="Cooperada Única", community="Ramal 2"))

    view = MembersView(
        member_service=svcs.member_service,
        member_account_service=svcs.member_account_service,
    )
    view.refresh()

    # 1. Singular correto para 1 cooperado
    assert view.status_bar.text() == "Exibindo 1 cooperado (1 ativo)."

    # 2. Botões desabilitados sem seleção têm dica explicativa (set_action_state)
    assert not view.btn_edit.isEnabled()
    assert "selecione" in view.btn_edit.toolTip().lower()
    assert not view.btn_toggle_active.isEnabled()
    assert "selecione" in view.btn_toggle_active.toolTip().lower()
    assert not view.btn_member_account.isEnabled()
    assert "selecione" in view.btn_member_account.toolTip().lower()

    # 3. Busca vazia diz claramente "Nenhum cooperado encontrado"
    view.search_input.setText("nome-inexistente-xyz")
    view._execute_search_now()
    assert "nenhum cooperado encontrado" in view.status_bar.text().lower()

    # 4. Perfil CONSULTA vê dica explicando falta de permissão
    SessionContext.set_current_user(_user(UserRole.CONSULTA, "joao.consulta"))
    view.search_input.clear()
    view._execute_search_now()
    assert not view.btn_new.isEnabled()
    assert "permissão" in view.btn_new.toolTip().lower()
    view.close()


def test_atrito_j2_07_cpf_formatado_na_edicao_e_mensagem_invalido_orientativa(
    db_session, captured_boxes
):
    """J2-07 (CONFUSÃO/ATRITO): CPF e telefone formatados na edição e aviso orienta 11 dígitos/opcional."""
    _qapp()
    svcs = build_application_services()
    SessionContext.set_current_user(_user(UserRole.ADMINISTRADOR, "maria.admin"))

    cpf_plain = _synthetic_cpf("556677889", masked=False)
    cpf_masked = _synthetic_cpf("556677889", masked=True)
    member = svcs.member_service.create_member(
        MemberCreateDTO(name="Cooperado Sem Pontos", cpf=cpf_plain, phone="93991234567")
    )

    edit_dlg = MemberDialog(member=member)
    assert edit_dlg.cpf_input.text() == cpf_masked
    assert edit_dlg.phone_input.text() == "(93) 99123-4567"

    # Mensagem de CPF inválido orienta conferir 11 dígitos e informa que pode ficar em branco
    edit_dlg.cpf_input.setText("12345")
    edit_dlg._on_save()
    assert captured_boxes["warning"]
    msg = captured_boxes["warning"][-1][1].lower()
    assert "11" in msg
    assert "branco" in msg or "opcional" in msg
    edit_dlg.close()
