# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Telas e visões principais do COOPERA."""

from coopera.presentation.views.audit_view import AuditLogView
from coopera.presentation.views.backup_view import BackupView
from coopera.presentation.views.costs_view import CostsView
from coopera.presentation.views.dashboard_view import DashboardView
from coopera.presentation.views.economic_view import EconomicView
from coopera.presentation.views.finance_view import FinanceView
from coopera.presentation.views.inventory_view import InventoryView
from coopera.presentation.views.members_view import MembersView
from coopera.presentation.views.production_view import ProductionView
from coopera.presentation.views.products_view import ProductsView
from coopera.presentation.views.reports_view import ReportsView
from coopera.presentation.views.sales_view import SalesView
from coopera.presentation.views.users_view import UsersView

__all__ = [
    "AuditLogView",
    "BackupView",
    "CostsView",
    "DashboardView",
    "EconomicView",
    "FinanceView",
    "InventoryView",
    "MembersView",
    "ProductionView",
    "ProductsView",
    "ReportsView",
    "SalesView",
    "UsersView",
]
