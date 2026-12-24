# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Simulação UX — Jornada 11: Perfil Consulta e perfis restritos em navegação ponta a ponta.

Exercita o ``MainWindow`` real em PySide6 (Qt offscreen) sobre uma cooperativa
sintética completa com os cinco perfis do Nexotiva (ADMINISTRADOR, GESTOR,
FINANCEIRO, TECNICO e CONSULTA), cobrindo:

1. Caminhos felizes das operações autorizadas (com foco principal nas 15 etapas
   do perfil CONSULTA, além de TECNICO, FINANCEIRO, GESTOR e ADMINISTRADOR).
2. Desvios realistas: matriz RBAC nos serviços, privacidade de vendas
   particulares em todos os canais (inclusive arquivos PDF/CSV/XLSX abertos e
   inspecionados), atalhos (Ctrl+N, F5, Ctrl+B, Enter, Esc, Tab, duplo clique)
   e as 8 sequências obrigatórias de logout/novo login na mesma ``MainWindow``.
3. Testes vermelhos reproduzindo cada atrito real encontrado (``J11-01`` a
   ``J11-09``), mantendo ``src/`` intacto para definição do Inc 199.
"""

from __future__ import annotations

import csv
import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import openpyxl
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QMessageBox,
    QPushButton,
    QWidget,
)

from coopera.application.bootstrap import AppServices, build_application_services  # noqa: E402
from coopera.application.cooperative_service import CooperativeUpdateDTO  # noqa: E402
from coopera.application.dtos import (  # noqa: E402
    BuyerCreateDTO,
    CollectionPointCreateDTO,
    CollectionScheduleCreateDTO,
    CommercialContractCreateDTO,
    CommercialOperationCreateDTO,
    ContractItemCreateDTO,
    ContributionPolicyCreateDTO,
    CustodyAuthorizationCreateDTO,
    FinancialTitleCreateDTO,
    FinancialTitleSettlementCreateDTO,
    InventoryMovementCreateDTO,
    MemberCreateDTO,
    OperationalDocumentCreateDTO,
    PriceFixationCreateDTO,
    ProductCreateDTO,
    ProductionCostCreateDTO,
    ProductionRecordCreateDTO,
    QualityInspectionCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    StockReservationCreateDTO,
    StorageExposureDTO,
    TransactionCreateDTO,
    UserCreateDTO,
)
from coopera.application.receiving_contracts import (  # noqa: E402
    ReceivingDecisionDTO,
    ReceivingProposalDTO,
)
from coopera.application.session_context import SessionContext  # noqa: E402
from coopera.application.storage_security_service import StorageSecurityService  # noqa: E402
from coopera.domain.exceptions import PermissionDeniedError  # noqa: E402
from coopera.domain.value_objects import (  # noqa: E402
    ROLE_PERMISSIONS,
    AllocationMethod,
    BuyerType,
    CommercialModality,
    CostCategory,
    DocumentEntityType,
    DocumentStatus,
    MovementType,
    PaymentMethod,
    PaymentStatus,
    Permission,
    QualityVerdict,
    TitleOriginType,
    TitleType,
    TransactionType,
    UserRole,
)
from coopera.presentation.dialogs.audit_details_dialog import AuditDetailsDialog  # noqa: E402
from coopera.presentation.dialogs.login_dialog import LoginDialog  # noqa: E402
from coopera.presentation.dialogs.member_account_dialog import MemberAccountDialog  # noqa: E402
from coopera.presentation.dialogs.sale_deliveries_dialog import (  # noqa: E402
    SaleDeliveriesDialog,
    SaleItemOriginsDialog,
)
from coopera.presentation.main_window import MainWindow  # noqa: E402
from coopera.presentation.views.commercial_operations_panel import (  # noqa: E402
    OperationDeliveriesDialog,
)
from tests.open_tabs import open_every_tab

D = Decimal

PRIVATE_BUYER_MARKER = "Comprador Particular Sigiloso Z9"
PRIVATE_AMOUNT_STR = "777,77"
PRIVATE_AMOUNT_RAW = "777.77"
PRIVATE_DOC_TITLE = "Recibo Sigiloso Particular Z9"
PRIVATE_TITLE_DESC = "Contribuição Venda Particular Sigilosa Z9"


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _synth_pwd(tag: str) -> str:
    """Gera senha sintética válida (>=10 chars) em tempo de teste."""
    return f"Tapajos#{tag}#2026"


def _valid_cpf(seed_9: str) -> str:
    """Calcula dígitos verificadores mod-11 para um CPF sintético de teste."""
    digits = [int(ch) for ch in seed_9]
    s1 = sum(d * w for d, w in zip(digits, range(10, 1, -1), strict=True))
    d1 = 0 if (s1 % 11) < 2 else 11 - (s1 % 11)
    digits.append(d1)
    s2 = sum(d * w for d, w in zip(digits, range(11, 1, -1), strict=True))
    d2 = 0 if (s2 % 11) < 2 else 11 - (s2 % 11)
    digits.append(d2)
    return "".join(str(d) for d in digits)


def _cleanup_widget(widget: QWidget | None) -> None:
    if widget is None:
        return
    try:
        widget.close()
        widget.deleteLater()
        _qapp().processEvents()
    except Exception:
        pass


def _make_boxes_capture(monkeypatch, *, question_reply=QMessageBox.StandardButton.Yes):
    """Captura chamadas a QMessageBox sem bloquear em modo offscreen."""
    boxes: dict[str, list[tuple]] = {
        "warning": [],
        "critical": [],
        "information": [],
        "question": [],
    }
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, t, m, *a, **k: boxes["warning"].append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _p, t, m, *a, **k: boxes["critical"].append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, t, m, *a, **k: boxes["information"].append((t, m)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda _p, t, m, *a, **k: boxes["question"].append((t, m, a, k)) or question_reply
        ),
    )
    return boxes


def _real_login_via_dialog(auth_service, username: str, password: str):
    """Autentica via LoginDialog real (preenchendo campos e disparando _handle_login)."""
    dlg = LoginDialog(auth_service=auth_service)
    try:
        dlg.input_username.setText(username)
        dlg.input_password.setText(password)
        dlg._handle_login()
        assert dlg.authenticated_user is not None, f"Falha no LoginDialog para {username}"
        return dlg.authenticated_user
    finally:
        _cleanup_widget(dlg)


def _switch_operator_via_real_logout_and_login(
    monkeypatch,
    window: MainWindow,
    next_username: str,
    next_password: str,
) -> list[tuple]:
    """Executa logout real (_handle_logout) e reautenticação real via LoginDialog na mesma MainWindow."""
    question_calls: list[tuple] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda _p, t, m, *a, **k: question_calls.append((t, m, a, k)) or QMessageBox.StandardButton.Yes
        ),
    )

    def _auto_login_exec(self_dlg: LoginDialog) -> int:
        self_dlg.input_username.setText(next_username)
        self_dlg.input_password.setText(next_password)
        self_dlg._handle_login()
        return int(QDialog.DialogCode.Accepted) if self_dlg.authenticated_user else int(QDialog.DialogCode.Rejected)

    monkeypatch.setattr(LoginDialog, "exec", _auto_login_exec)
    window._handle_logout()
    _qapp().processEvents()
    return question_calls


def _seed_cooperative_scenario(monkeypatch, tmp_path: Path) -> dict:
    """Cria cooperativa sintética completa com os 5 perfis e todos os módulos populados."""
    svcs: AppServices = build_application_services()
    monkeypatch.setattr(svcs.storage_security_service, "check_data_locations", list)

    # 1. Cinco operadores reais no banco, sem troca pendente de senha
    SessionContext.clear()
    creds: dict[UserRole, tuple[str, str, str]] = {
        UserRole.ADMINISTRADOR: ("carlos.admin", "Carlos Almeida", _synth_pwd("admin")),
        UserRole.GESTOR: ("maria.gestor", "Maria Oliveira", _synth_pwd("gestor")),
        UserRole.FINANCEIRO: ("jose.financeiro", "José Santos", _synth_pwd("fin")),
        UserRole.TECNICO: ("ana.tecnico", "Ana Conceição", _synth_pwd("tec")),
        UserRole.CONSULTA: ("francisco.consulta", "Francisco Silva", _synth_pwd("cons")),
    }
    admin_u, admin_name, admin_pwd = creds[UserRole.ADMINISTRADOR]
    admin_dto = svcs.auth_service.bootstrap_first_admin(
        UserCreateDTO(
            username=admin_u,
            full_name=admin_name,
            role=UserRole.ADMINISTRADOR,
            password=admin_pwd,
            must_change_password=False,
        )
    )
    svcs.auth_service.login(admin_u, admin_pwd)

    users_by_role = {UserRole.ADMINISTRADOR: admin_dto}
    temp_pwds: dict[UserRole, str] = {}
    for role in (UserRole.GESTOR, UserRole.FINANCEIRO, UserRole.TECNICO, UserRole.CONSULTA):
        uname, fname, _final_pwd = creds[role]
        temp_pwd = _synth_pwd(f"tmp-{role.value.lower()}")
        temp_pwds[role] = temp_pwd
        svcs.user_service.create_user(
            UserCreateDTO(
                username=uname,
                full_name=fname,
                role=role,
                password=temp_pwd,
                must_change_password=True,
            )
        )
    svcs.auth_service.logout()

    for role in (UserRole.GESTOR, UserRole.FINANCEIRO, UserRole.TECNICO, UserRole.CONSULTA):
        uname, _fname, final_pwd = creds[role]
        # Primeiro login + troca real para deixar must_change_password=False
        svcs.auth_service.login(uname, temp_pwds[role])
        svcs.auth_service.change_own_password(temp_pwds[role], final_pwd)
        users_by_role[role] = SessionContext.get_current_user()
        svcs.auth_service.logout()

    # Reautentica como Administrador para popular a cooperativa
    svcs.auth_service.login(admin_u, admin_pwd)

    svcs.cooperative_service.update_cooperative(
        CooperativeUpdateDTO(
            trade_name="Cooperativa Tapajós Vivo",
            legal_name="Cooperativa Agroextrativista Tapajós Vivo Ltda",
            city="Santarém",
            state="PA",
        )
    )

    today = date.today()
    month_start = date(today.year, today.month, 1)

    # 2. Cooperados: ativos, inativo, homônimos e comunidades com acento
    m_hom1 = svcs.member_service.create_member(
        MemberCreateDTO(
            name="João Batista Souza",
            internal_code="COOP-001",
            cpf=_valid_cpf("123456789"),
            phone="93991112233",
            community="Igarapé Açú",
            admission_date=today - timedelta(days=400),
        )
    )
    m_hom2 = svcs.member_service.create_member(
        MemberCreateDTO(
            name="João Batista Souza",
            internal_code="COOP-002",
            cpf=_valid_cpf("987654321"),
            phone="93994445566",
            community="São José do Tapajós",
            admission_date=today - timedelta(days=350),
        )
    )
    m_rosa = svcs.member_service.create_member(
        MemberCreateDTO(
            name="Rosa Maria dos Anjos",
            internal_code="COOP-003",
            cpf=_valid_cpf("111222333"),
            phone="93997778899",
            community="Comunidade Açaí-Mirim",
            admission_date=today - timedelta(days=200),
        )
    )
    m_inativo = svcs.member_service.create_member(
        MemberCreateDTO(
            name="Pedro Henrique Inativo",
            internal_code="COOP-004",
            cpf=_valid_cpf("444555666"),
            community="Igarapé Açú",
            admission_date=today - timedelta(days=600),
        )
    )
    svcs.member_service.deactivate_member(m_inativo.id)

    # 3. Produtos ativos e inativo
    p_acai = svcs.product_service.create_product(
        ProductCreateDTO(name="Açaí Nativo", code="ACA-01", category="Frutos", default_unit="kg")
    )
    p_castanha = svcs.product_service.create_product(
        ProductCreateDTO(name="Castanha-do-Pará", code="CAS-01", category="Sementes", default_unit="kg")
    )
    p_andiroba = svcs.product_service.create_product(
        ProductCreateDTO(name="Óleo de Andiroba", code="AND-01", category="Óleos", default_unit="L")
    )
    p_inativo = svcs.product_service.create_product(
        ProductCreateDTO(name="Cacau Antigo", code="CAC-99", category="Sementes", default_unit="kg")
    )
    svcs.product_service.deactivate_product(p_inativo.id)

    # 4. Produção e estoque próprio + baixo estoque em Óleo de Andiroba
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=today,
            member_id=m_hom1.id,
            product_id=p_acai.id,
            quantity=D("120.000"),
            unit="kg",
            lot_or_location="Lote Açaí Igarapé",
            unit_price=D("8.50"),
            total_value=D("1020.00"),
        )
    )
    svcs.production_service.record_production(
        ProductionRecordCreateDTO(
            production_date=today,
            member_id=m_rosa.id,
            product_id=p_castanha.id,
            quantity=D("80.000"),
            unit="kg",
            lot_or_location="Lote Castanha",
            unit_price=D("12.00"),
            total_value=D("960.00"),
        )
    )
    svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=p_acai.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=D("120.000"),
            unit="kg",
            movement_date=today - timedelta(days=40),  # antes da venda mais antiga
            notes="Entrada de estoque próprio Açaí",
        )
    )
    svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=p_castanha.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=D("80.000"),
            unit="kg",
            movement_date=today - timedelta(days=40),  # antes da venda mais antiga
            notes="Entrada de estoque próprio Castanha",
        )
    )
    svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=p_andiroba.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=D("5.000"),
            unit="L",
            movement_date=today - timedelta(days=40),  # antes da venda mais antiga
            notes="Saldo inicial baixo para alerta",
        )
    )

    # 5. Recebimentos: 1 aceito em custódia + 1 pendente (registrados pelo Admin) + 1 pendente pela Técnica
    origin_hom1 = svcs.receiving_service.create_origin(m_hom1.id, "Roçado Igarapé Açú")
    rec_accepted = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=str(uuid4()),
            member_id=m_hom1.id,
            origin_id=origin_hom1.id,
            product_id=p_castanha.id,
            unit="kg",
            measurement_mode="DIRECT",
            occurred_on=today,
            measured_quantity=D("50.000"),
            notes="Entrega conferida pelo gestor",
        )
    )
    rec_accepted = svcs.receiving_service.confirm(
        ReceivingDecisionDTO(
            receipt_id=rec_accepted.id,
            command_id=str(uuid4()),
            expected_version=rec_accepted.version,
            accepted_quantity=D("50.000"),
            reason="Qualidade aprovada",
        )
    )
    rec_pending_admin = svcs.receiving_service.submit_proposal(
        ReceivingProposalDTO(
            command_id=str(uuid4()),
            receipt_id=str(uuid4()),
            member_id=m_hom1.id,
            origin_id=origin_hom1.id,
            product_id=p_acai.id,
            unit="kg",
            measurement_mode="DIRECT",
            occurred_on=today,
            measured_quantity=D("25.000"),
            notes="Aguardando conferência sede",
        )
    )

    # Autorização parcial de custódia (15 kg de 50 kg -> sobram 35 kg em custódia para alerta) + Fixação de preço
    custody_auth = svcs.custody_authorization_service.authorize_release(
        CustodyAuthorizationCreateDTO(
            command_id=str(uuid4()),
            member_id=m_hom1.id,
            product_id=p_castanha.id,
            quantity=D("15.000"),
            unit="kg",
            authorization_date=today,
            document_reference="TERMO-CUST-01/2026",
            receiving_id=rec_accepted.id,
        )
    )
    svcs.price_fixation_service.create_fixation(
        PriceFixationCreateDTO(
            command_id=str(uuid4()),
            member_id=m_hom1.id,
            product_id=p_castanha.id,
            custody_authorization_id=custody_auth.id,
            receiving_id=rec_accepted.id,
            fixation_date=today,
            fixed_quantity=D("15.000"),
            unit="kg",
            unit_price=D("15.00"),
            reference_document="FIX-01/2026",
            create_payable_title=True,
        )
    )

    # 6. Compradores + Reserva de estoque vencendo em 3 dias + Vendas (paga, pendente antiga, parcial, cancelada)
    buyer_pnae = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Prefeitura de Santarém (PNAE)", buyer_type=BuyerType.PUBLICO)
    )
    buyer_mercado = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Mercado Ver-o-Peso Ltda", buyer_type=BuyerType.MERCADO)
    )
    reservation = svcs.stock_reservation_service.create_reservation(
        StockReservationCreateDTO(
            command_id=str(uuid4()),
            product_id=p_acai.id,
            quantity=D("10.000"),
            unit="kg",
            reference_type="CONTRATO",
            buyer_id=buyer_pnae.id,
            expires_on=today + timedelta(days=3),
            notes="Reserva PNAE",
        )
    )

    sale_paid = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer_pnae.id,
            sale_date=today,
            items=[SaleItemCreateDTO(product_id=p_acai.id, quantity=D("20.000"), unit="kg", unit_price=D("15.00"))],
            payment_status=PaymentStatus.PENDING,
        )
    )
    svcs.sale_service.register_sale_payment(
        sale_paid.id,
        payment_date=today,
        payment_method=PaymentMethod.TRANSFERENCIA,
        record_in_finance=True,
        received_amount=D("300.00"),
    )

    sale_overdue = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer_mercado.id,
            sale_date=today - timedelta(days=35),
            items=[SaleItemCreateDTO(product_id=p_castanha.id, quantity=D("10.000"), unit="kg", unit_price=D("22.00"))],
            payment_status=PaymentStatus.PENDING,
        )
    )
    sale_partial = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer_mercado.id,
            sale_date=today,
            items=[SaleItemCreateDTO(product_id=p_acai.id, quantity=D("10.000"), unit="kg", unit_price=D("16.00"))],
            payment_status=PaymentStatus.PENDING,
        )
    )
    svcs.sale_service.register_sale_payment(
        sale_partial.id,
        payment_date=today,
        payment_method=PaymentMethod.PIX,
        record_in_finance=True,
        received_amount=D("60.00"),
    )
    sale_cancelled = svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer_pnae.id,
            sale_date=today,
            items=[SaleItemCreateDTO(product_id=p_castanha.id, quantity=D("5.000"), unit="kg", unit_price=D("20.00"))],
            payment_status=PaymentStatus.PENDING,
        )
    )
    svcs.sale_service.cancel_sale(sale_cancelled.id)

    # 7. Política de contribuição (5%), Operação Mediada e Venda Particular (R$ 777,77) + Título/Baixa/Documento particular
    svcs.contribution_service.create_policy(
        ContributionPolicyCreateDTO(
            name="Contribuição Assembleia 2026",
            applicable_modality="ALL",
            rate_percent=D("5.00"),
            effective_from=date(today.year, 1, 1),
            reference_document="Ata AGO 01/2026",
        )
    )
    mediated_op = svcs.commercial_operation_service.record_operation(
        CommercialOperationCreateDTO(
            command_id=str(uuid4()),
            modality=CommercialModality.MEDIATED_DIRECT,
            operation_date=today,
            member_id=m_hom1.id,
            buyer_id=buyer_mercado.id,
            buyer_name=buyer_mercado.name,
            product_id=p_acai.id,
            product_name=p_acai.name,
            quantity=D("30.000"),
            unit="kg",
            gross_amount=D("450.00"),
            document_reference="MED-001",
        )
    )
    svcs.contribution_service.assess_contribution(
        command_id=str(uuid4()),
        modality=CommercialModality.MEDIATED_DIRECT,
        operation_type="CommercialOperation",
        operation_id=mediated_op.id,
        operation_date=today,
        base_amount=D("450.00"),
        member_id=m_hom1.id,
    )

    private_op = svcs.commercial_operation_service.record_operation(
        CommercialOperationCreateDTO(
            command_id=str(uuid4()),
            modality=CommercialModality.PRIVATE_MEMBER,
            operation_date=today,
            member_id=m_hom1.id,
            buyer_name=PRIVATE_BUYER_MARKER,
            product_id=p_castanha.id,
            product_name=p_castanha.name,
            quantity=D("11.000"),
            unit="kg",
            gross_amount=D("777.77"),
            document_reference="PRIV-Z9",
            notes="Venda particular direta do cooperado Z9",
        )
    )
    private_assessment = svcs.contribution_service.assess_contribution(
        command_id=str(uuid4()),
        modality=CommercialModality.PRIVATE_MEMBER,
        operation_type="CommercialOperation",
        operation_id=private_op.id,
        operation_date=today,
        base_amount=D("777.77"),
        member_id=m_hom1.id,
        notes="Apuração particular Z9",
    )
    private_title_res = svcs.contribution_service.recognize_assessment(
        private_assessment.id, create_receivable_title=True
    )
    if private_title_res.title_id:
        svcs.title_service.settle_title(
            FinancialTitleSettlementCreateDTO(
                title_id=private_title_res.title_id,
                command_id=str(uuid4()),
                settlement_date=today,
                amount=private_assessment.computed_amount,
                payment_method=PaymentMethod.DINHEIRO,
                record_in_finance=True,
                reason=PRIVATE_TITLE_DESC,
            )
        )

    # 8. Lançamentos financeiros + Títulos vencidos e a vencer + Extrato bancário pendente
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=today,
            description="Receita de Beneficiamento de Açaí",
            amount=D("500.00"),
            transaction_type=TransactionType.ENTRADA,
            member_id=m_hom1.id,
            payment_method=PaymentMethod.PIX,
        )
    )
    svcs.finance_service.record_transaction(
        TransactionCreateDTO(
            transaction_date=today,
            description="Compra de Embalagens para Açaí",
            amount=D("180.00"),
            transaction_type=TransactionType.SAIDA,
            payment_method=PaymentMethod.DINHEIRO,
        )
    )
    svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.RECEIVABLE,
            issue_date=today - timedelta(days=20),
            first_due_date=today - timedelta(days=5),
            total_amount=D("250.00"),
            origin_type=TitleOriginType.MANUAL,
            description="Mensalidade Vencida Parceria",
            member_id=m_rosa.id,
        )
    )
    svcs.title_service.create_title(
        FinancialTitleCreateDTO(
            title_type=TitleType.PAYABLE,
            issue_date=today,
            first_due_date=today + timedelta(days=15),
            total_amount=D("140.00"),
            origin_type=TitleOriginType.SUPPLIER_PURCHASE,
            description="Fornecedor Embalagens a Vencer",
        )
    )
    svcs.bank_reconciliation_service.import_statement(
        f"data;descricao;valor;tipo\n{today:%d/%m/%Y};TED Recebida Açaí;500,00;C\n",
        source_format="CSV",
        source_filename="extrato_j11.csv",
    )

    # 9. Custos diretos e indiretos
    svcs.cost_service.create_cost(
        ProductionCostCreateDTO(
            category=CostCategory.PACKAGING,
            allocation_method=AllocationMethod.DIRECT,
            description="Sacos biodegradáveis para Açaí",
            amount=D("95.00"),
            cost_date=today,
            product_id=p_acai.id,
        )
    )
    svcs.cost_service.create_cost(
        ProductionCostCreateDTO(
            category=CostCategory.INDIRECT,
            allocation_method=AllocationMethod.PROPORTIONAL,
            description="Energia elétrica da sede",
            amount=D("120.00"),
            cost_date=today,
        )
    )

    # 10. Documentos e pendências (institucional + cooperado + vinculado à venda particular)
    svcs.document_service.create_document(
        OperationalDocumentCreateDTO(
            entity_type=DocumentEntityType.COOPERATIVE.value,
            doc_type="Ata de Assembleia",
            title="Ata AGO 2026 Pendente",
            status=DocumentStatus.PENDING.value,
            expires_on=today + timedelta(days=10),
        )
    )
    svcs.document_service.create_document(
        OperationalDocumentCreateDTO(
            entity_type=DocumentEntityType.MEMBER.value,
            entity_id=m_hom1.id,
            doc_type="CAF",
            title="CAF João Batista Igarapé",
            status=DocumentStatus.VALIDATED.value,
            expires_on=today + timedelta(days=120),
        )
    )
    svcs.document_service.create_document(
        OperationalDocumentCreateDTO(
            entity_type=DocumentEntityType.COMMERCIAL_OPERATION.value,
            entity_id=private_op.id,
            doc_type="Recibo",
            title=PRIVATE_DOC_TITLE,
            status=DocumentStatus.PENDING.value,
            expires_on=today + timedelta(days=5),
        )
    )

    # 11. Contrato ativo vencendo em 10 dias + Logística (ponto + coleta em 3 dias) + Laudo de qualidade
    contract = svcs.contract_supply_service.create_contract(
        CommercialContractCreateDTO(
            buyer_id=buyer_pnae.id,
            title="Chamada PNAE 2026",
            contract_code="PNAE-2026-01",
            start_date=month_start,
            end_date=today + timedelta(days=10),
            items=[
                ContractItemCreateDTO(
                    product_id=p_acai.id,
                    committed_quantity=D("100.000"),
                    unit="kg",
                    agreed_unit_price=D("15.00"),
                )
            ],
        )
    )
    point = svcs.logistics_service.create_collection_point(
        CollectionPointCreateDTO(
            name="Porto Igarapé Açú",
            community="Igarapé Açú",
            responsible_member_id=m_hom1.id,
            contact_info="93991112233",
        )
    )
    schedule = svcs.logistics_service.create_schedule(
        CollectionScheduleCreateDTO(
            collection_point_id=point.id,
            scheduled_date=today + timedelta(days=3),
            planned_quantity=D("40.000"),
            unit="kg",
            product_id=p_acai.id,
            contract_id=contract.id,
        )
    )
    svcs.quality_inspection_service.record_inspection(
        QualityInspectionCreateDTO(
            product_id=p_acai.id,
            inspection_date=today,
            verdict=QualityVerdict.APPROVED.value,
            lot_code="LOTE-Q1",
            grade_or_class="Tipo A",
            moisture_pct=D("11.50"),
            impurity_pct=D("0.50"),
        )
    )

    svcs.auth_service.logout()
    return {
        "svcs": svcs,
        "creds": creds,
        "users": users_by_role,
        "members": {"hom1": m_hom1, "hom2": m_hom2, "rosa": m_rosa, "inativo": m_inativo},
        "products": {"acai": p_acai, "castanha": p_castanha, "andiroba": p_andiroba, "inativo": p_inativo},
        "buyers": {"pnae": buyer_pnae, "mercado": buyer_mercado},
        "sales": {"paid": sale_paid, "overdue": sale_overdue, "partial": sale_partial, "cancelled": sale_cancelled},
        "receivings": {"accepted": rec_accepted, "pending_admin": rec_pending_admin},
        "mediated_op": mediated_op,
        "private_op": private_op,
        "reservation": reservation,
        "contract": contract,
        "schedule": schedule,
        "today": today,
    }


def _visible_sidebar_keys(window: MainWindow) -> set[str]:
    return {key for key, btn in window.sidebar.buttons.items() if not btn.isHidden()}


# ============================================================================
# GRUPO 1 — CAMINHOS FELIZES DAS OPERAÇÕES AUTORIZADAS
# ============================================================================


def test_j11_caminho_feliz_consulta_navegacao_15_etapas_e_resolucoes(db_session, tmp_path, monkeypatch):
    """Percorre as 15 etapas do perfil CONSULTA (Francisco Silva) na MainWindow real + 1366x768 e 1280x720."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]
    boxes = _make_boxes_capture(monkeypatch, question_reply=QMessageBox.StandardButton.Yes)

    # Captura HTML dos PDFs mantendo a escrita real do PDF em disco
    rendered_htmls: list[tuple[str, str]] = []
    orig_render = svcs.report_service.render_html_to_pdf

    def _capture_render(html_content: str, output_path):
        rendered_htmls.append((Path(output_path).name, html_content))
        return orig_render(html_content, output_path)

    monkeypatch.setattr(svcs.report_service, "render_html_to_pdf", _capture_render)

    cons_u, _, cons_pwd = data["creds"][UserRole.CONSULTA]
    user = _real_login_via_dialog(svcs.auth_service, cons_u, cons_pwd)

    window = MainWindow(services=svcs)
    try:
        # 1. Login e abertura inicial em 1366x768
        window.resize(1366, 768)
        window.show()
        window.set_authenticated_operator(user)
        app.processEvents()

        assert window.sidebar.lbl_user_name.text() == "Francisco"
        assert window.sidebar.lbl_user_role.text() == "Consulta / Fiscal"
        assert window.header.btn_coop_settings.isHidden()

        expected_consulta_menus = {
            "dashboard", "management", "planning", "members", "production",
            "inventory", "sales", "finance", "costs", "economic", "reports", "audit",
        }
        assert _visible_sidebar_keys(window) == expected_consulta_menus

        # Contagem inicial de registros de negócio para comprovar ausência de mutações indevidas
        before_counts = {
            "members": len(svcs.member_service.list_members(include_inactive=True)),
            "sales": len(svcs.sale_service.list_sales(include_cancelled=True)),
            "txs": len(svcs.finance_service.list_transactions()),
            "costs": len(svcs.cost_service.list_costs()),
            "docs": len(svcs.document_service.list_documents()),
        }

        # 2. Painel Inicial
        assert window.stack.currentWidget() is window.view_dashboard
        assert not window.view_dashboard.btn_quick_member.isEnabled()
        assert not window.view_dashboard.btn_quick_tx.isEnabled()
        assert window.view_dashboard.btn_quick_backup.isHidden()
        assert window.view_dashboard.tx_table.rowCount() >= 2
        assert window.view_dashboard.mem_table.rowCount() >= 3

        # 3. Análise Gerencial
        window.sidebar.buttons["management"].click()
        app.processEvents()
        assert window.stack.currentWidget() is window.view_management
        assert window.view_management.months.rowCount() >= 1
        assert window.view_management.details.rowCount() >= 2
        assert window.view_management.export_button.isEnabled()

        # 4. Planejamento
        window.sidebar.buttons["planning"].click()
        app.processEvents()
        assert window.stack.currentWidget() is window.view_planning
        window.view_planning.calculate.click()
        assert window.view_planning.results.rowCount() == 7
        assert window.view_planning.export_button.isEnabled()

        # 5. Cooperados (busca sem acento, homônimos, ações de escrita desabilitadas, conta individual sem particular)
        window.sidebar.buttons["members"].click()
        app.processEvents()
        mv = window.view_members
        assert not mv.btn_new.isEnabled()
        assert "permissão" in mv.btn_new.toolTip().lower()
        mv.search_input.setText("igarape acu")
        mv._execute_search_now()
        assert mv.table.rowCount() >= 1
        mv.search_input.clear()
        mv._execute_search_now()
        mv.table.selectRow(0)
        assert not mv.btn_edit.isEnabled()
        assert not mv.btn_toggle_active.isEnabled()
        assert mv.btn_member_account.isEnabled()

        # 6. Produção (leitura + catálogo em modo somente leitura)
        window.sidebar.buttons["production"].click()
        app.processEvents()
        assert not window.view_production.btn_new.isEnabled()
        assert window.view_production.table.rowCount() >= 2

        # 7. Estoque (Posição, Entradas e saídas, Custódia, Reservas)
        window.sidebar.buttons["inventory"].click()
        app.processEvents()
        iv = window.view_inventory
        open_every_tab(iv)
        assert not iv.btn_new_adjustment.isEnabled()
        assert not iv.btn_physical_count.isEnabled()
        assert iv.table_balances.rowCount() >= 3
        assert iv.custody_panel is not None and not iv.custody_panel.btn_new_auth.isEnabled()
        assert iv.reservations_panel is not None and not iv.reservations_panel.btn_new_res.isEnabled()

        # 8. Vendas (Vendas da Cooperativa, Mediação sem particulares, Contratos)
        window.sidebar.buttons["sales"].click()
        app.processEvents()
        sv = window.view_sales
        open_every_tab(sv)
        assert not sv.btn_new_sale.isEnabled()
        assert not sv.btn_buyers.isEnabled()
        sv.period_combo.setCurrentIndex(1)  # uma das vendas do mundo de teste é de 35 dias atrás
        assert sv.table.rowCount() == 4
        sv.table.selectRow(0)
        assert not sv.btn_register_payment.isEnabled()
        assert not sv.btn_cancel_sale.isEnabled()
        assert sv.commercial_panel is not None
        assert sv.commercial_panel.include_private_check.isHidden()
        assert sv.commercial_panel.table.rowCount() == 1
        assert sv.contracts_panel is not None
        assert not sv.contracts_panel.btn_new_contract.isEnabled()
        assert not sv.contracts_panel.btn_new_offer.isEnabled()
        assert sv.contracts_panel.table_contracts.rowCount() == 1

        # 9. Financeiro (Fluxo de Caixa, Títulos, Contribuição, Conciliação)
        window.sidebar.buttons["finance"].click()
        app.processEvents()
        fv = window.view_finance
        open_every_tab(fv)
        assert not fv.btn_new_tx.isEnabled()
        assert fv.table.rowCount() >= 2
        assert fv.titles_panel is not None and not fv.titles_panel.btn_new_title.isEnabled()
        assert fv.contribution_panel is not None and not fv.contribution_panel.btn_new_policy.isEnabled()
        assert fv.bank_reconciliation_panel is not None and not fv.bank_reconciliation_panel.btn_import.isEnabled()

        # 10. Custos de Produção
        window.sidebar.buttons["costs"].click()
        app.processEvents()
        assert not window.view_costs.btn_new.isEnabled()
        assert window.view_costs.table.rowCount() == 2
        window.view_costs.table.selectRow(0)
        assert not window.view_costs.btn_edit.isEnabled()

        # 11. Indicadores Econômicos
        window.sidebar.buttons["economic"].click()
        app.processEvents()
        assert window.view_economic.table.rowCount() >= 2

        # 12. Relatórios e exportações autorizadas (PDF + XLSX + LGPD, conferindo arquivos reais)
        window.sidebar.buttons["reports"].click()
        app.processEvents()
        rv = window.view_reports
        assert rv.btn_financial_pdf.isEnabled()
        assert rv.btn_financial_xlsx.isEnabled()
        assert rv.btn_research_xlsx.isEnabled()

        out_fin_pdf = tmp_path / "consulta_fin.pdf"
        out_fin_xlsx = tmp_path / "consulta_fin.xlsx"
        out_lgpd_csv = tmp_path / "consulta_lgpd.csv"

        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out_fin_pdf), "PDF"))
        )
        rv.btn_financial_pdf.click()
        assert out_fin_pdf.exists() and out_fin_pdf.read_bytes().startswith(b"%PDF")

        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out_fin_xlsx), "XLSX"))
        )
        rv.btn_financial_xlsx.click()
        assert out_fin_xlsx.exists()
        wb = openpyxl.load_workbook(out_fin_xlsx, data_only=True)
        try:
            xlsx_dump = " ".join(str(v) for row in wb.active.iter_rows(values_only=True) for v in row if v is not None)
            assert PRIVATE_BUYER_MARKER not in xlsx_dump
            assert PRIVATE_TITLE_DESC not in xlsx_dump
        finally:
            wb.close()

        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out_lgpd_csv), "CSV"))
        )
        rv.btn_research_csv.click()
        assert out_lgpd_csv.exists()
        with open(out_lgpd_csv, encoding="utf-8-sig", newline="") as fp:
            csv_rows = list(csv.reader(fp, delimiter=";"))
        assert len(csv_rows) >= 2
        csv_text = " ".join(" ".join(r) for r in csv_rows)
        assert "João Batista" not in csv_text
        assert PRIVATE_BUYER_MARKER not in csv_text

        # 13. Documentos e pendências (aba 1 de Relatórios)
        assert rv.tabs is not None and rv.documents_panel is not None
        rv.tabs.setCurrentIndex(1)
        app.processEvents()
        dp = rv.documents_panel
        assert not dp.btn_new.isEnabled()
        assert dp.table.rowCount() == 2  # exclui o documento vinculado à venda particular
        doc_titles = [dp.table.item(r, 2).text() for r in range(dp.table.rowCount())]
        assert PRIVATE_DOC_TITLE not in doc_titles

        # 14. Trilha de Auditoria (leitura permitida, exportação bloqueada, particular mascarado)
        window.sidebar.buttons["audit"].click()
        app.processEvents()
        av = window.view_audit
        assert av.table.rowCount() >= 10
        assert not av.btn_export_csv.isEnabled()
        assert not av.btn_export_xlsx.isEnabled()
        assert "exportar" in av.btn_export_csv.toolTip().lower()

        # Também testa resolução 1280x720 sem erros
        window.resize(1280, 720)
        app.processEvents()
        assert window.width() == 1280 and window.height() == 720

        # Confere ausência de mutações indevidas nos dados de negócio
        assert len(svcs.member_service.list_members(include_inactive=True)) == before_counts["members"]
        assert len(svcs.sale_service.list_sales(include_cancelled=True)) == before_counts["sales"]
        assert len(svcs.finance_service.list_transactions()) == before_counts["txs"]
        assert len(svcs.cost_service.list_costs()) == before_counts["costs"]
        assert len(svcs.document_service.list_documents()) == before_counts["docs"]
        assert not boxes["critical"], f"Erros críticos inesperados para CONSULTA: {boxes['critical']}"

        # 15. Encerramento da sessão (cancelando login subsequente para fechar limpo)
        monkeypatch.setattr(LoginDialog, "exec", lambda _self: int(QDialog.DialogCode.Rejected))
        window._handle_logout()
        assert not SessionContext.is_authenticated()
    finally:
        _cleanup_widget(window)


