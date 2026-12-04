"""Decentralized mesh sync event log and peer state tables (pga.mesh).

Revision ID: f3a9c2d1e4b7
Revises: e9b1d3f5a7c8
Create Date: 2026-11-28 03:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'f3a9c2d1e4b7'
down_revision: Union[str, Sequence[str], None] = 'e9b1d3f5a7c8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

J = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table("mesh_files", sa.Column("path", sa.Text(), primary_key=True),
                    sa.Column("digest", sa.String(64), nullable=False),
                    sa.Column("size", sa.BigInteger(), nullable=False),
                    sa.Column("mtime_ns", sa.BigInteger(), nullable=False),
                    sa.Column("pending", sa.BigInteger()))
    op.create_table(
        'mesh_events',
        sa.Column('seq', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('event_id', sa.Uuid(), nullable=False),
        sa.Column('origin_node_id', sa.String(length=64), nullable=False),
        sa.Column('origin_seq', sa.BigInteger(), nullable=False),
        sa.Column('hlc_ms', sa.BigInteger(), nullable=False),
        sa.Column('kind', sa.String(length=24), nullable=False),
        sa.Column('payload', J, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('seq'),
        sa.UniqueConstraint('event_id', name='uq_mesh_events_event_id'),
    )
    op.create_index('ix_mesh_events_event_id', 'mesh_events', ['event_id'])
    op.create_index('ix_mesh_events_origin_seq', 'mesh_events', ['origin_node_id', 'origin_seq'])
    op.create_index('ix_mesh_events_hlc', 'mesh_events', ['hlc_ms'])

    op.create_table(
        'mesh_peer_state',
        sa.Column('peer_node_id', sa.String(length=64), nullable=False),
        sa.Column('peer_name', sa.String(length=120), nullable=False),
        sa.Column('peer_url', sa.Text(), nullable=False),
        sa.Column('last_remote_seq', sa.BigInteger(), nullable=False),
        sa.Column('watermarks', J, nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_sync_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('peer_node_id'),
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS pga_mesh_capture() CASCADE")
    op.drop_table("mesh_files")
    op.drop_table('mesh_peer_state')
    op.drop_index('ix_mesh_events_hlc', table_name='mesh_events')
    op.drop_index('ix_mesh_events_origin_seq', table_name='mesh_events')
    op.drop_index('ix_mesh_events_event_id', table_name='mesh_events')
    op.drop_table('mesh_events')
