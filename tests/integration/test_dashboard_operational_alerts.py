# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Testes do Incremento 100: Alertas de Estoque Baixo e Contas a Receber em Atraso no Dashboard.

Cobre:
- Alertas de estoque baixo (somente produtos ativos movimentados com saldo <= limite, excluindo saudáveis e sem movimento);
- Alertas de contas a receber e em atraso (>= 30 dias ou status OVERDUE), excluindo pagas/canceladas, com soma exata em Decimal;
- RBAC: perfil TECNICO (sem SALES_READ) não recebe alertas de vendas/recebíveis, mas vê alertas de estoque (INVENTORY_READ);
- DashboardView: banner de alertas oculto quando sem alertas e visível em pt-BR concordante quando há alertas.

Inc 217: o estado das cópias de segurança vem da pasta compartilhada pela sessão de testes, e o teste da
tela passava ou falhava conforme outro teste tivesse deixado uma cópia lá. Agora cada teste da tela fixa
esse estado: com cópia recente (o aviso não aparece) e sem cópia (o aviso vem primeiro e compacta a lista).
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from PySide6.QtWidgets import QApplication

from coopera.application.backup_service import BackupService
from coopera.application.bootstrap import build_application_services
from coopera.application.dtos import (
    BackupHealthDTO,
    BuyerCreateDTO,
    InventoryMovementCreateDTO,
    ProductCreateDTO,
    SaleCreateDTO,
    SaleItemCreateDTO,
    UserDTO,
)
from coopera.application.session_context import SessionContext
from coopera.domain.value_objects import BuyerType, MovementType, PaymentStatus, UserRole
from coopera.presentation.views.dashboard_view import DashboardView


def test_dashboard_low_stock_and_receivable_alerts_exact_and_sorted(test_engine):
    svcs = build_application_services()
    buyer = svcs.buyer_service.create_buyer(
        BuyerCreateDTO(name="Prefeitura PNAE", buyer_type=BuyerType.INSTITUCIONAL)
    )
    p_low = svcs.product_service.create_product(ProductCreateDTO(name="Óleo de Andiroba", default_unit="L"))
    p_ok = svcs.product_service.create_product(ProductCreateDTO(name="Farinha de Mandioca", default_unit="kg"))
    _p_unused = svcs.product_service.create_product(ProductCreateDTO(name="Produto Sem Movimento", default_unit="kg"))

    # Movimenta p_low (entrada 12 L, venda 9 L -> saldo 3 L <= 10 L) e p_ok (entrada 50 kg, vendas 15 kg -> saldo 35 kg)
    svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=p_low.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=Decimal("12.000"),
            unit="L",
            movement_date=date(2026, 10, 1),
        )
    )
    svcs.inventory_service.register_movement(
        InventoryMovementCreateDTO(
            product_id=p_ok.id,
            movement_type=MovementType.ENTRY_INVENTORY_ADJUSTMENT,
            quantity=Decimal("50.000"),
            unit="kg",
            movement_date=date(2026, 10, 1),
        )
    )

    # Venda pendente há 40 dias -> em atraso (>= 30 dias)
    svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 10, 5),
            payment_status=PaymentStatus.PENDING,
            items=[SaleItemCreateDTO(product_id=p_low.id, quantity=Decimal("9.000"), unit="L", unit_price=Decimal("80.00"))],
        ),
        allow_negative_stock=True,
    )
    # Venda pendente recente (5 dias) -> em aberto, não atrasada
    svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 11, 10),
            payment_status=PaymentStatus.PENDING,
            items=[SaleItemCreateDTO(product_id=p_ok.id, quantity=Decimal("10.000"), unit="kg", unit_price=Decimal("10.00"))],
        ),
        allow_negative_stock=True,
    )
    # Venda já paga -> não entra em alertas
    svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 10, 1),
            payment_status=PaymentStatus.PAID,
            items=[SaleItemCreateDTO(product_id=p_ok.id, quantity=Decimal("5.000"), unit="kg", unit_price=Decimal("10.00"))],
        ),
        allow_negative_stock=True,
    )

    metrics = svcs.dashboard_service.get_metrics(reference_date=date(2026, 11, 15))

    # Estoque baixo: apenas p_low (3,0 L); p_ok (35 kg) e _p_unused (sem movimento) não entram
    low_names = [a.product_name for a in metrics.low_stock_alerts]
    assert low_names == ["Óleo de Andiroba"]
    assert metrics.low_stock_alerts[0].balance == Decimal("3.000")

    # Contas a receber: 2 vendas em aberto (720,00 + 100,00 = 820,00), sendo 1 em atraso
    assert len(metrics.receivable_alerts) == 2
    assert metrics.total_receivable_amount == Decimal("820.00")
    assert metrics.overdue_receivables_count == 1
    assert metrics.receivable_alerts[0].is_overdue is True
    assert metrics.receivable_alerts[0].days_open == 41


