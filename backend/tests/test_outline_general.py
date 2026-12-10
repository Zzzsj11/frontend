from __future__ import annotations

import dataclasses
import json

import pytest
from pydantic import ValidationError

from app import config as app_config
from app.config import settings
from app.schemas import GeneralStoryboardCreate
from app.story_bible import build_general_story_bible, exact_durations
from app.storyboard_prompts.general_outline import generate_general_story_outline
from app.storyboard_prompts.general_structure import _check_general_outline, _check_general_outline_v2


def test_exact_durations_preserve_total_and_provider_limits() -> None:
    durations = exact_durations(31.7, 7)
    assert sum(durations) == pytest.approx(31.7)
    assert all(4 <= value <= 15 for value in durations)


def test_model_durations_preserve_count_and_adjust_only_time() -> None:
    assert exact_durations(60, 5, {"durations": {"min": 6, "max": 10}}) == [10] * 5
    assert exact_durations(20, 5, {"durations": {"min": 6, "max": 10}}) == [6] * 5
    assert exact_durations(60, 5, {"durations": {"min": 4, "max": 15}}) == [12] * 5
    caps = {"durationOptions": [4, 8]}
    values = exact_durations(31, 5, caps)
    assert len(values) == 5 and set(values) <= {4, 8} and sum(values) == 32
    assert exact_durations(sum(values), 5, caps) == values
    with pytest.raises(ValueError, match="没有可用"):
        exact_durations(60, 5, {"durationOptions": [20]})


