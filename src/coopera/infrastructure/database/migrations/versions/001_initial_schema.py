# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Initial schema for COOPERA

Revision ID: 001_initial
Revises: 
Create Date: 2026-09-18 17:30:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '001_initial'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. cooperatives
    op.create_table(
        'cooperatives',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('device_id', sa.String(64), nullable=True),
        sa.Column('sync_status', sa.String(32), nullable=False, server_default='LOCAL_ONLY'),
        sa.Column('trade_name', sa.String(200), nullable=False),
        sa.Column('legal_name', sa.String(200), nullable=False),
        sa.Column('cnpj', sa.String(20), nullable=True, unique=True),
        sa.Column('address', sa.String(255), nullable=True),
        sa.Column('city', sa.String(100), nullable=True),
        sa.Column('state', sa.String(2), nullable=False, server_default='PA'),
        sa.Column('phone', sa.String(30), nullable=True),
        sa.Column('email', sa.String(100), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('notes', sa.Text(), nullable=True),
    )

    # 2. members
    op.create_table(
        'members',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('device_id', sa.String(64), nullable=True),
        sa.Column('sync_status', sa.String(32), nullable=False, server_default='LOCAL_ONLY'),
        sa.Column('internal_code', sa.String(50), nullable=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('cpf', sa.String(14), nullable=True),
        sa.Column('phone', sa.String(30), nullable=True),
        sa.Column('address', sa.String(255), nullable=True),
        sa.Column('community', sa.String(150), nullable=True),
        sa.Column('admission_date', sa.Date(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('notes', sa.Text(), nullable=True),
    )
    op.create_index('ix_members_internal_code', 'members', ['internal_code'])
    op.create_index('ix_members_name', 'members', ['name'])
    op.create_index('ix_members_cpf', 'members', ['cpf'])
    op.create_index('ix_members_community', 'members', ['community'])
    op.create_index('ix_members_is_active', 'members', ['is_active'])
    op.create_index('ix_members_active_name', 'members', ['is_active', 'name'])

    # 3. products
    op.create_table(
        'products',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('device_id', sa.String(64), nullable=True),
        sa.Column('sync_status', sa.String(32), nullable=False, server_default='LOCAL_ONLY'),
        sa.Column('code', sa.String(50), nullable=True, unique=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('category', sa.String(100), nullable=False, server_default='Agroflorestal'),
        sa.Column('default_unit', sa.String(30), nullable=False, server_default='kg'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('notes', sa.Text(), nullable=True),
    )
    op.create_index('ix_products_name', 'products', ['name'])

    # 4. financial_categories
    op.create_table(
        'financial_categories',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('device_id', sa.String(64), nullable=True),
        sa.Column('sync_status', sa.String(32), nullable=False, server_default='LOCAL_ONLY'),
        sa.Column('name', sa.String(100), nullable=False, unique=True),
        sa.Column('category_type', sa.String(20), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='1'),
    )
    op.create_index('ix_financial_categories_type', 'financial_categories', ['category_type'])

    # 5. financial_transactions
    op.create_table(
        'financial_transactions',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('device_id', sa.String(64), nullable=True),
        sa.Column('sync_status', sa.String(32), nullable=False, server_default='LOCAL_ONLY'),
        sa.Column('transaction_date', sa.Date(), nullable=False),
        sa.Column('description', sa.String(255), nullable=False),
        sa.Column('amount', sa.Numeric(12, 2), nullable=False),
        sa.Column('transaction_type', sa.String(20), nullable=False),
        sa.Column('category_id', sa.String(36), sa.ForeignKey('financial_categories.id'), nullable=True),
        sa.Column('member_id', sa.String(36), sa.ForeignKey('members.id'), nullable=True),
        sa.Column('payment_method', sa.String(50), nullable=False, server_default='DINHEIRO'),
        sa.Column('cost_center', sa.String(100), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('responsible_user', sa.String(100), nullable=True, server_default='administrador'),
    )
    op.create_index('ix_fin_date_type', 'financial_transactions', ['transaction_date', 'transaction_type'])
    op.create_index('ix_financial_transactions_category', 'financial_transactions', ['category_id'])
    op.create_index('ix_financial_transactions_member', 'financial_transactions', ['member_id'])

    # 6. users
    op.create_table(
        'users',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('device_id', sa.String(64), nullable=True),
        sa.Column('sync_status', sa.String(32), nullable=False, server_default='LOCAL_ONLY'),
        sa.Column('username', sa.String(50), nullable=False, unique=True),
        sa.Column('full_name', sa.String(150), nullable=False),
        sa.Column('role', sa.String(50), nullable=False, server_default='ADMINISTRADOR'),
        sa.Column('password_hash', sa.String(255), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='1'),
    )

    # 7. audit_logs
    op.create_table(
        'audit_logs',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('timestamp', sa.DateTime(), nullable=False),
        sa.Column('user', sa.String(100), nullable=False, server_default='sistema'),
        sa.Column('action', sa.String(50), nullable=False),
        sa.Column('entity_name', sa.String(100), nullable=False),
        sa.Column('entity_id', sa.String(36), nullable=False),
        sa.Column('details_json', sa.Text(), nullable=True),
    )
    op.create_index('ix_audit_logs_timestamp', 'audit_logs', ['timestamp'])
    op.create_index('ix_audit_logs_entity', 'audit_logs', ['entity_name', 'entity_id'])


def downgrade() -> None:
    op.drop_table('audit_logs')
    op.drop_table('users')
    op.drop_table('financial_transactions')
    op.drop_table('financial_categories')
    op.drop_table('products')
    op.drop_table('members')
    op.drop_table('cooperatives')