def test_dashboard_alerts_respect_rbac_for_tecnico(test_engine):
    svcs = build_application_services()
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="Comprador RBAC", buyer_type=BuyerType.MERCADO))
    prod = svcs.product_service.create_product(ProductCreateDTO(name="Açaí RBAC", default_unit="kg"))
    svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 10, 1),
            payment_status=PaymentStatus.PENDING,
            items=[SaleItemCreateDTO(product_id=prod.id, quantity=Decimal("2.000"), unit="kg", unit_price=Decimal("20.00"))],
        ),
        allow_negative_stock=True,
    )

    tecnico = UserDTO(
        id="u-tec-dash",
        username="tecnico",
        full_name="Técnico Campo",
        role=UserRole.TECNICO,
        is_active=True,
    )
    with SessionContext.scope_user(tecnico):
        metrics = svcs.dashboard_service.get_metrics(reference_date=date(2026, 11, 15))
        # TECNICO não tem SALES_READ -> não vê recebíveis
        assert metrics.receivable_alerts == []
        assert metrics.total_receivable_amount == Decimal("0.00")
        assert metrics.overdue_receivables_count == 0
        # TECNICO tem INVENTORY_READ -> vê alerta de estoque baixo/negativo
        assert any(a.product_name == "Açaí RBAC" for a in metrics.low_stock_alerts)


def _fix_backup_health(monkeypatch, *, has_backup: bool) -> None:
    """Fixa o estado das cópias de segurança, que de outro modo vem da pasta compartilhada pelos testes."""
    today = date.today()
    health = BackupHealthDTO(
        has_backup=has_backup,
        last_backup_date=today - timedelta(days=1) if has_backup else None,
        days_since_last_backup=1 if has_backup else None,
        is_stale=not has_backup,
        backups_count=1 if has_backup else 0,
    )
    monkeypatch.setattr(BackupService, "inspect_backup_health", classmethod(lambda cls, **kwargs: health))


def _pending_sale_with_negative_stock(svcs) -> None:
    buyer = svcs.buyer_service.create_buyer(BuyerCreateDTO(name="PNAE Escola", buyer_type=BuyerType.INSTITUCIONAL))
    prod = svcs.product_service.create_product(ProductCreateDTO(name="Mel Nativo", default_unit="L"))
    svcs.sale_service.create_sale(
        SaleCreateDTO(
            buyer_id=buyer.id,
            sale_date=date(2026, 10, 1),
            payment_status=PaymentStatus.PENDING,
            items=[SaleItemCreateDTO(product_id=prod.id, quantity=Decimal("4.000"), unit="L", unit_price=Decimal("35.00"))],
        ),
        allow_negative_stock=True,
    )


def test_dashboard_view_hides_alerts_when_empty_and_shows_banner_when_present(test_engine, monkeypatch):
    QApplication.instance() or QApplication([])
    _fix_backup_health(monkeypatch, has_backup=True)
    svcs = build_application_services()

    view = DashboardView(svcs.dashboard_service)
    view.resize(736, 548)
    view.show()
    view.refresh()
    QApplication.processEvents()

    assert hasattr(view, "alerts_box")
    assert not view.alerts_box.isVisible()

    # Cria uma venda pendente em aberto -> banner aparece com texto claro
    _pending_sale_with_negative_stock(svcs)

    view.refresh()
    QApplication.processEvents()
    assert view.alerts_box.isVisible()
    text = view.alerts_label.text()
    assert "Estoque baixo:" in text
    assert "Contas a receber:" in text
    assert "R$ 140,00" in text
    assert "Backup:" not in text and not view.btn_quick_backup.isVisible()
    view.close()


def test_dashboard_view_puts_missing_backup_first_and_keeps_other_alerts_in_tooltip(test_engine, monkeypatch):
    QApplication.instance() or QApplication([])
    _fix_backup_health(monkeypatch, has_backup=False)
    svcs = build_application_services()
    _pending_sale_with_negative_stock(svcs)

    view = DashboardView(svcs.dashboard_service)
    view.resize(736, 548)
    view.show()
    view.refresh()
    QApplication.processEvents()

    lines = view.alerts_label.text().split("\n")
    assert lines[0].startswith("Backup: nenhuma cópia de segurança válida")
    assert lines[1].startswith("Estoque baixo:")
    assert lines[-1].startswith("+ ") and "passe o mouse para ver todos" in lines[-1]
    full = view.alerts_label.toolTip()
    assert "Contas a receber:" in full and "R$ 140,00" in full
    assert view.btn_quick_backup.isVisible()
    view.close()