def test_j11_caminho_feliz_tecnico_financeiro_gestor_e_admin(db_session, tmp_path, monkeypatch):
    """Valida menus, tela inicial e permissões autorizadas para TECNICO, FINANCEIRO, GESTOR e ADMINISTRADOR."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]
    boxes = _make_boxes_capture(monkeypatch)

    window = MainWindow(services=svcs)
    try:
        window.resize(1366, 768)
        window.show()

        # --- TECNICO (Ana Conceição) ---
        tec_u, _, tec_pwd = data["creds"][UserRole.TECNICO]
        tec = _real_login_via_dialog(svcs.auth_service, tec_u, tec_pwd)
        window.set_authenticated_operator(tec)
        app.processEvents()
        assert _visible_sidebar_keys(window) == {"members", "production", "receiving", "inventory"}
        assert window.stack.currentWidget() is window.view_production
        assert window.view_production.btn_new.isEnabled()

        # Técnico cadastra cooperado e registra entrega em Recebimentos
        window.sidebar.buttons["members"].click()
        app.processEvents()
        assert window.view_members.btn_new.isEnabled()
        new_m = svcs.member_service.create_member(MemberCreateDTO(name="Cooperado Campo Ana", community="Açaí-Mirim"))
        orig_ana = svcs.receiving_service.create_origin(new_m.id, "Roçado Ana")
        rec_ana = svcs.receiving_service.submit_proposal(
            ReceivingProposalDTO(
                command_id=str(uuid4()),
                receipt_id=str(uuid4()),
                member_id=new_m.id,
                origin_id=orig_ana.id,
                product_id=data["products"]["acai"].id,
                unit="kg",
                measurement_mode="DIRECT",
                occurred_on=data["today"],
                measured_quantity=D("18.000"),
            )
        )
        window.sidebar.buttons["receiving"].click()
        app.processEvents()
        rv_rec = window.view_receiving
        assert rv_rec.register.isEnabled()
        assert rv_rec.table.rowCount() == 1
        rv_rec.table.selectRow(0)
        assert not rv_rec.confirm.isEnabled()
        assert not rv_rec.reject.isEnabled()
        assert not rv_rec.reverse.isEnabled()
        assert "perfil" in rv_rec.confirm.toolTip().lower()
        assert rec_ana.id in rv_rec.table.item(0, 0).toolTip()

        # --- FINANCEIRO (José Santos) ---
        fin_u, _, fin_pwd = data["creds"][UserRole.FINANCEIRO]
        fin = _real_login_via_dialog(svcs.auth_service, fin_u, fin_pwd)
        window.set_authenticated_operator(fin)
        app.processEvents()
        assert _visible_sidebar_keys(window) == {
            "dashboard", "management", "planning", "members", "production",
            "finance", "sales", "inventory", "costs", "economic", "reports",
        }
        assert window.stack.currentWidget() is window.view_dashboard
        assert not window.view_dashboard.btn_quick_member.isEnabled()
        assert window.view_dashboard.btn_quick_tx.isEnabled()

        window.sidebar.buttons["finance"].click()
        app.processEvents()
        assert window.view_finance.btn_new_tx.isEnabled()
        open_every_tab(window.view_finance)
        assert window.view_finance.titles_panel.btn_new_title.isEnabled()
        assert window.view_finance.bank_reconciliation_panel.btn_import.isEnabled()

        window.sidebar.buttons["sales"].click()
        app.processEvents()
        assert window.view_sales.btn_new_sale.isEnabled()
        open_every_tab(window.view_sales)
        assert window.view_sales.commercial_panel.include_private_check.isHidden()

        window.sidebar.buttons["members"].click()
        app.processEvents()
        assert not window.view_members.btn_new.isEnabled()

        window.sidebar.buttons["production"].click()
        app.processEvents()
        assert not window.view_production.btn_new.isEnabled()

        # --- GESTOR (Maria Oliveira) ---
        ges_u, _, ges_pwd = data["creds"][UserRole.GESTOR]
        ges = _real_login_via_dialog(svcs.auth_service, ges_u, ges_pwd)
        window.set_authenticated_operator(ges)
        app.processEvents()
        assert _visible_sidebar_keys(window) == {
            "dashboard", "management", "planning", "members", "production", "receiving",
            "finance", "sales", "inventory", "costs", "economic", "reports", "sync", "audit",
        }
        assert window.header.btn_coop_settings.isHidden()

        window.sidebar.buttons["sales"].click()
        app.processEvents()
        open_every_tab(window.view_sales)
        cp = window.view_sales.commercial_panel
        assert not cp.include_private_check.isHidden()
        cp.include_private_check.setChecked(True)
        assert cp.table.rowCount() == 2

        window.sidebar.buttons["audit"].click()
        app.processEvents()
        assert window.view_audit.btn_export_csv.isEnabled()
        assert window.view_audit.btn_export_xlsx.isEnabled()

        window.sidebar.buttons["sync"].click()
        app.processEvents()
        # Gestor não tem SYNC_MANAGE_DEVICE -> ativação/adesão ficam desabilitadas/ocultas com motivo
        assert not window.view_sync.btn_activate_v09.isEnabled()
        assert not window.view_sync.btn_join.isEnabled()

        # --- ADMINISTRADOR (Carlos Almeida) ---
        adm_u, _, adm_pwd = data["creds"][UserRole.ADMINISTRADOR]
        adm = _real_login_via_dialog(svcs.auth_service, adm_u, adm_pwd)
        window.set_authenticated_operator(adm)
        app.processEvents()
        assert len(_visible_sidebar_keys(window)) == 16
        assert not window.header.btn_coop_settings.isHidden()
        window.sidebar.buttons["users"].click()
        app.processEvents()
        assert window.view_users.table.rowCount() == 5
        window.sidebar.buttons["backup"].click()
        app.processEvents()
        assert window.view_backup.btn_create_local.isEnabled()
        assert not boxes["critical"]
    finally:
        _cleanup_widget(window)


# ============================================================================
# GRUPO 2 — PRIVACIDADE, RBAC DE SERVIÇOS, ATALHOS E 8 TROCAS DE SESSÃO
# ============================================================================


def test_j11_privacidade_vendas_particulares_todos_os_canais(db_session, tmp_path, monkeypatch):
    """Confere PRIVATE_MEMBER_READ em telas, PDFs, CSV, XLSX, análise gerencial e auditoria."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]
    hom1 = data["members"]["hom1"]

    rendered_htmls: dict[str, str] = {}
    orig_render = svcs.report_service.render_html_to_pdf

    def _capture_render(html_content: str, output_path):
        rendered_htmls[Path(output_path).name] = html_content
        return orig_render(html_content, output_path)

    monkeypatch.setattr(svcs.report_service, "render_html_to_pdf", _capture_render)

    # Adiciona uma segunda venda particular (R$ 222,23) para validar a agregação anônima do Inc 160 (777,77 + 222,23 = 1.000,00)
    adm_u, _, adm_pwd = data["creds"][UserRole.ADMINISTRADOR]
    _real_login_via_dialog(svcs.auth_service, adm_u, adm_pwd)
    private_op_2 = svcs.commercial_operation_service.record_operation(
        CommercialOperationCreateDTO(
            command_id=str(uuid4()),
            modality=CommercialModality.PRIVATE_MEMBER,
            operation_date=data["today"],
            member_id=data["members"]["rosa"].id,
            buyer_name="Comprador Particular Sigiloso Z8",
            product_id=data["products"]["acai"].id,
            product_name=data["products"]["acai"].name,
            quantity=D("9.000"),
            unit="kg",
            gross_amount=D("222.23"),
            document_reference="PRIV-Z8",
        )
    )
    svcs.contribution_service.assess_contribution(
        command_id=str(uuid4()),
        modality=CommercialModality.PRIVATE_MEMBER,
        operation_type="CommercialOperation",
        operation_id=private_op_2.id,
        operation_date=data["today"],
        base_amount=D("222.23"),
        member_id=data["members"]["rosa"].id,
    )
    svcs.auth_service.logout()

    for role in (UserRole.CONSULTA, UserRole.FINANCEIRO):
        uname, _, pwd = data["creds"][role]
        _real_login_via_dialog(svcs.auth_service, uname, pwd)
        tag = role.value.lower()

        # 1. Operações comerciais e conta do cooperado
        ops = svcs.commercial_operation_service.list_operations(member_id=hom1.id)
        assert all(op.modality != CommercialModality.PRIVATE_MEMBER for op in ops)
        with pytest.raises(PermissionDeniedError):
            svcs.commercial_operation_service.list_operations(member_id=hom1.id, include_private=True)
        with pytest.raises(PermissionDeniedError):
            svcs.member_account_service.get_member_account_statement(hom1.id, include_private=True)

        acct = svcs.member_account_service.get_member_account_statement(hom1.id, include_private=False)
        assert all(op.buyer_name != PRIVATE_BUYER_MARKER for op in acct.commercial_operations)
        assert all(c.modality != CommercialModality.PRIVATE_MEMBER for c in acct.contributions)

        # 2. Títulos, Contribuições, Financeiro (mascarado) e Documentos
        titles = svcs.title_service.list_titles()
        assert all(PRIVATE_TITLE_DESC not in t.description for t in titles)
        assessments = svcs.contribution_service.list_assessments()
        assert all(a.modality != CommercialModality.PRIVATE_MEMBER for a in assessments)
        txs = svcs.finance_service.list_transactions()
        assert all(PRIVATE_TITLE_DESC not in (t.description or "") for t in txs)
        assert all(PRIVATE_BUYER_MARKER not in (t.description or "") for t in txs)
        docs = svcs.document_service.list_documents()
        assert all(d.title != PRIVATE_DOC_TITLE for d in docs)

        # 3. Painel Inicial, Indicadores Econômicos e Análise Gerencial + XLSX
        dash_summary = svcs.dashboard_service.get_metrics()
        dash_txs = " ".join((t.description or "") for t in dash_summary.recent_transactions)
        assert PRIVATE_BUYER_MARKER not in dash_txs
        assert PRIVATE_TITLE_DESC not in dash_txs

        econ_ind = svcs.economic_service.get_all_products_indicators(
            date(data["today"].year, 1, 1), data["today"]
        )
        for prod_ind in econ_ind:
            assert prod_ind.revenue != D("777.77")

        mgmt = svcs.management_service.analyze(date(data["today"].year, 1, 1), data["today"])
        assert all(PRIVATE_TITLE_DESC not in e.description for e in mgmt.entries)
        mgmt_xlsx = tmp_path / f"mgmt_{tag}.xlsx"
        svcs.management_service.export(date(data["today"].year, 1, 1), data["today"], mgmt_xlsx)
        fin_xlsx = tmp_path / f"fin_{tag}.xlsx"
        svcs.report_service.export_financial_xlsx(None, None, fin_xlsx)
        econ_xlsx = tmp_path / f"econ_{tag}.xlsx"
        svcs.report_service.export_economic_indicators_xlsx(
            date(data["today"].year, 1, 1), data["today"], econ_xlsx
        )
        for xlsx_path in (mgmt_xlsx, fin_xlsx, econ_xlsx):
            wb_m = openpyxl.load_workbook(xlsx_path, data_only=True)
            try:
                dump_m = " ".join(
                    str(v)
                    for ws in wb_m.worksheets
                    for row in ws.iter_rows(values_only=True)
                    for v in row
                    if v is not None
                )
                assert PRIVATE_BUYER_MARKER not in dump_m
                assert PRIVATE_AMOUNT_RAW not in dump_m
                assert PRIVATE_TITLE_DESC not in dump_m
            finally:
                wb_m.close()

        # 4. PDFs reais: Extrato Individual, Financeiro, Prestação de Contas, Boletim Econômico
        ext_pdf = tmp_path / f"extrato_{tag}.pdf"
        fin_pdf = tmp_path / f"fin_{tag}.pdf"
        contrib_pdf = tmp_path / f"contrib_{tag}.pdf"
        econ_pdf = tmp_path / f"econ_{tag}.pdf"
        svcs.report_service.generate_member_statement_pdf(hom1.id, None, None, ext_pdf)
        svcs.report_service.generate_financial_statement_pdf(None, None, fin_pdf)
        svcs.report_service.generate_contribution_accountability_pdf(
            date(data["today"].year, 1, 1), data["today"], contrib_pdf, contribution_service=svcs.contribution_service
        )
        svcs.report_service.generate_economic_indicators_pdf(
            date(data["today"].year, 1, 1), data["today"], econ_pdf
        )
        for fname in (ext_pdf.name, fin_pdf.name, contrib_pdf.name, econ_pdf.name):
            html_out = rendered_htmls[fname]
            assert PRIVATE_BUYER_MARKER not in html_out
            assert "Comprador Particular Sigiloso Z8" not in html_out
            assert PRIVATE_AMOUNT_STR not in html_out
            assert "222,23" not in html_out
            assert PRIVATE_AMOUNT_RAW not in html_out
            assert PRIVATE_TITLE_DESC not in html_out
            assert "PRIV-Z9" not in html_out
        # Prestação de contas preserva apenas a linha agregada anônima do Inc 160 (777,77 + 222,23 = 1.000,00)
        contrib_html = rendered_htmls[contrib_pdf.name]
        assert "Vendas particulares (total, sem detalhe)" in contrib_html
        assert "1.000,00" in contrib_html
        assert "João Batista" not in contrib_html
        assert "Rosa Maria" not in contrib_html

        # 5. Auditoria mascarada para CONSULTA (detalhes, seção recolhível e cópia)
        if role == UserRole.CONSULTA:
            logs = svcs.audit_service.query_logs()
            priv_logs = [lg for lg in logs if lg.entity_id == data["private_op"].id]
            assert priv_logs
            dlg = AuditDetailsDialog(log=priv_logs[0])
            try:
                dlg.show()
                dlg.btn_toggle_technical.click()
                dlg.btn_copy_details.click()
                app.processEvents()
                copied = QApplication.clipboard().text()
                for text in (dlg.text_summary.toPlainText(), dlg.text_details.toPlainText(), copied):
                    assert PRIVATE_BUYER_MARKER not in text
                    assert PRIVATE_AMOUNT_RAW not in text
                    assert "Ocultos:" in text
            finally:
                _cleanup_widget(dlg)

        svcs.auth_service.logout()

    # GESTOR (com PRIVATE_MEMBER_READ) consegue ver vendas particulares quando solicita
    ges_u, _, ges_pwd = data["creds"][UserRole.GESTOR]
    _real_login_via_dialog(svcs.auth_service, ges_u, ges_pwd)
    ops_ges = svcs.commercial_operation_service.list_operations(member_id=hom1.id, include_private=True)
    assert any(op.buyer_name == PRIVATE_BUYER_MARKER for op in ops_ges)
    svcs.auth_service.logout()


