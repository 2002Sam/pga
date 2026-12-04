"""Single-use PGA pairing invitations and their registered return routes."""
from alembic import op
import sqlalchemy as sa

revision = "a041d9b733be"
down_revision = "f3a9c2d1e4b7"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("mesh_invitations",
                    sa.Column("digest", sa.String(64), primary_key=True),
                    sa.Column("issuer", sa.String(64), nullable=False),
                    sa.Column("origin", sa.Text(), nullable=False),
                    sa.Column("expires", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("claimant", sa.String(64)),
                    sa.Column("peer_url", sa.Text()))


def downgrade():
    op.drop_table("mesh_invitations")
