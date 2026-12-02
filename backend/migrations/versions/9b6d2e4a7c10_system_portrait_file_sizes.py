"""Record the byte length of existing system portrait originals."""

from urllib.parse import unquote, urlsplit

import sqlalchemy as sa
from alembic import context, op

from app.config import settings
from app.oss_storage import OssStorage, internal_read_url

revision = "9b6d2e4a7c10"
down_revision = "8d1e4c6a72bf"
branch_labels = None
depends_on = None


def upgrade():
    humans = sa.table(
        "digital_humans",
        sa.column("id"),
        sa.column("scope"),
        sa.column("user_id"),
        sa.column("deleted_at"),
        sa.column("avatar_url"),
        sa.column("avatar_file_size"),
    )
    system = (humans.c.scope == "system", humans.c.user_id.is_(None), humans.c.deleted_at.is_(None))
    sizes = []
    if not context.is_offline_mode() and settings.storage_backend == "oss":
        connection = op.get_bind()
        rows = connection.execute(sa.select(humans.c.id, humans.c.avatar_url).where(*system)).all()
        originals = [(identifier, url) for identifier, url in rows if internal_read_url(url)]
        if originals:
            bucket = OssStorage().bucket
            for identifier, url in originals:
                key = unquote(urlsplit(url).path.lstrip("/"))
                size = bucket.head_object(key).content_length
                if size <= 0:
                    raise RuntimeError(f"Invalid byte length for system portrait {identifier}")
                sizes.append((identifier, url, size))

    op.add_column("digital_humans", sa.Column("avatar_file_size", sa.BigInteger(), nullable=True))
    if sizes:
        for identifier, url, size in sizes:
            connection.execute(humans.update().where(*system, humans.c.id == identifier, humans.c.avatar_url == url).values(avatar_file_size=size))


def downgrade():
    op.drop_column("digital_humans", "avatar_file_size")