def test_j11_desvios_rbac_servicos_atalhos_teclado_e_duplo_clique(db_session, tmp_path, monkeypatch):
    """Verifica negação nos serviços e comportamento seguro de Ctrl+N, F5, Ctrl+B, Esc e duplo clique."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]
    _make_boxes_capture(monkeypatch)

    # 1. Conferência da matriz ROLE_PERMISSIONS esperada
    assert Permission.REPORT_EXPORT in ROLE_PERMISSIONS[UserRole.CONSULTA]
    assert Permission.AUDIT_READ in ROLE_PERMISSIONS[UserRole.CONSULTA]
    assert Permission.AUDIT_EXPORT not in ROLE_PERMISSIONS[UserRole.CONSULTA]
    assert Permission.PRIVATE_MEMBER_READ not in ROLE_PERMISSIONS[UserRole.FINANCEIRO]
    assert Permission.RECEIVING_DECIDE not in ROLE_PERMISSIONS[UserRole.TECNICO]
    assert Permission.SYNC_MANAGE_DEVICE not in ROLE_PERMISSIONS[UserRole.GESTOR]

    # 2. Serviços negam ações proibidas para CONSULTA, TECNICO, FINANCEIRO e GESTOR
    cons_u, _, cons_pwd = data["creds"][UserRole.CONSULTA]
    cons = _real_login_via_dialog(svcs.auth_service, cons_u, cons_pwd)
    with pytest.raises(PermissionDeniedError):
        svcs.member_service.create_member(MemberCreateDTO(name="Bloqueado"))
    with pytest.raises(PermissionDeniedError):
        svcs.finance_service.record_transaction(
            TransactionCreateDTO(
                transaction_date=data["today"],
                description="Bloqueado",
                amount=D("10.00"),
                transaction_type=TransactionType.ENTRADA,
            )
        )
    with pytest.raises(PermissionDeniedError):
        svcs.audit_service.export_audit_csv(file_path=tmp_path / "neg.csv")
    with pytest.raises(PermissionDeniedError):
        svcs.backup_service.create_backup()

    # 3. Atalhos na MainWindow real para CONSULTA: Ctrl+N não abre nenhum diálogo de criação
    opened_dialogs: list[str] = []
    monkeypatch.setattr(QDialog, "exec", lambda self_d: opened_dialogs.append(type(self_d).__name__) or 0)

    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(cons)
        app.processEvents()

        for nav_key in ("members", "production", "finance", "sales", "inventory", "costs"):
            window.sidebar.buttons[nav_key].click()
            app.processEvents()
            window._trigger_new_in_active_view()  # Ctrl+N
            window._refresh_active_view()  # F5
            app.processEvents()
        assert not opened_dialogs, f"Ctrl+N abriu diálogos para CONSULTA: {opened_dialogs}"

        # Duplo clique em Cooperados e Custos não abre edição para CONSULTA
        window.sidebar.buttons["members"].click()
        window.view_members.table.selectRow(0)
        window.view_members.open_edit_member_dialog()
        window.sidebar.buttons["costs"].click()
        window.view_costs.table.selectRow(0)
        window.view_costs._edit_selected_cost()
        assert not opened_dialogs

        # Ctrl+B recolhe e reabre a barra lateral
        assert window.toggle_sidebar() is True
        assert window.sidebar.is_collapsed is True
        assert not window.header.compact_logo.isHidden()
        assert window.toggle_sidebar() is False
        assert window.sidebar.is_collapsed is False

        # Esc cancela LoginDialog e Enter no campo de senha submete com segurança; Tab/Shift+Tab navega o foco
        dlg = LoginDialog(auth_service=svcs.auth_service)
        try:
            dlg.show()
            dlg.input_username.setFocus()
            app.processEvents()
            assert dlg.focusNextPrevChild(True) is True
            assert dlg.focusNextPrevChild(False) is True
            esc = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(dlg, esc)
            app.processEvents()
            assert dlg.result() == int(QDialog.DialogCode.Rejected)
        finally:
            _cleanup_widget(dlg)

        # Serviços negam ações proibidas para TECNICO, FINANCEIRO e GESTOR
        tec_u, _, tec_pwd = data["creds"][UserRole.TECNICO]
        _real_login_via_dialog(svcs.auth_service, tec_u, tec_pwd)
        with pytest.raises(PermissionDeniedError):
            svcs.finance_service.list_transactions()
        with pytest.raises(PermissionDeniedError):
            svcs.sale_service.list_sales()
        with pytest.raises(PermissionDeniedError):
            svcs.audit_service.query_logs()
        with pytest.raises(PermissionDeniedError):
            svcs.receiving_service.confirm(
                ReceivingDecisionDTO(
                    receipt_id=data["receivings"]["pending_admin"].id,
                    command_id=str(uuid4()),
                    expected_version=data["receivings"]["pending_admin"].version,
                    accepted_quantity=D("10.000"),
                    reason="Tentativa indevida",
                )
            )

        fin_u, _, fin_pwd = data["creds"][UserRole.FINANCEIRO]
        _real_login_via_dialog(svcs.auth_service, fin_u, fin_pwd)
        with pytest.raises(PermissionDeniedError):
            svcs.member_service.create_member(MemberCreateDTO(name="Bloqueado Fin"))
        with pytest.raises(PermissionDeniedError):
            svcs.audit_service.query_logs()
        with pytest.raises(PermissionDeniedError):
            svcs.backup_service.create_backup()

        ges_u, _, ges_pwd = data["creds"][UserRole.GESTOR]
        _real_login_via_dialog(svcs.auth_service, ges_u, ges_pwd)
        with pytest.raises(PermissionDeniedError):
            svcs.backup_service.create_backup()
        with pytest.raises(PermissionDeniedError):
            svcs.user_service.list_users()
        with pytest.raises(PermissionDeniedError):
            StorageSecurityService(locations=list).check_data_locations()
    finally:
        _cleanup_widget(window)


def test_j11_trocas_sessao_8_sequencias_fluxo_real_login_logout(db_session, tmp_path, monkeypatch):
    """Executa as 8 sequências obrigatórias de logout e novo login na mesma MainWindow."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]
    creds = data["creds"]

    sequences: list[tuple[UserRole, UserRole]] = [
        (UserRole.ADMINISTRADOR, UserRole.CONSULTA),
        (UserRole.ADMINISTRADOR, UserRole.TECNICO),
        (UserRole.GESTOR, UserRole.FINANCEIRO),
        (UserRole.GESTOR, UserRole.CONSULTA),
        (UserRole.FINANCEIRO, UserRole.TECNICO),
        (UserRole.CONSULTA, UserRole.ADMINISTRADOR),
        (UserRole.TECNICO, UserRole.GESTOR),
    ]
    chain = [UserRole.ADMINISTRADOR, UserRole.CONSULTA, UserRole.TECNICO, UserRole.ADMINISTRADOR]

    expected_initial = {
        UserRole.ADMINISTRADOR: "view_dashboard",
        UserRole.GESTOR: "view_dashboard",
        UserRole.FINANCEIRO: "view_dashboard",
        UserRole.CONSULTA: "view_dashboard",
        UserRole.TECNICO: "view_production",
    }

    adm_u, _, adm_pwd = creds[UserRole.ADMINISTRADOR]
    user0 = _real_login_via_dialog(svcs.auth_service, adm_u, adm_pwd)
    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(user0)
        app.processEvents()

        # Testa as 7 transições par-a-par + cadeia de 4 trocas sucessivas na mesma instância
        transitions = []
        for src_role, dst_role in sequences:
            transitions.append((src_role, dst_role))
        for i in range(len(chain) - 1):
            transitions.append((chain[i], chain[i + 1]))

        for src_role, dst_role in transitions:
            # Garante que estamos autenticados como src_role
            cur = SessionContext.get_current_user()
            if cur.role != src_role:
                u, _, p = creds[src_role]
                _switch_operator_via_real_logout_and_login(monkeypatch, window, u, p)

            # Deixa tela relevante com seleção antes do logout
            if not window.sidebar.buttons["members"].isHidden():
                window.sidebar.buttons["members"].click()
                window.view_members.table.selectRow(0)
            if src_role in (UserRole.ADMINISTRADOR, UserRole.GESTOR):
                window.sidebar.buttons["sales"].click()
                window.view_sales.commercial_panel.include_private_check.setChecked(True)
            app.processEvents()

            dst_u, dst_full, dst_pwd = creds[dst_role]
            _switch_operator_via_real_logout_and_login(monkeypatch, window, dst_u, dst_pwd)

            active = SessionContext.get_current_user()
            assert active.role == dst_role
            assert window.sidebar.lbl_user_name.text() == dst_full.split()[0]
            assert window.stack.currentWidget() is getattr(window, expected_initial[dst_role])
            assert window.header.btn_coop_settings.isHidden() is (dst_role != UserRole.ADMINISTRADOR)

            if dst_role == UserRole.ADMINISTRADOR:
                assert len(_visible_sidebar_keys(window)) == 16
            elif dst_role == UserRole.TECNICO:
                assert _visible_sidebar_keys(window) == {"members", "production", "receiving", "inventory"}
            elif dst_role == UserRole.FINANCEIRO:
                assert "audit" not in _visible_sidebar_keys(window)
                assert "backup" not in _visible_sidebar_keys(window)
                window.sidebar.buttons["sales"].click()
                open_every_tab(window.view_sales)
                assert window.view_sales.commercial_panel.include_private_check.isHidden()
                assert window.view_sales.commercial_panel.include_private_check.isChecked() is False
            elif dst_role == UserRole.CONSULTA:
                assert not window.view_dashboard.btn_quick_member.isEnabled()
                assert not window.view_dashboard.btn_quick_tx.isEnabled()
    finally:
        _cleanup_widget(window)