@pytest.mark.parametrize("kind", ["general", "general/random"])
def test_general_creation_applies_model_duration_before_outline(client, kind) -> None:
    project = client.post("/api/projects", json={"name": "Model duration planning"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/storyboards/{kind}",
        json={
            "genre": "流行歌曲",
            "season": "summer",
            "gender": "女",
            "age_group": "young",
            "visual_style": "cinematic",
            "empty_shot_count": 5,
            "character_shot_count": 0,
            "total_duration": 60,
            "video_model": "gemini-omni-1.1-flash-preview-all-in-one",
            "resolution": "720p",
            "extra_requirement": "保留场景内容",
            "digital_human_ids": [],
        },
    )
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["totalDuration"] == 50
    assert result["storyboardConfig"]["total_duration"] == 50
    assert result["storyboardConfig"]["extra_requirement"] == "保留场景内容"
    assert len(result["lines"]) == 5
    assert all(line["plannedDuration"] == 10 and line["shotOptions"]["duration"] == 10 for line in result["lines"])


def test_general_outline_rejects_changed_shot_type_quota() -> None:
    def shot(index: int, shot_type: str) -> dict:
        return {
            "index": index,
            "shotType": shot_type,
            "outlineScene": "雨夜街道",
            "outlineShot": "人物缓慢走近" if shot_type == "character" else "雨滴落在路面",
            "requiredCharacterIds": ["human-1"] if shot_type == "character" else [],
            "intent": "推进叙事",
            "characterAction": "缓慢行走" if shot_type == "character" else "霓虹倒影变化",
            "emotionalFocus": "克制",
            "cameraPurpose": "建立空间",
        }

    body = {
        "shots": [shot(0, "empty"), shot(1, "empty"), shot(2, "character")],
        "wardrobeGroups": [
            {
                "groupIndex": 0,
                "shotStart": 0,
                "shotEnd": 2,
                "visualIntent": "冷蓝雨夜、克制疏离",
                "wardrobeByCharacter": {"human-1": "深蓝防水风衣、灰色针织衫、黑色长裤与皮靴"},
            }
        ],
    }

    with pytest.raises(ValueError, match="镜头类型配额不一致"):
        _check_general_outline(body, expected_count=3, empty_count=1, character_count=2, role_ids=["human-1"])
    with pytest.raises(ValueError, match="28–105"):
        exact_durations(10, 7)


def test_general_outline_v2_expands_compact_decisions() -> None:
    body = {
        "shots": [
            {"i": 0, "t": "e", "s": "雨夜街道", "b": "建立", "c": [], "a": "雨滴落地", "e": "孤独", "m": "广角静止"},
            {"i": 1, "t": "c", "s": "车站站台", "b": "推进", "c": ["human-1"], "a": "人物回望", "e": "克制", "m": "中景推近"},
        ],
        "wardrobeGroups": [
            {
                "groupIndex": 0,
                "shotStart": 0,
                "shotEnd": 1,
                "visualIntent": "冷蓝雨夜、克制疏离",
                "wardrobeByCharacter": {"human-1": "深蓝防水风衣、灰色针织衫、黑色长裤与皮靴"},
            }
        ],
    }
    result = _check_general_outline_v2(body, expected_count=2, empty_count=1, character_count=1, role_ids=["human-1"])
    assert result["shots"][1]["outlineScene"] == "车站站台"
    assert result["shots"][1]["outlineShot"] == "人物回望；中景推近"
    assert result["shots"][1]["wardrobeGroupIndex"] == 0
    assert result["shots"][1]["wardrobeIntent"] == "冷蓝雨夜、克制疏离"
    assert result["shots"][1]["wardrobeByCharacter"]["human-1"].startswith("深蓝")
    assert result["shots"][0]["wardrobeByCharacter"] == {}


def test_general_outline_v2_requires_atmosphere_matched_three_shot_wardrobe_groups() -> None:
    shots = [{"i": index, "t": "c", "s": f"场景{index + 1}", "b": "推进", "c": ["human-1"], "a": "人物前行", "e": "坚定", "m": "中景跟拍"} for index in range(7)]
    groups = [
        {
            "groupIndex": 0,
            "shotStart": 0,
            "shotEnd": 2,
            "visualIntent": "晨雾低饱和、安静启程",
            "wardrobeByCharacter": {"human-1": "浅灰亚麻外套、白衬衫、卡其长裤与棕色短靴"},
        },
        {
            "groupIndex": 1,
            "shotStart": 3,
            "shotEnd": 5,
            "visualIntent": "夕阳暖金、情绪升温",
            "wardrobeByCharacter": {"human-1": "焦糖色麂皮夹克、米色针织衫、深棕长裤与皮鞋"},
        },
        {
            "groupIndex": 2,
            "shotStart": 6,
            "shotEnd": 6,
            "visualIntent": "深夜冷蓝、克制收束",
            "wardrobeByCharacter": {"human-1": "藏蓝羊毛大衣、炭灰高领衫、黑色长裤与皮靴"},
        },
    ]
    result = _check_general_outline_v2(
        {"shots": shots, "wardrobeGroups": groups},
        expected_count=7,
        empty_count=0,
        character_count=7,
        role_ids=["human-1"],
    )
    assert [result["shots"][index]["wardrobeGroupIndex"] for index in (0, 3, 6)] == [0, 1, 2]
    assert result["shots"][5]["wardrobeByCharacter"]["human-1"].startswith("焦糖色")

    repeated = [groups[0], {**groups[1], "wardrobeByCharacter": groups[0]["wardrobeByCharacter"]}, groups[2]]
    with pytest.raises(ValueError, match="相邻服装组"):
        _check_general_outline_v2(
            {"shots": shots, "wardrobeGroups": repeated},
            expected_count=7,
            empty_count=0,
            character_count=7,
            role_ids=["human-1"],
        )


@pytest.mark.asyncio
async def test_general_outline_v2_uses_one_compact_call(monkeypatch) -> None:

    monkeypatch.setattr(app_config, "settings", dataclasses.replace(settings, outline_protocol_version="v2", llm_api_key="test"))
    calls = []

    async def fake_call(_client, _messages, max_tokens, **kwargs):
        calls.append((max_tokens, kwargs["operation"]))
        return json.dumps(
            {
                "shots": [
                    {"i": 0, "t": "e", "s": "海岸", "b": "建立", "c": [], "a": "浪花起伏", "e": "平静", "m": "广角横移"},
                    {"i": 1, "t": "c", "s": "公路", "b": "推进", "c": [], "a": "陌生人物前行", "e": "自由", "m": "中景跟拍"},
                ]
            },
            ensure_ascii=False,
        )

    result = await generate_general_story_outline(
        config={"genre": "流行", "empty_shot_count": 1, "character_shot_count": 1, "total_duration": 10},
        selected_humans=[],
        call_override=fake_call,
    )
    assert calls == [(3400, "general_story_outline_v2")]
    assert result["protocolVersion"] == "v2"


@pytest.mark.asyncio
async def test_general_outline_v1_switch_keeps_legacy_protocol(monkeypatch) -> None:

    monkeypatch.setattr(app_config, "settings", dataclasses.replace(settings, outline_protocol_version="v1", llm_api_key="test"))

    async def fake_call(_client, _messages, _max_tokens, **_kwargs):
        return json.dumps(
            {
                "shots": [
                    {
                        "index": 0,
                        "shotType": "empty",
                        "outlineScene": "海岸",
                        "outlineShot": "浪花起伏",
                        "requiredCharacterIds": [],
                        "intent": "建立",
                        "characterAction": "浪花起伏",
                        "emotionalFocus": "平静",
                        "cameraPurpose": "广角横移",
                    }
                ]
            },
            ensure_ascii=False,
        )

    result = await generate_general_story_outline(
        config={"genre": "流行", "empty_shot_count": 1, "character_shot_count": 0, "total_duration": 5},
        selected_humans=[],
        call_override=fake_call,
    )
    assert result["protocolVersion"] == "v1"


def test_general_storyboard_rejects_character_shots_without_cast(client) -> None:
    project = client.post("/api/projects", json={"name": "General validation"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/storyboards/general",
        json={
            "genre": "流行歌曲",
            "secondary_category": "爱情消极",
            "season": "summer",
            "gender": "女",
            "age_group": "young",
            "visual_style": "cinematic",
            "empty_shot_count": 0,
            "character_shot_count": 2,
            "total_duration": 10,
            "digital_human_ids": [],
        },
    )
    assert response.status_code == 422
    assert "必须手动选择" in response.json()["detail"]


def test_general_storyboard_leaves_cast_empty_when_optional_and_not_selected(client) -> None:
    project = client.post("/api/projects", json={"name": "Optional cast"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/storyboards/general",
        json={
            "genre": "流行歌曲",
            "secondary_category": "通用积极",
            "tertiary_category": "生活",
            "season": "秋",
            "gender": "男女",
            "age_group": "青年",
            "visual_style": "电影写实",
            "empty_shot_count": 1,
            "character_shot_count": 1,
            "total_duration": 10,
            "digital_human_ids": [],
        },
    )
    assert response.status_code == 201
    result = response.json()
    assert result["cast"] == []
    assert result["storyboardConfig"]["cast_selection_mode"] == "none"
    assert result["storyboardConfig"]["cast_policy"] == "optional_random"


@pytest.mark.parametrize("ending", ["", "。  "])
def test_random_general_storyboard_skips_outline_and_builds_shot_type_prompts(client, ending: str) -> None:
    project = client.post("/api/projects", json={"name": "Random general"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/storyboards/general/random",
        json={
            "genre": "流行歌曲",
            "secondary_category": "通用积极",
            "tertiary_category": "生活",
            "empty_shot_count": 1,
            "character_shot_count": 2,
            "total_duration": 15,
            "ratio": "16:9",
            "resolution": "480p",
            "video_model": "doubao-seedance-2.0-all-in-one",
            "extra_requirement": f"夏日公路旅行{ending}",
        },
    )
    assert response.status_code == 201
    result = response.json()
    assert result["cast"] == []
    assert len(result["lines"]) == 3
    assert [line["shotType"] for line in result["lines"]].count("empty") == 1
    assert [line["shotType"] for line in result["lines"]].count("character") == 2
    assert {line["generationStatus"] for line in result["lines"]} == {"succeeded"}
    empty_prompt = next(line["shotPrompt"] for line in result["lines"] if line["shotType"] == "empty")
    character_prompts = [line["shotPrompt"] for line in result["lines"] if line["shotType"] == "character"]
    assert "流行歌曲 / 通用积极 / 生活" in empty_prompt
    assert "生成规模" not in empty_prompt
    assert "16:9" not in empty_prompt
    assert "480p" not in empty_prompt
    assert "额外要求：夏日公路旅行。【空镜】" in empty_prompt
    assert "不得出现人物" in empty_prompt
    assert character_prompts == ["音乐属性：流行歌曲 / 通用积极 / 生活。额外要求：夏日公路旅行。【随机生成】"] * 2
    assert all("【人物镜*" not in prompt and "【主角：" not in prompt for prompt in character_prompts)
    assert all("发型" not in prompt and "服装" not in prompt and "演员" not in prompt for prompt in character_prompts)
    character_lines = [line for line in result["lines"] if line["shotType"] == "character"]
    assert all("characterComposition" not in line["shotOptions"] for line in character_lines)
    assert all(line["shotOptions"]["ratio"] == "16:9" for line in result["lines"])
    assert all(line["shotOptions"]["resolution"] == "480p" for line in result["lines"])
    task = client.get(f"/api/tasks/{result['taskId']}").json()
    assert task["storyboardType"] == "general_random"
    assert task["status"] == "ready"
    assert task["storyboardConfig"]["outlineSkipped"] is True
    assert task["storyboardConfig"]["character_prompt_policy"] == "video_model_random_v3"


def test_random_general_storyboard_creates_ten_child_tasks_concurrently(client) -> None:
    project = client.post("/api/projects", json={"name": "Random groups"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/storyboards/general/random",
        json={
            "genre": "流行歌曲",
            "empty_shot_count": 1,
            "character_shot_count": 1,
            "group_count": 10,
            "total_duration": 10,
        },
    )
    assert response.status_code == 201
    result = response.json()
    assert result["groupCount"] == 10
    assert len(result["tasks"]) == 10
    assert len({task["taskId"] for task in result["tasks"]}) == 10
    assert [task["storyboardConfig"]["group_index"] for task in result["tasks"]] == list(range(1, 11))
    assert all(len(task["lines"]) == 2 for task in result["tasks"])


def test_general_storyboard_rejects_more_than_one_hundred_shots(client) -> None:
    project = client.post("/api/projects", json={"name": "Too many shots"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/storyboards/general/random",
        json={
            "genre": "流行歌曲",
            "empty_shot_count": 4,
            "character_shot_count": 97,
            "total_duration": 1010,
        },
    )
    assert response.status_code == 422


def test_general_storyboard_enforces_four_to_fifteen_seconds_per_shot(client) -> None:
    project = client.post("/api/projects", json={"name": "Duration validation"}).json()
    base = {
        "genre": "流行歌曲",
        "secondary_category": "爱情消极",
        "season": "summer",
        "gender": "女",
        "age_group": "young",
        "visual_style": "cinematic",
        "empty_shot_count": 2,
        "character_shot_count": 0,
        "digital_human_ids": [],
    }
    too_short = client.post(
        f"/api/projects/{project['id']}/storyboards/general",
        json={**base, "total_duration": 7},
    )
    assert too_short.status_code == 422
    assert "8–30" in too_short.json()["detail"]

    too_long = client.post(
        f"/api/projects/{project['id']}/storyboards/general",
        json={**base, "total_duration": 31},
    )
    assert too_long.status_code == 422
    assert "8–30" in too_long.json()["detail"]

    valid = client.post(
        f"/api/projects/{project['id']}/storyboards/general",
        json={**base, "total_duration": 8},
    )
    assert valid.status_code == 201
    task = client.get(f"/api/tasks/{valid.json()['taskId']}").json()
    assert task["storyboardConfig"]["resolution"] == "720p"
    assert task["storyboardConfig"]["image_model"] == "nano-banana-2.1-all-in-one"
    assert task["storyboardConfig"]["video_model"] == "doubao-seedance-2.0-all-in-one"
    assert all(line["shotOptions"]["resolution"] == "720p" for line in task["lines"])


def test_general_storyboard_create_allows_missing_secondary_category() -> None:
    """戏曲、中文喊麦等无下级分类的曲风：secondary_category 允许缺省不填。"""
    payload = GeneralStoryboardCreate(
        genre="戏曲",
        season="通用",
        gender="女",
        age_group="青年",
        visual_style="国风",
        empty_shot_count=1,
        character_shot_count=1,
        total_duration=8,
    )
    assert payload.secondary_category is None


async def test_general_story_bible_logline_skips_empty_secondary_category() -> None:
    """无二级分类时 logline 不得拼出空段（「戏曲 /  风格」式脏文案）。"""
    bible = await build_general_story_bible(
        config={"genre": "戏曲", "gender": "女", "season": "通用"},
        shots=[],
        durations=[],
    )
    assert bible["logline"].startswith("戏曲 风格的完整 MV 视觉弧光")
    assert " / " not in bible["logline"]


async def test_general_story_bible_logline_joins_present_categories() -> None:
    """二级分类存在时保持「一级 / 二级」拼接。"""
    bible = await build_general_story_bible(
        config={"genre": "流行歌曲", "secondary_category": "爱情消极", "gender": "女", "season": "秋"},
        shots=[],
        durations=[],
    )
    assert bible["logline"].startswith("流行歌曲 / 爱情消极 风格的完整 MV 视觉弧光")


@pytest.mark.parametrize("random_mode", [False, True])
def test_general_storyboard_accepts_100_shots_and_groups_but_rejects_101(random_mode):
    from app.schemas import RandomGeneralStoryboardCreate

    schema = RandomGeneralStoryboardCreate if random_mode else GeneralStoryboardCreate
    payload = dict(genre="流行", season="秋", gender="女", age_group="青年", visual_style="写实", empty_shot_count=5, character_shot_count=95, group_count=100, total_duration=1000)
    assert schema(**payload).character_shot_count == 95
    with pytest.raises(ValidationError, match="最多生成 100"):
        schema(**{**payload, "character_shot_count": 96})
    with pytest.raises(ValidationError):
        schema(**{**payload, "group_count": 101})
