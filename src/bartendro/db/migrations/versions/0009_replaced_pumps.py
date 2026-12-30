"""notice a replaced pump

dispenser.pump_id: the id stored in the pump that was here at the last start, NULL = not seen yet.
dispenser.replaced: the pump is new here, and its calibration is only the others' average.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-30
"""
import sqlalchemy as sa
from alembic import op

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('dispenser', schema=None) as batch_op:
        batch_op.add_column(sa.Column('pump_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('replaced', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table('dispenser', schema=None) as batch_op:
        batch_op.drop_column('replaced')
        batch_op.drop_column('pump_id')
