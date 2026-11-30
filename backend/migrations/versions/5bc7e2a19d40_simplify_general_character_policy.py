"""Publish the concise general storyboard character policy."""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "5bc7e2a19d40"
down_revision = "48ad01b67c82"
branch_labels = depends_on = None

KEY = "story_bible.general.character_policy"
DATA_DIR = Path(__file__).parents[1] / "data"
LEGACY_BASES = json.loads((DATA_DIR / "headshot-prompts-20260922.json").read_text())[KEY]["replacements"][0]
LEGACY_BASE_WITH_PERIOD_HAIR = LEGACY_BASES[-1].replace(
    "不得从头肩照",
    "发型与发饰须按用户要求和剧情年代设计，古代场景不得直接沿用参考照的现代发型；不得从头肩照",
    1,
)
LEGACY_DIRECTION = json.loads((DATA_DIR / "shot-direction-20260923.json").read_text())["policy"]
LEGACY_DIRECTION_WITH_PERIOD_HAIR = (
    "人物镜保持主角面部身份与叙事重点，发型、发饰必须优先按用户要求、剧情年代和角色身份重新设计，同一连续场景保持一致；"
    "古代场景采用符合该时代的束发、发髻或相应发式，参考照片中的现代短发、刘海、烫染与造型不构成身份约束；"
    "允许合理的路人、观众或陪衬人物，不替换指定主角。除非用户明确要求，不得默认写入“发型不变”“无其他人物”“仅此一人出镜”等限制；"
    "人数标签仅描述主角人数，不限制背景人物。空镜仍不得出现人物。"
)
POLICY = (
    "空镜严禁人物出镜。有人的镜头，提示词要写清楚穿什么。路人、观众可以按剧情出镜，人数标签只算主角。\n\n"
    "选了主角，五官、脸型、肤色和年龄感要前后一致。人物镜按大纲安排主角。参考照只用来看脸，"
    "衣服、背景和排版都不用照搬，也别从头肩照猜身材，或从照片猜人物的职业和年代。"
    "发型和发饰按你的要求、剧情年代和角色来设计，同一场戏里要接得上。儿童和卡通人物保留原来的年龄感和形象。"
    "没选人物时，每个人物镜头可以单独安排人物和穿着。"
)


def _simplify(content: str) -> str:
    # 只替换已知的系统段落，保留运营加写或改写的内容。
    for base in (*LEGACY_BASES, LEGACY_BASE_WITH_PERIOD_HAIR):
        if content.count(base) == 1:
            content = content.replace(base, POLICY + "\n\n", 1)
            for direction in (LEGACY_DIRECTION, LEGACY_DIRECTION_WITH_PERIOD_HAIR):
                content = content.replace(direction, "", 1)
            return content.strip()
    return content


def upgrade() -> None:
    db = op.get_bind()
    templates = sa.Table("prompt_templates", sa.MetaData(), autoload_with=db)
    versions = sa.Table("prompt_versions", sa.MetaData(), autoload_with=db)
    template = db.execute(sa.select(templates).where(templates.c.key == KEY, templates.c.deleted_at.is_(None)).with_for_update()).mappings().one_or_none()
    if not template or not template["current_version_id"]:
        return
    current = (
        db.execute(
            sa.select(versions).where(
                versions.c.id == template["current_version_id"],
                versions.c.deleted_at.is_(None),
                versions.c.status == "published",
            )
        )
        .mappings()
        .one_or_none()
    )
    if not current:
        return
    content = _simplify(current["content"])
    if content == current["content"] or any(fragment not in content for fragment in template["required_fragments"] or []):
        return

    stamp = datetime.now(timezone.utc)
    highest = db.scalar(sa.select(sa.func.max(versions.c.version)).where(versions.c.template_id == template["id"]))
    version_id = f"pv-general-policy-{uuid.uuid4().hex[:16]}"
    db.execute(versions.update().where(versions.c.id == current["id"]).values(status="archived", updated_at=stamp))
    db.execute(
        versions.insert().values(
            id=version_id,
            template_id=template["id"],
            version=highest + 1,
            content=content,
            change_note="精简通用分镜人物规则，沿用空镜校验并保留运营规则",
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
