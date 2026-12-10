from __future__ import annotations

import pytest

from app.storyboard_prompts.contract import _extract_json
from app.storyboard_prompts.line import _validate


def test_storyboard_output_schema_is_strict() -> None:
    humans = [{"id": "a"}]
    valid = _validate({"scenePrompt": "scene", "shotPrompt": "shot", "digitalHumanIds": ["a"]}, source="general", current={"plannedDigitalHumanIds": ["a"]}, allowed_humans=humans)
    assert valid["digitalHumanIds"] == ["a"]
    with pytest.raises(ValueError, match="字段必须严格"):
        _validate(
            {"scenePrompt": "scene", "shotPrompt": "shot", "digitalHumanIds": ["a"], "extra": True},
            source="general",
            current={"plannedDigitalHumanIds": ["a"]},
            allowed_humans=humans,
        )
    with pytest.raises(ValueError, match="不可用角色"):
        _validate({"scenePrompt": "scene", "shotPrompt": "shot", "digitalHumanIds": ["x"]}, source="ass", current={}, allowed_humans=humans)
    with pytest.raises(ValueError, match="预分配人物不一致"):
        _validate({"scenePrompt": "scene", "shotPrompt": "shot", "digitalHumanIds": []}, source="ass", current={"plannedDigitalHumanIds": ["a"]}, allowed_humans=humans)
    # 尾部文字不再报错（_extract_json 宽松解析）
    assert _extract_json('{"scenePrompt":"x"} trailing') == {"scenePrompt": "x"}


def test_storyboard_character_prompt_requires_exact_planned_wardrobe() -> None:
    humans = [{"id": "a", "name": "A"}]
    current = {
        "plannedDigitalHumanIds": ["a"],
        "outline": {"wardrobeByCharacter": {"a": "冬季深蓝羽绒服、羊毛长裤与防滑短靴"}},
    }
    with pytest.raises(ValueError, match="完整服装描写"):
        _validate(
            {"scenePrompt": "雪夜车站", "shotPrompt": "人物缓慢回头", "digitalHumanIds": ["a"]},
            source="general",
            current=current,
            allowed_humans=humans,
        )
    result = _validate(
        {
            "scenePrompt": "雪夜车站",
            "shotPrompt": "人物穿冬季深蓝羽绒服、羊毛长裤与防滑短靴缓慢回头",
            "digitalHumanIds": ["a"],
        },
        source="general",
        current=current,
        allowed_humans=humans,
    )
    assert "冬季深蓝羽绒服" in result["shotPrompt"]


def test_storyboard_character_prompt_allows_punctuation_variation_without_losing_wardrobe() -> None:
    humans = [{"id": "a"}, {"id": "b"}]
    current = {
        "plannedDigitalHumanIds": ["a", "b"],
        "outline": {
            "wardrobeByCharacter": {
                "a": "黑色连帽雨衣，深色工装裤，厚底马丁靴",
                "b": "酒红长大衣，黑色高领毛衣，及踝靴，透明雨伞",
            }
        },
    }

    result = _validate(
        {
            "scenePrompt": "雨夜街道",
            "shotPrompt": "男主穿黑色连帽雨衣、深色工装裤、厚底马丁靴；女主穿酒红长大衣、黑色高领毛衣、及踝靴、透明雨伞。",
            "digitalHumanIds": ["a", "b"],
        },
        source="general",
        current=current,
        allowed_humans=humans,
    )

    assert result["digitalHumanIds"] == ["a", "b"]


def test_extract_json_accepts_fenced_and_padded_output() -> None:
    """LLM 输出的常见噪声（围栏、前导说明、尾部寒暄）都应被宽容解析。"""
    from app.storyboard_prompts.contract import _extract_json

    assert _extract_json('{"a": 1}') == {"a": 1}
    assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert _extract_json('```\n{"a": 1}\n```') == {"a": 1}
    assert _extract_json('好的，以下是结果：{"a": 1}') == {"a": 1}
    assert _extract_json('{"a": 1}\n希望对你有帮助') == {"a": 1}
    assert _extract_json('前言 {"a": 1} 后记 {"b": 2}') == {"a": 1}


def test_extract_json_rejects_non_object_and_garbage() -> None:
    from app.storyboard_prompts.contract import _extract_json

    with pytest.raises(ValueError, match="不是 JSON 对象"):
        _extract_json("[1, 2, 3]")
    with pytest.raises(ValueError, match="不是 JSON 对象"):
        _extract_json('"just a string"')
    with pytest.raises(ValueError, match="不是 JSON 对象"):
        _extract_json("```json\n[1]\n```")
    with pytest.raises(ValueError, match="没有返回可解析"):
        _extract_json("完全不是 JSON 的输出")
    with pytest.raises(ValueError, match="没有返回可解析"):
        _extract_json("")
