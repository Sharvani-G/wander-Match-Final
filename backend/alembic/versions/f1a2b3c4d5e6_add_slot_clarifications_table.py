"""add_slot_clarifications_table

Revision ID: f1a2b3c4d5e6
Revises: e9c8b7a6f5e4
Create Date: 2026-10-31 16:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f1a2b3c4d5e6'
down_revision: Union[str, Sequence[str], None] = 'e9c8b7a6f5e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create slot_clarifications table for durable objection clarification tracking."""
    op.create_table(
        'slot_clarifications',
        sa.Column('clarification_id', sa.Text(), primary_key=True),
        sa.Column('item_id', sa.Text(), sa.ForeignKey('itinerary_items.item_id'), nullable=False),
        sa.Column('vote_id', sa.Text(), sa.ForeignKey('votes.vote_id'), nullable=False),
        sa.Column('user_id', sa.Text(), sa.ForeignKey('users.user_id'), nullable=False),
        sa.Column('consensus_cycle', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('clarification_text', sa.Text(), nullable=False),
        sa.Column('extracted_constraints', sa.JSON(), nullable=True),
        sa.Column('revision', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.UniqueConstraint('vote_id', 'consensus_cycle', name='uq_slot_clarification_vote_cycle')
    )


def downgrade() -> None:
    """Drop slot_clarifications table."""
    op.drop_table('slot_clarifications')

