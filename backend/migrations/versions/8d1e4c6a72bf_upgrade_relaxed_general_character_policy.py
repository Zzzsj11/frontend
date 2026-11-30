"""Publish concise text for the already-relaxed general character policy."""

from datetime import datetime, timezone
from importlib import import_module
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "8d1e4c6a72bf"
down_revision = "5bc7e2a19d40"
branch_labels = depends_on = None

prior = import_module("migrations.versions.5bc7e2a19d40_simplify_general_character_policy")
RELAXED_BASES = tuple(base.replace("肤色、年龄感和发型", "肤色和年龄感", 1) for base in (prior.LEGACY_BASES[-1], prior.LEGACY_BASE_WITH_PERIOD_HAIR))


def upgrade() -> None:
    db = op.get_bind()
    templates = sa.Table("prompt_templates", sa.MetaData(), autoload_with=db)
    versions = sa.Table("prompt_versions", sa.MetaData(), autoload_with=db)
    template = db.execute(sa.select(templates).where(templates.c.key == prior.KEY, templates.c.deleted_at.is_(None)).with_for_update()).mappings().one_or_none()
    if not template or not template["current_version_id"]:
        return
    current = (
        db.execute(sa.select(versions).where(versions.c.id == template["current_version_id"], versions.c.status == "published", versions.c.deleted_at.is_(None)))
        .mappings()
        .one_or_none()
    )
    if not current:
        return

    content = current["content"]
    base = next((item for item in RELAXED_BASES if content.count(item) == 1), None)
    if not base:
        return
    content = content.replace(base, prior.POLICY + "\n\n", 1)
    for direction in (prior.LEGACY_DIRECTION, prior.LEGACY_DIRECTION_WITH_PERIOD_HAIR):
        content = content.replace(direction, "", 1)
    content = content.strip()
    if any(fragment not in content for fragment in template["required_fragments"] or []):
        return

    stamp = datetime.now(timezone.utc)
    highest = db.scalar(sa.select(sa.func.max(versions.c.version)).where(versions.c.template_id == template["id"]))
    version_id = f"pv-general-policy-{uuid4().hex[:16]}"
    db.execute(versions.update().where(versions.c.id == current["id"]).values(status="archived", updated_at=stamp))
    db.execute(
        versions.insert().values(
            id=version_id,
            template_id=template["id"],
            version=highest + 1,
            content=content,
            change_note="精简已放开发型限制的通用分镜人物规则",
            status="published",
            created_by="system-migration",
            published_at=stamp,
            created_at=stamp,
            updated_at=stamp,
            deleted_at=None,
        )
    )
    db.execute(templates.update().where(templates.c.id == template["id"]).values(current_version_id=version_id, updated_at=stamp))


def downgrade() -> None:
    raise RuntimeError("保留提示词发布历史，请通过提示词版本管理回滚")