# ============================================================================
# GRUPO 3 — TESTES VERMELHOS REPRODUZINDO OS ATRITOS ENCONTRADOS (J11-01..J11-09)
# ============================================================================


def test_j11_01_tecnico_nao_deve_ver_dados_financeiros_na_conta_individual(db_session, tmp_path, monkeypatch):
    """J11-01 (PRIVACIDADE/PERMISSÃO): TECNICO sem FINANCE_READ/SALES_READ não deve ver títulos e vendas na Conta Individual."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]
    tec_u, _, tec_pwd = data["creds"][UserRole.TECNICO]
    tec = _real_login_via_dialog(svcs.auth_service, tec_u, tec_pwd)

    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(tec)
        window.sidebar.buttons["members"].click()
        app.processEvents()

        # Seleciona João Batista Souza (COOP-001), que tem título a pagar, contribuição, mediação e fixação
        mv = window.view_members
        hom1_row = next(
            r for r in range(mv.table.rowCount())
            if mv.table.item(r, 0).text() == "COOP-001"
        )
        mv.table.selectRow(hom1_row)
        app.processEvents()

        # Evidência DP-05: serviço exige MEMBER_READ e FINANCE_READ; botão desabilitado com explicação
        with pytest.raises(PermissionDeniedError):
            svcs.member_account_service.get_member_account_statement(data["members"]["hom1"].id)
        assert not mv.btn_member_account.isEnabled()
        assert "permissão" in mv.btn_member_account.toolTip().lower()

        # DP-04: duplo clique em Cooperados para CONSULTA e FINANCEIRO abre Conta Individual do registro selecionado
        for role in (UserRole.CONSULTA, UserRole.FINANCEIRO):
            u, _, pwd = data["creds"][role]
            _switch_operator_via_real_logout_and_login(monkeypatch, window, u, pwd)
            window.sidebar.buttons["members"].click()
            app.processEvents()
            rosa_row = next(
                r for r in range(mv.table.rowCount())
                if mv.table.item(r, 0).text() == "COOP-003"
            )
            mv.table.selectRow(rosa_row)
            app.processEvents()

            opened_accounts: list[str] = []

            def _capture_account_exec(self_dlg: MemberAccountDialog, _acc=opened_accounts) -> int:
                _acc.append(self_dlg.member.internal_code or "")
                assert self_dlg.include_private_check.isHidden()
                return int(QDialog.DialogCode.Accepted)

            monkeypatch.setattr(MemberAccountDialog, "exec", _capture_account_exec)
            mv._on_table_double_clicked()
            assert opened_accounts == ["COOP-003"], (
                f"DP-04 ({role.value}): duplo clique deveria abrir Conta Individual do cooperado selecionado"
            )
    finally:
        _cleanup_widget(window)


def test_j11_02_tecnico_aba_reservas_estoque_nao_deve_falhar_por_sales_read(db_session, tmp_path, monkeypatch):
    """J11-02 (BLOQUEIO/ERRO/PRIVACIDADE): TECNICO na aba Reservas do Estoque não deve levar PermissionDeniedError('SALES_READ')."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]

    # Primeiro o Admin abre Estoque -> Reservas (populando a tabela) e depois troca para TECNICO
    adm_u, _, adm_pwd = data["creds"][UserRole.ADMINISTRADOR]
    adm = _real_login_via_dialog(svcs.auth_service, adm_u, adm_pwd)
    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(adm)
        window.sidebar.buttons["inventory"].click()
        app.processEvents()
        open_every_tab(window.view_inventory)
        assert window.view_inventory.reservations_panel.table.rowCount() == 1

        tec_u, _, tec_pwd = data["creds"][UserRole.TECNICO]
        _switch_operator_via_real_logout_and_login(monkeypatch, window, tec_u, tec_pwd)
        window.sidebar.buttons["inventory"].click()
        app.processEvents()
        open_every_tab(window.view_inventory)

        panel = window.view_inventory.reservations_panel
        status_text = panel.status_bar.text()
        assert "SALES_READ" not in status_text and "Erro ao carregar reservas" not in status_text, (
            f"J11-02: aba Reservas falhou com erro técnico para TECNICO: {status_text!r}"
        )
        assert panel.table.rowCount() == 1
        # Sem SALES_READ, não deve expor nome do comprador residual da sessão anterior
        assert panel.table.item(0, 3).text() != data["buyers"]["pnae"].name
    finally:
        _cleanup_widget(window)


