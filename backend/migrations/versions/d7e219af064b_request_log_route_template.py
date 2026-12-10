"""Record the matched route separately from the raw request path."""

import sqlalchemy as sa
from alembic import op

revision = "d7e219af064b"
down_revision = "c31b8d702f4a"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("api_request_logs", sa.Column("route_template", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("api_request_logs", "route_template")
