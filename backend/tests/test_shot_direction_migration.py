"""Published prompt upgrade preserves custom content, drafts and history."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from app.models import Base, PromptTemplateModel, PromptVersionModel
from app.prompts import DEFAULT_PROMPTS


def test_shot_direction_migration_preserves_history_and_is_idempotent():
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    scripts = ScriptDirectory.from_config(config)
    migration = scripts.get_revision("a8c4e2f6b109").module
    assert len(scripts.get_heads()) == 1
    assert migration.revision in {revision.revision for revision in scripts.walk_revisions()}
    assert migration.down_revision == "e7a3b9c2f104"
    assert "发型可按场景、动作和造型自然调整" in migration.DATA["policy"]
    templates, versions = PromptTemplateModel.__table__, PromptVersionModel.__table__
    engine = sa.create_engine("sqlite:///:memory:")
    stamp = datetime.now(timezone.utc)
    original = "五官、脸型、肤色、年龄感和发型必须严格一致。不得临时改为空镜、替换人物或引入其他人物。保留运营规则：不得泄露隐私。"
    with engine.begin() as conn:
        Base.metadata.create_all(conn, tables=[templates, versions])
        conn.execute(
            templates.insert().values(
                id="t",
                key="story_bible.ass.character_policy",
                name="运营标题",
                engine="llm",
                format="text",
                variables={},
                required_fragments=["严格一致", "不得泄露隐私"],
                current_version_id=None,
                created_at=stamp,
                updated_at=stamp,
            )
        )
        for ident, number, status in [("published", 2, "published"), ("draft", 9, "draft")]:
            conn.execute(
                versions.insert().values(id=ident, template_id="t", version=number, content=original, status=status, change_note="original", created_at=stamp, updated_at=stamp)
            )
        conn.execute(templates.update().values(current_version_id="published"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.upgrade()
        rows = conn.execute(sa.select(versions).order_by(versions.c.version)).mappings().all()
        assert len(rows) == 3
        assert rows[0]["content"] == original and rows[0]["status"] == "archived"
        assert rows[1]["content"] == original and rows[1]["status"] == "draft"
        assert rows[2]["version"] == 10 and rows[2]["status"] == "published"
        assert "不得泄露隐私" in rows[2]["content"]
        assert "年龄感和发型" not in rows[2]["content"]
        assert migration.DATA["policy"] in rows[2]["content"]
        assert all(row["deleted_at"] is None for row in rows)
        template = conn.execute(sa.select(templates)).mappings().one()
        assert template["name"] == "运营标题"
        assert template["current_version_id"] == rows[2]["id"]
        with pytest.raises(RuntimeError, match="Invalid published prompt"):
            migration.transform("storyboard_line.requirements", "{}")
    engine.dispose()


@pytest.mark.parametrize("policy_version", ["historical", "period-hair", "relaxed", "relaxed-period-hair", "custom"])
def test_general_character_policy_migration_preserves_custom_rules_and_history(policy_version):
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    scripts = ScriptDirectory.from_config(config)
    migration = scripts.get_revision("5bc7e2a19d40").module
    relaxed_upgrade = scripts.get_revision("8d1e4c6a72bf").module
    default = DEFAULT_PROMPTS[migration.KEY]
    custom_rule = "拍摄须遵守场地规定。"
    if policy_version == "historical":
        original = migration.LEGACY_BASES[-1] + migration.LEGACY_DIRECTION + custom_rule
    elif policy_version == "period-hair":
        original = migration.LEGACY_BASE_WITH_PERIOD_HAIR + migration.LEGACY_DIRECTION_WITH_PERIOD_HAIR + custom_rule
    elif policy_version == "relaxed":
        original = migration.LEGACY_BASES[-1].replace("肤色、年龄感和发型", "肤色和年龄感", 1) + migration.LEGACY_DIRECTION + custom_rule
    elif policy_version == "relaxed-period-hair":
        original = migration.LEGACY_BASE_WITH_PERIOD_HAIR.replace("肤色、年龄感和发型", "肤色和年龄感", 1) + migration.LEGACY_DIRECTION_WITH_PERIOD_HAIR + custom_rule
    else:
        original = "空镜严禁人物。按自定义规则分配主角。" + custom_rule

    templates, versions = PromptTemplateModel.__table__, PromptVersionModel.__table__
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        Base.metadata.create_all(conn, tables=[templates, versions])
        conn.execute(
            templates.insert().values(
                id="general",
                key=migration.KEY,
                name="通用人物策略",
                required_fragments=[*default["required_fragments"], custom_rule],
            )
        )
        conn.execute(
            versions.insert(),
            [
                {"id": "published", "template_id": "general", "version": 2, "status": "published", "content": original},
                {"id": "draft", "template_id": "general", "version": 9, "status": "draft", "content": custom_rule},
            ],
        )
        conn.execute(templates.update().values(current_version_id="published"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.upgrade()
            relaxed_upgrade.upgrade()
            relaxed_upgrade.upgrade()

        template = conn.execute(sa.select(templates)).mappings().one()
        rows = conn.execute(sa.select(versions).order_by(versions.c.version)).mappings().all()
        assert rows[0]["content"] == original
        assert rows[1]["status"] == "draft" and rows[1]["content"] == custom_rule
        if policy_version == "custom":
            assert len(rows) == 2
            assert template["current_version_id"] == rows[0]["id"]
            assert rows[0]["status"] == "published"
        else:
            assert len(rows) == 3
            assert rows[0]["status"] == "archived"
            assert rows[2]["version"] == 10 and rows[2]["status"] == "published"
            assert rows[2]["content"] == default["content"] + "\n\n" + custom_rule
            assert template["current_version_id"] == rows[2]["id"]
        assert all(fragment in rows[0 if policy_version == "custom" else 2]["content"] for fragment in template["required_fragments"])
    engine.dispose()
