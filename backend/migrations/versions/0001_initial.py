"""Initial schema (spec section 10) plus immutability triggers for approved profiles.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-16
"""
from alembic import op
from sqlalchemy import text

from vrcs.db.models import Base
from vrcs.db.session import PG_TRIGGERS, SQLITE_TRIGGERS

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    # The schema is defined once, in vrcs.db.models; this snapshot creates it.
    # Later migrations must use explicit op.* calls.
    Base.metadata.create_all(bind)
    for stmt in PG_TRIGGERS if bind.dialect.name == "postgresql" else SQLITE_TRIGGERS:
        bind.execute(text(stmt))


def downgrade() -> None:
    Base.metadata.drop_all(op.get_bind())
