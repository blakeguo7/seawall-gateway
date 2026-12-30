"""how far a user's agent gets"""

import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'


def upgrade() -> None:
    op.add_column('users', sa.Column('network', sa.String(length=8), server_default='open', nullable=False))


def downgrade() -> None:
    op.drop_column('users', 'network')