def test_j11_03_troca_sessao_main_window_deve_limpar_filtros_abas_e_dados_residuais(db_session, tmp_path, monkeypatch):
    """J11-03 (PERMISSÃO/PRIVACIDADE/CONFUSÃO): troca de sessão deve limpar filtros, abas internas, dados ocultos e aviso não-modal."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]

    # Simula achado na pasta de dados para verificar o aviso não-modal do Admin
    monkeypatch.setattr(
        svcs.storage_security_service,
        "check_data_locations",
        lambda: [StorageExposureDTO(path=str(tmp_path), problems=["Permissão ampla de teste"])],
    )

    adm_u, _, adm_pwd = data["creds"][UserRole.ADMINISTRADOR]
    adm = _real_login_via_dialog(svcs.auth_service, adm_u, adm_pwd)
    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(adm)
        app.processEvents()
        assert window._storage_warning_box is not None

        # Operador 1 (Admin) deixa filtros, seleções, abas internas e views sensíveis preenchidas
        window.sidebar.buttons["members"].click()
        window.view_members.search_input.setText("Rosa Maria")
        window.view_members._execute_search_now()

        window.sidebar.buttons["sales"].click()
        window.view_sales.tabs.setCurrentIndex(1)  # Mediação e Particulares
        window.view_sales.commercial_panel.include_private_check.setChecked(True)
        assert window.view_sales.commercial_panel.table.rowCount() == 2

        window.sidebar.buttons["audit"].click()
        window.view_audit.input_user.setText("carlos.admin")
        window.view_audit.refresh()

        window.sidebar.buttons["users"].click()
        assert window.view_users.table.rowCount() == 5

        window.sidebar.buttons["reports"].click()
        window.view_reports.tabs.setCurrentIndex(1)  # Documentos

        # Troca para TECNICO na mesma MainWindow
        tec_u, _, tec_pwd = data["creds"][UserRole.TECNICO]
        q_calls = _switch_operator_via_real_logout_and_login(monkeypatch, window, tec_u, tec_pwd)

        # (a) Confirmação de logout deveria ter 'Não' como padrão
        assert q_calls, "Confirmação de saída não foi exibida"
        args = q_calls[-1][2]
        assert len(args) >= 2 and args[1] == QMessageBox.StandardButton.No, (
            "J11-03: confirmação de logout usa 'Sim' como padrão em vez de 'Não'"
        )

        # (b) Aviso não-modal do Admin deve ser encerrado ao trocar para perfil sem USER_MANAGE
        assert window._storage_warning_box is None or not window._storage_warning_box.isVisible(), (
            "J11-03: aviso de pasta de dados do Administrador permaneceu aberto para outro perfil"
        )

        # (c) Views agora ocultas (vendas particulares, usuários, auditoria) não podem manter linhas em memória
        assert window.view_sales.commercial_panel.table.rowCount() == 0, (
            "J11-03: vendas particulares permaneceram na tabela oculta após troca para TECNICO"
        )
        assert window.view_users.table.rowCount() == 0, (
            "J11-03: tabela de operadores permaneceu preenchida na memória após troca para TECNICO"
        )
        assert window.view_audit.table.rowCount() == 0, (
            "J11-03: trilha de auditoria permaneceu preenchida na memória após troca para TECNICO"
        )

        # (d) Filtros e abas internas devem ser resetados para o novo operador
        window.sidebar.buttons["members"].click()
        assert window.view_members.search_input.text() == "", (
            "J11-03: pesquisa de Cooperados da sessão anterior vazou para o novo operador"
        )
        assert window.view_sales.tabs.currentIndex() == 0, (
            "J11-03: aba interna de Vendas ('Mediação e Particulares') da sessão anterior não foi resetada"
        )
        assert window.view_reports.tabs.currentIndex() == 0, (
            "J11-03: aba interna de Relatórios da sessão anterior não foi resetada"
        )
        assert window.view_audit.input_user.text() == "", (
            "J11-03: filtro de operador na Auditoria não foi limpo na troca de sessão"
        )

        # (e) Resultado tardio de worker da sessão anterior deve ser descartado silenciosamente
        boxes = _make_boxes_capture(monkeypatch)
        stale_epoch = window.view_backup._session_epoch
        window.view_backup._worker_session_epoch = stale_epoch
        window.view_backup.reset_session()  # avança a época como ocorre na troca de sessão
        window.view_backup._on_backup_success(None)  # type: ignore[arg-type]
        window.view_backup._on_backup_error("Erro tardio simulado")
        assert not boxes["information"] and not boxes["warning"] and not boxes["critical"], (
            f"J11-03: callback tardio de worker da sessão anterior exibiu mensagem: {boxes}"
        )
    finally:
        _cleanup_widget(window)


def test_j11_04_painel_inicial_nao_deve_mostrar_alertas_com_destino_oculto(db_session, tmp_path, monkeypatch):
    """J11-04 (PERMISSÃO/CONFUSÃO): Painel Inicial não deve gerar alertas nem botões mortos para módulos ocultos ao perfil."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]

    for role in (UserRole.CONSULTA, UserRole.FINANCEIRO):
        u, _, pwd = data["creds"][role]
        user = _real_login_via_dialog(svcs.auth_service, u, pwd)
        window = MainWindow(services=svcs)
        try:
            window.show()
            window.set_authenticated_operator(user)
            app.processEvents()

            visible_menus = _visible_sidebar_keys(window)
            alerts = svcs.dashboard_service.get_actionable_alerts()
            unreachable = [al for al in alerts if al.target_view not in visible_menus]
            assert not unreachable, (
                f"J11-04 ({role.value}): Painel Inicial emitiu alertas apontando para menus ocultos: "
                f"{[(a.code, a.action_label, a.target_view) for a in unreachable]}"
            )
        finally:
            _cleanup_widget(window)


