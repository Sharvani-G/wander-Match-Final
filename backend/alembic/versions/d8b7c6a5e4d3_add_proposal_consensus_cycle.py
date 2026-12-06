"""add_proposal_consensus_cycle

Revision ID: d8b7c6a5e4d3
Revises: c8a6a4789a32
Create Date: 2026-10-30 23:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd8b7c6a5e4d3'
down_revision: Union[str, Sequence[str], None] = 'c8a6a4789a32'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add consensus_cycle column to proposals table for durable cycle binding."""
    op.add_column('proposals', sa.Column('consensus_cycle', sa.Integer(), nullable=True))


def downgrade() -> None:
    """Remove consensus_cycle column from proposals table."""
    op.drop_column('proposals', 'consensus_cycle')

