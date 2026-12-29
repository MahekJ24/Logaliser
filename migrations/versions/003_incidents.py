"""Persistent monitored cases and their evidence, independent of manual uploads."""

import sqlalchemy as sa
from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.create_table(
        "incidents",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("source", sa.String(), nullable=False, index=True),
        sa.Column("state", sa.JSON(), nullable=False),
    )
    op.create_table(
        "incident_activity",
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("incident", sa.String(), nullable=False, index=True),
        sa.Column("report", sa.String(), index=True),
        sa.Column("data", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("incident_activity")
    op.drop_table("incidents")