def test_j11_05_barra_lateral_recolhida_deve_manter_operador_e_sair_e_ocultar_divisor_sozinho(
    db_session, tmp_path, monkeypatch
):
    """J11-05 (ACESSIBILIDADE/CONFUSÃO): ao recolher a barra lateral, Header deve manter operador/perfil e Sair; divisor sem itens deve sumir."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]

    # 1. CONSULTA com barra lateral recolhida (Ctrl+B): operador/perfil e botão Sair somem completamente
    cons_u, _, cons_pwd = data["creds"][UserRole.CONSULTA]
    cons = _real_login_via_dialog(svcs.auth_service, cons_u, cons_pwd)
    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(cons)
        window.toggle_sidebar()
        app.processEvents()

        assert window.sidebar.isHidden()
        header_texts = " ".join(
            lbl.text() for lbl in window.header.findChildren(QWidget) if hasattr(lbl, "text") and not lbl.isHidden()
        )
        assert "Francisco" in header_texts and "Consulta" in header_texts, (
            f"J11-05: com barra lateral recolhida, cabeçalho não exibe operador nem perfil ({header_texts!r})"
        )
        header_btns = [b.text() for b in window.header.findChildren(QPushButton) if not b.isHidden()]
        assert any("sair" in t.lower() for t in header_btns), (
            f"J11-05: com barra lateral recolhida, não há botão Sair visível no cabeçalho ({header_btns!r})"
        )

        # 2. TECNICO/FINANCEIRO com barra expandida: divisor administrativo não deve ficar pendurado sem itens abaixo
        window.toggle_sidebar()
        fin_u, _, fin_pwd = data["creds"][UserRole.FINANCEIRO]
        _switch_operator_via_real_logout_and_login(monkeypatch, window, fin_u, fin_pwd)
        hlines = [
            f for f in window.sidebar.findChildren(QFrame)
            if f.frameShape() == QFrame.Shape.HLine and not f.isHidden()
        ]
        assert not hlines, (
            "J11-05: linha divisória administrativa permanece visível na Sidebar do FINANCEIRO sem itens abaixo"
        )
    finally:
        _cleanup_widget(window)


def test_j11_06_acoes_desabilitadas_devem_ter_set_action_state_e_accessible_name(db_session, tmp_path, monkeypatch):
    """J11-06 (ACESSIBILIDADE/CONFUSÃO): botões desabilitados para CONSULTA e TECNICO devem explicar o motivo no tooltip."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]

    cons_u, _, cons_pwd = data["creds"][UserRole.CONSULTA]
    cons = _real_login_via_dialog(svcs.auth_service, cons_u, cons_pwd)
    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(cons)
        app.processEvents()

        missing_tips: list[str] = []

        # DashboardView
        for name, btn in (
            ("DashboardView.btn_quick_member", window.view_dashboard.btn_quick_member),
            ("DashboardView.btn_quick_tx", window.view_dashboard.btn_quick_tx),
        ):
            if not btn.isEnabled() and not btn.toolTip().strip():
                missing_tips.append(name)

        # InventoryView + CustodyAuthorizationsPanel
        window.sidebar.buttons["inventory"].click()
        app.processEvents()
        open_every_tab(window.view_inventory)
        for name, btn in (
            ("InventoryView.btn_new_adjustment", window.view_inventory.btn_new_adjustment),
            ("InventoryView.btn_physical_count", window.view_inventory.btn_physical_count),
            ("CustodyPanel.btn_new_auth", window.view_inventory.custody_panel.btn_new_auth),
            ("CustodyPanel.btn_revoke", window.view_inventory.custody_panel.btn_revoke),
            ("CustodyPanel.btn_fix_price", window.view_inventory.custody_panel.btn_fix_price),
        ):
            if not btn.isEnabled() and not btn.toolTip().strip():
                missing_tips.append(name)

        # CommercialOperationsPanel + ContributionPolicyPanel
        window.sidebar.buttons["sales"].click()
        app.processEvents()
        open_every_tab(window.view_sales)
        if not window.view_sales.commercial_panel.btn_new_op.isEnabled():
            if not window.view_sales.commercial_panel.btn_new_op.toolTip().strip():
                missing_tips.append("CommercialOperationsPanel.btn_new_op")

        window.sidebar.buttons["finance"].click()
        app.processEvents()
        open_every_tab(window.view_finance)
        for name, btn in (
            ("ContributionPanel.btn_new_policy", window.view_finance.contribution_panel.btn_new_policy),
            ("ContributionPanel.btn_close_policy", window.view_finance.contribution_panel.btn_close_policy),
            ("ContributionPanel.btn_recognize", window.view_finance.contribution_panel.btn_recognize),
        ):
            if not btn.isEnabled() and not btn.toolTip().strip():
                missing_tips.append(name)

        # ReceivingView (TECNICO: export_position desabilitado sem tooltip)
        tec_u, _, tec_pwd = data["creds"][UserRole.TECNICO]
        _switch_operator_via_real_logout_and_login(monkeypatch, window, tec_u, tec_pwd)
        window.sidebar.buttons["receiving"].click()
        window.view_receiving.tabs.setCurrentIndex(1)
        app.processEvents()
        if not window.view_receiving.export_position.isEnabled() and not window.view_receiving.export_position.toolTip().strip():
            missing_tips.append("ReceivingView.export_position")

        assert not missing_tips, (
            f"J11-06: botões desabilitados sem tooltip explicativo (set_action_state): {missing_tips}"
        )
    finally:
        _cleanup_widget(window)


