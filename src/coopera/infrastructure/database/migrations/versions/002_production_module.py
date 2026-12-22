# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Production module schema

Revision ID: 002_production
Revises: 001_initial
Create Date: 2026-09-25 22:30:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '002_production'
down_revision: str | None = '001_initial'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'production_records',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('deleted_at', sa.DateTime(), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('device_id', sa.String(64), nullable=True),
        sa.Column('sync_status', sa.String(32), nullable=False, server_default='LOCAL_ONLY'),
        sa.Column('member_id', sa.String(36), sa.ForeignKey('members.id'), nullable=False),
        sa.Column('product_id', sa.String(36), sa.ForeignKey('products.id'), nullable=False),
        sa.Column('production_date', sa.Date(), nullable=False),
        sa.Column('quantity', sa.Numeric(12, 3), nullable=False),
        sa.Column('unit', sa.String(30), nullable=False, server_default='kg'),
        sa.Column('lot_or_location', sa.String(150), nullable=True),
        sa.Column('unit_price', sa.Numeric(12, 2), nullable=True),
        sa.Column('total_value', sa.Numeric(12, 2), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
    )
    op.create_index('ix_production_records_member', 'production_records', ['member_id'])
    op.create_index('ix_production_records_product', 'production_records', ['product_id'])
    op.create_index('ix_production_records_date', 'production_records', ['production_date'])
    op.create_index('ix_prod_date_product', 'production_records', ['production_date', 'product_id'])
    op.create_index('ix_prod_member_date', 'production_records', ['member_id', 'production_date'])


def downgrade() -> None:
    op.drop_table('production_records')
