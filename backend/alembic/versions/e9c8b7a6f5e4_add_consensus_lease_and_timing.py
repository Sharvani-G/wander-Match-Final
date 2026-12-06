"""add_consensus_lease_and_timing

Revision ID: e9c8b7a6f5e4
Revises: d8b7c6a5e4d3
Create Date: 2026-10-31 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e9c8b7a6f5e4'
down_revision: Union[str, Sequence[str], None] = 'd8b7c6a5e4d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add timing, lease, and snapshot tracking columns to slot_consensus table."""
    op.add_column('slot_consensus', sa.Column('closes_at', sa.DateTime(), nullable=True))
    op.add_column('slot_consensus', sa.Column('lease_token', sa.String(length=64), nullable=True))
    op.add_column('slot_consensus', sa.Column('lease_expires_at', sa.DateTime(), nullable=True))
    op.add_column('slot_consensus', sa.Column('generation_attempts', sa.Integer(), nullable=True, server_default='0'))
    op.add_column('slot_consensus', sa.Column('snapshot_fingerprint', sa.String(length=64), nullable=True))


def downgrade() -> None:
    """Remove timing, lease, and snapshot tracking columns from slot_consensus table."""
    op.drop_column('slot_consensus', 'snapshot_fingerprint')
    op.drop_column('slot_consensus', 'generation_attempts')
    op.drop_column('slot_consensus', 'lease_expires_at')
    op.drop_column('slot_consensus', 'lease_token')
    op.drop_column('slot_consensus', 'closes_at')