def test_j11_07_formatacao_br_busca_sem_acento_e_rotulos_coerentes_em_leitura(db_session, tmp_path, monkeypatch):
    """J11-07 (ATRITO/CONFUSÃO): Planejamento em pt-BR, busca sem acento na Análise Gerencial e textos coerentes para leitura."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]

    cons_u, _, cons_pwd = data["creds"][UserRole.CONSULTA]
    cons = _real_login_via_dialog(svcs.auth_service, cons_u, cons_pwd)
    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(cons)

        # 1. PlanningView usa ponto decimal inglês em margem (%) e quantidade de equilíbrio
        window.sidebar.buttons["planning"].click()
        window.view_planning.calculate.click()
        app.processEvents()
        margin_txt = window.view_planning.results.item(3, 1).text()
        breakeven_txt = window.view_planning.results.item(5, 1).text()
        assert "," in margin_txt and "." not in margin_txt, (
            f"J11-07: PlanningView exibe margem com ponto inglês: {margin_txt!r}"
        )
        assert "," in breakeven_txt, (
            f"J11-07: PlanningView exibe ponto de equilíbrio com formato inglês: {breakeven_txt!r}"
        )

        # 2. ManagementView não encontra 'Açaí' quando pesquisado como 'acai'
        window.sidebar.buttons["management"].click()
        app.processEvents()
        window.view_management.search.setText("acai")
        app.processEvents()
        assert window.view_management.details.rowCount() >= 1, (
            "J11-07: busca da Análise Gerencial não ignora acentos ('acai' não achou 'Açaí')"
        )

        # 3. CommercialOperationsPanel: rodapé e botão citam particulares para perfil sem PRIVATE_MEMBER_READ
        window.sidebar.buttons["sales"].click()
        app.processEvents()
        cp = window.view_sales.commercial_panel
        assert "ocultas por padrão" not in cp.status_bar.text().lower(), (
            f"J11-07: rodapé sugere opção oculta para perfil sem PRIVATE_MEMBER_READ: {cp.status_bar.text()!r}"
        )

        # 4. SalesView -> Entregas: tooltip e diálogos internos em modo CONSULTA
        window.view_sales.table.selectRow(0)
        assert "registrar" not in window.view_sales.btn_deliveries.toolTip().lower(), (
            f"J11-07: tooltip de Entregas promete 'Registrar' para CONSULTA: {window.view_sales.btn_deliveries.toolTip()!r}"
        )
        dlg_del = SaleDeliveriesDialog(
            svcs.sale_delivery_service,
            data["sales"]["paid"],
            automatic_contribution_service=svcs.automatic_contribution_service,
            member_service=svcs.member_service,
        )
        try:
            dlg_orig = SaleItemOriginsDialog(
                svcs.automatic_contribution_service,
                svcs.sale_delivery_service,
                data["sales"]["paid"],
                member_service=svcs.member_service,
            )
            try:
                assert dlg_orig.btn_register.toolTip().strip(), (
                    "J11-07: SaleItemOriginsDialog.btn_register desabilitado sem explicação para CONSULTA"
                )
            finally:
                _cleanup_widget(dlg_orig)
        finally:
            _cleanup_widget(dlg_del)

        # 5. OperationDeliveriesDialog (Mediação) em modo CONSULTA
        dlg_med = OperationDeliveriesDialog(
            svcs.automatic_contribution_service,
            data["mediated_op"],
            contribution_service=svcs.contribution_service,
        )
        try:
            assert dlg_med.btn_new.toolTip().strip(), (
                "J11-07: OperationDeliveriesDialog.btn_new desabilitado sem explicação para CONSULTA"
            )
        finally:
            _cleanup_widget(dlg_med)
    finally:
        _cleanup_widget(window)


def test_j11_08_recebimentos_tecnico_deve_explicar_filtro_proprio_e_atualizar_todas_abas(
    db_session, tmp_path, monkeypatch
):
    """J11-08 (ATRITO/CONFUSÃO): ReceivingView deve informar recorte do coletor ao TECNICO e atualizar abas 2/3 no refresh()."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]

    # Admin abre Recebimentos na aba Qualidade (índice 3)
    adm_u, _, adm_pwd = data["creds"][UserRole.ADMINISTRADOR]
    adm = _real_login_via_dialog(svcs.auth_service, adm_u, adm_pwd)
    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(adm)
        window.sidebar.buttons["receiving"].click()
        window.view_receiving.tabs.setCurrentIndex(3)  # Qualidade
        app.processEvents()
        assert window.view_receiving.quality_panel.table.rowCount() == 1

        # Troca para TECNICO: aba reseta para 0 na troca de sessão (J11-03); abre Qualidade e testa F5/Atualizar
        tec_u, _, tec_pwd = data["creds"][UserRole.TECNICO]
        _switch_operator_via_real_logout_and_login(monkeypatch, window, tec_u, tec_pwd)
        window.sidebar.buttons["receiving"].click()
        app.processEvents()
        assert window.view_receiving.tabs.currentIndex() == 0

        # (a) Na aba Entregas vazia (0 linhas), aviso DP-03 deve estar visível ao TECNICO
        assert window.view_receiving.table.rowCount() == 0
        assert not window.view_receiving.scope_banner.isHidden()
        assert "você está vendo as entregas registradas por você" in window.view_receiving.scope_banner.text().lower()

        # (b) Na aba Qualidade, cria novo laudo e aciona F5 (_refresh_active_view): tabela deve atualizar
        window.view_receiving.tabs.setCurrentIndex(3)  # Qualidade
        app.processEvents()
        assert window.view_receiving.quality_panel.table.rowCount() == 1
        svcs.quality_inspection_service.record_inspection(
            QualityInspectionCreateDTO(
                product_id=data["products"]["castanha"].id,
                inspection_date=data["today"],
                verdict=QualityVerdict.PENDING.value,
                lot_code="LOTE-Q2",
            )
        )
        window._refresh_active_view()
        app.processEvents()
        assert window.view_receiving.quality_panel.table.rowCount() == 2, (
            "J11-08: ReceivingView.refresh() / F5 não atualizou a aba Qualidade quando estava ativa"
        )

        # (c) Na aba Logística (Coleta & Expedição), F5 também atualiza a aba ativa
        window.view_receiving.tabs.setCurrentIndex(2)
        app.processEvents()
        assert window.view_receiving.logistics_panel.table_schedules.rowCount() == 1
        window._refresh_active_view()
        app.processEvents()
        assert window.view_receiving.logistics_panel.table_schedules.rowCount() == 1
    finally:
        _cleanup_widget(window)


