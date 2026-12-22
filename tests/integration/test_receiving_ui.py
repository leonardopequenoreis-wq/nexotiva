# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

from PySide6.QtWidgets import QApplication

from coopera.infrastructure.database.models import MemberModel
from coopera.presentation.main_window import MainWindow
from tests.synthetic_products import seed_synthetic_products


def test_receiving_opens_from_sidebar_and_labels_its_queue(test_engine, db_session):
    from uuid import uuid4

    db_session.add(MemberModel(id=str(uuid4()), name="Cooperado de teste"))
    db_session.commit()
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    app.processEvents()
    try:
        window.sidebar.buttons["receiving"].click()
        view = window.view_receiving
        assert window.stack.currentWidget() is view
        assert view.table.accessibleName()
        assert view.register.isEnabled()
        assert not view.confirm.isEnabled()
    finally:
        window.close()


def test_custody_tab_and_legacy_unit_notice_render(test_engine, db_session):
    from decimal import Decimal
    from uuid import uuid4

    from coopera.domain.entities import InventoryMovement
    from coopera.infrastructure.repositories.inventory_repo import InventoryRepository
    from coopera.infrastructure.repositories.product_repo import ProductRepository
    from coopera.presentation.dialogs.legacy_unit_dialog import LegacyUnitDialog

    db_session.add(MemberModel(id=str(uuid4()), name="Cooperado de teste"))
    db_session.commit()
    products = ProductRepository(session=db_session)
    seed_synthetic_products(products)
    product = products.list_all()[0]
    InventoryRepository(session=db_session).add_movement(
        InventoryMovement(product_id=product.id, quantity=Decimal("2.000"), unit=None)
    )
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    app.processEvents()
    try:
        window.sidebar.buttons["receiving"].click()
        view = window.view_receiving
        view.tabs.setCurrentIndex(1)
        assert view.position_table.accessibleName()
        assert view.position_summary.text() == "Nenhuma entrega aceita em custódia."
        assert not view.export_position.isEnabled()

        window.sidebar.buttons["inventory"].click()
        inventory = window.view_inventory
        assert not inventory.btn_legacy_units.isHidden()
        assert "sem unidade" in inventory.lbl_legacy_units.text()
        dialog = LegacyUnitDialog(inventory.inventory_service, inventory)
        assert dialog.table.rowCount() == 1
        assert not dialog.apply_button.isEnabled()
        dialog.table.selectRow(0)
        dialog.unit.setCurrentIndex(1)
        dialog.evidence.setText("Livro de estoque")
        assert not dialog.apply_button.isEnabled()
        dialog.confirmed.setChecked(True)
        assert dialog.apply_button.isEnabled()
        dialog.close()
    finally:
        window.close()