def test_j11_09_users_view_e_paineis_devem_limpar_dados_e_usar_warning_em_recusa(db_session, tmp_path, monkeypatch):
    """J11-09 (ERRO/PERMISSÃO): UsersView e sub-painéis devem limpar tabelas ao perder permissão e usar warning em recusa."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]
    boxes = _make_boxes_capture(monkeypatch)

    adm_u, _, adm_pwd = data["creds"][UserRole.ADMINISTRADOR]
    adm = _real_login_via_dialog(svcs.auth_service, adm_u, adm_pwd)
    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(adm)
        window.sidebar.buttons["users"].click()
        window.sidebar.buttons["finance"].click()
        open_every_tab(window.view_finance)
        window.sidebar.buttons["sales"].click()
        window.view_sales.commercial_panel.include_private_check.setChecked(True)
        app.processEvents()

        assert window.view_users.table.rowCount() == 5
        assert window.view_finance.titles_panel.table.rowCount() >= 2
        assert window.view_finance.contribution_panel.policies_table.rowCount() >= 1
        assert window.view_sales.commercial_panel.table.rowCount() == 2

        # Troca sessão para TECNICO e dispara refresh() direto nas views/painéis protegidos
        tec_u, _, tec_pwd = data["creds"][UserRole.TECNICO]
        _real_login_via_dialog(svcs.auth_service, tec_u, tec_pwd)

        window.view_users.refresh()
        window.view_finance.titles_panel.refresh()
        window.view_finance.contribution_panel.refresh()
        window.view_sales.commercial_panel.refresh()

        assert not boxes["critical"], (
            f"J11-09: UsersView.refresh() exibiu QMessageBox.critical para recusa de permissão: {boxes['critical']}"
        )
        assert window.view_users.table.rowCount() == 0, (
            "J11-09: UsersView manteve linhas de operadores após perda de USER_MANAGE"
        )
        assert window.view_finance.titles_panel.table.rowCount() == 0, (
            "J11-09: TitlesPanel manteve títulos na tabela após perda de FINANCE_READ"
        )
        assert window.view_finance.contribution_panel.policies_table.rowCount() == 0, (
            "J11-09: ContributionPolicyPanel manteve políticas na tabela após perda de FINANCE_READ"
        )
        assert window.view_sales.commercial_panel.table.rowCount() == 0, (
            "J11-09: CommercialOperationsPanel manteve vendas particulares na tabela após perda de SALES_READ"
        )
    finally:
        _cleanup_widget(window)


def test_j11_dp02_producao_oculta_valores_monetarios_para_tecnico_e_mantem_lancamento(
    db_session, tmp_path, monkeypatch
):
    """DP-02: oculta card Valor Econômico Total e colunas monetárias em Produção para perfis sem FINANCE_READ."""
    app = _qapp()
    data = _seed_cooperative_scenario(monkeypatch, tmp_path)
    svcs: AppServices = data["svcs"]

    tec_u, _, tec_pwd = data["creds"][UserRole.TECNICO]
    tec = _real_login_via_dialog(svcs.auth_service, tec_u, tec_pwd)
    window = MainWindow(services=svcs)
    try:
        window.show()
        window.set_authenticated_operator(tec)
        app.processEvents()

        pv = window.view_production
        assert window.stack.currentWidget() is pv
        assert pv.btn_new.isEnabled()
        assert pv.table.rowCount() >= 2
        assert pv.card_value.isHidden()
        assert pv.current_records
        assert all(r.unit_price is None and r.total_value is None for r in pv.current_records)
        assert pv.table.isColumnHidden(5)
        assert pv.table.isColumnHidden(6)
        assert not pv.table.isColumnHidden(0)
        assert not pv.table.isColumnHidden(2)
        assert not pv.table.isColumnHidden(3)
        assert pv.table.item(0, 5).text() == ""
        assert pv.table.item(0, 6).text() == ""

        # Ao trocar para CONSULTA (com FINANCE_READ), card e colunas monetárias voltam a aparecer
        cons_u, _, cons_pwd = data["creds"][UserRole.CONSULTA]
        _switch_operator_via_real_logout_and_login(monkeypatch, window, cons_u, cons_pwd)
        window.sidebar.buttons["production"].click()
        app.processEvents()
        assert not pv.card_value.isHidden()
        assert not pv.table.isColumnHidden(5)
        assert not pv.table.isColumnHidden(6)
        assert "R$" in pv.table.item(0, 6).text()
    finally:
        _cleanup_widget(window)
