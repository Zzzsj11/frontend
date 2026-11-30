from __future__ import annotations

import dataclasses
import json

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.ass_storyboard import AssCue, group_cues
from app.config import settings
from app.database import session_factory
from app.domain import uid
from app.media_constraints import normalize_video_duration
from app.models import (
    DigitalHumanModel,
    GenerationJobModel,
    ProjectCastModel,
    ProjectModel,
    ProjectTaskModel,
    StoryboardLineModel,
    UserModel,
)
from app.schemas import GeneralStoryboardCreate, VideoGenerationCreate
from app.story_bible import build_ass_story_bible, build_general_story_bible, exact_durations
from app.storyboard_prompt import (
    _assign_scene_segments,
    _check_general_outline,
    _check_general_outline_v2,
    _check_scene_plan,
    _check_segment_body,
    _extract_json,
    _placeholder_shot,
    _validate,
    finalize_shot_durations,
    generate_ass_story_outline,
    generate_general_story_outline,
)
from app.video_prompt_policy import compile_content_safety_retry_prompt, compile_general_random_provider_prompt


def test_general_random_provider_prompt_neutralizes_sensitive_category_labels() -> None:
    source = "音乐属性：红歌 / 歌颂祖国。额外要求：适合国庆期间播放的。【随机生成】"

    compiled, changed = compile_general_random_provider_prompt(source, shot_type="character", shot_index=1)

    assert changed is True
    assert all(term not in compiled for term in ("红歌", "歌颂祖国", "国庆"))
    assert "现实政治人物" in compiled
    assert "普通" in compiled


def test_general_random_provider_prompt_keeps_unrelated_prompt_unchanged() -> None:
    source = "雨夜车站里，一个青年安静等待，镜头缓慢推进。"

    assert compile_general_random_provider_prompt(source, shot_type="character", shot_index=0) == (source, False)


def test_content_safety_retry_prompt_is_stricter_and_rotates_visual_motif() -> None:
    source = "音乐属性：红歌 / 歌颂祖国，适合国庆期间播放。"

    retried = compile_content_safety_retry_prompt(source, shot_type="empty", shot_index=0)

    assert all(term not in retried for term in ("红歌", "歌颂祖国", "国庆"))
    assert "【合规重试】" in retried
    assert "不得出现旗帜" in retried


def make_outline(segments, empty_indexes=(), role_ids=("a",)):
    location_count = max(1, (len(segments) + 1) // 2)
    locations = [{"id": f"place-{index}", "name": f"场景 {index}", "purpose": "推进叙事"} for index in range(location_count)]
    shots = []
    for index, segment in enumerate(segments):
        is_empty = index in empty_indexes
        gap_after = 0.0
        if index + 1 < len(segments):
            gap_after = round(max(0.0, float(segments[index + 1].get("start") or 0) - float(segment.get("end") or 0)), 2)
        shots.append(
            {
                "index": index,
                "shotType": "empty" if is_empty else "character",
                "intent": f"intent {index}",
                "requiredCharacterIds": [] if is_empty else list(role_ids),
                "locationId": locations[min(index // 2, location_count - 1)]["id"],
                "locationChange": index % 2 == 0,
                "characterAction": "无人环境变化" if is_empty else "人物回应歌词",
                "emotionalFocus": "克制",
                "cameraPurpose": "推进叙事",
                "motifIds": ["s1.rain"] if index < 2 else [],
                "gapAfterAllocation": "current" if 0 < gap_after <= 2 else "none",
                "sceneIndex": min(index // 2, location_count - 1),
                "outlineStatus": "ready",
            }
        )
    return {
        "globalVisual": {
            "visualStyle": "电影写实",
            "colorPalette": "冷蓝",
            "lighting": "统一夜景",
            "weather": "细雨",
            "timeOfDay": "夜晚",
            "continuityRules": ["服装不变"],
        },
        "locations": locations,
        "motifs": [{"id": "s1.rain", "name": "雨", "meaning": "克制", "maxAppearances": 3}],
        "scenePlan": [
            {
                "sceneIndex": 0,
                "locationId": "place-0",
                "lineStart": 0,
                "lineEnd": 1,
                "locationName": "场景 0",
                "mood": "静",
                "emotion": "克制",
                "visualTone": "冷",
                "narrativePurpose": "铺垫",
            }
        ],
        "failedSegments": [],
        "shots": shots,
    }


def make_scene(line_start, line_end, name="雨夜街道", wardrobe=None):
    return {
        "lineStart": line_start,
        "lineEnd": line_end,
        "locationName": name,
        "mood": "潮湿安静",
        "emotion": "克制",
        "visualTone": "冷蓝夜景",
        "narrativePurpose": "推进叙事",
        "wardrobeByCharacter": wardrobe or {},
    }


def make_segment_shot(index, shot_type="character", role_ids=("a",), **overrides):
    shot = {
        "index": index,
        "shotType": shot_type,
        "intent": f"意图 {index}",
        "requiredCharacterIds": list(role_ids) if shot_type == "character" else [],
        "characterAction": "人物回应歌词" if shot_type == "character" else "无人环境变化",
        "emotionalFocus": "克制",
        "cameraPurpose": "推进叙事",
        "motifIds": [],
        "gapAfterAllocation": "none",
    }
    shot.update(overrides)
    return shot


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
    from app import storyboard_prompt

    monkeypatch.setattr(storyboard_prompt, "settings", dataclasses.replace(settings, outline_protocol_version="v2", llm_api_key="test"))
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
    from app import storyboard_prompt

    monkeypatch.setattr(storyboard_prompt, "settings", dataclasses.replace(settings, outline_protocol_version="v1", llm_api_key="test"))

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


@pytest.mark.asyncio
async def test_ass_outline_v2_has_one_plan_and_one_full_song_shot_stage(monkeypatch) -> None:
    from app import storyboard_prompt

    monkeypatch.setattr(storyboard_prompt, "settings", dataclasses.replace(settings, outline_protocol_version="v2", llm_api_key="test"))
    stages = []
    progress_events = []

    async def fake_plan(*_args, **_kwargs):
        stages.append("plan")
        return {
            "globalVisual": {"visualStyle": "电影", "colorPalette": "蓝", "lighting": "柔光", "weather": "晴", "timeOfDay": "夜", "continuityRules": []},
            "scenes": [make_scene(0, 0, "海边", {"human-1": "白色风衣"}), make_scene(1, 1, "公路", {"human-1": "蓝色夹克"})],
        }

    async def fake_call(_client, _messages, _max_tokens, **kwargs):
        stages.append(kwargs["operation"])
        return json.dumps(
            {
                "shots": [
                    {"i": 0, "t": "c", "b": "建立", "c": ["human-1"], "a": "人物眺望", "e": "克制", "m": "中景推近"},
                    {"i": 1, "t": "c", "b": "推进", "c": ["human-1"], "a": "人物奔跑", "e": "释放", "m": "广角跟拍"},
                ]
            },
            ensure_ascii=False,
        )

    async def capture_progress(progress):
        progress_events.append(progress)

    monkeypatch.setattr(storyboard_prompt, "_plan_ass_scenes", fake_plan)
    monkeypatch.setattr(storyboard_prompt, "_call", fake_call)
    result = await generate_ass_story_outline(
        segments=[
            {"index": 0, "start": 0, "end": 5, "lyrics": "第一句", "segmentType": "lyric"},
            {"index": 1, "start": 5, "end": 10, "lyrics": "第二句", "segmentType": "lyric"},
        ],
        emotion={},
        selected_humans=[{"id": "human-1", "name": "女主"}],
        extra_requirement="",
        on_progress=capture_progress,
    )
    assert stages == ["plan", "ass_shots_v2"]
    assert result["protocolVersion"] == "v2"
    assert [shot["sceneIndex"] for shot in result["shots"]] == [0, 1]
    assert [(item["phase"], item.get("stagesDone"), item.get("stagesTotal")) for item in progress_events] == [
        ("planning", 0, 2),
        ("shots", 1, 2),
        ("shots", 2, 2),
    ]


@pytest.mark.asyncio
async def test_ass_outline_timeout_preserves_completed_stage_usage(monkeypatch) -> None:
    from app import storyboard_prompt

    monkeypatch.setattr(storyboard_prompt, "settings", dataclasses.replace(settings, outline_protocol_version="v2", llm_api_key="test"))
    completed_call = {"operation": "ass_scene_plan", "model": "gpt-6.1-sol-all-in-one", "usage": {"input_tokens": 42, "output_tokens": 8}}

    async def fake_plan(*_args, **kwargs):
        kwargs["usage_records"].append(completed_call)
        return {"globalVisual": {}, "scenes": [make_scene(0, 0, "海边", {"human-1": "白色风衣"}), make_scene(1, 1, "公路", {"human-1": "蓝色夹克"})]}

    async def fake_shots(*_args, **kwargs):
        kwargs["usage_records"].append({"operation": "ass_shots_v2", "status": "error", "requestMessages": [{"role": "user", "content": "请求"}]})
        raise TimeoutError("平台响应晚于客户端等待上限")

    monkeypatch.setattr(storyboard_prompt, "_plan_ass_scenes", fake_plan)
    monkeypatch.setattr(storyboard_prompt, "_generate_ass_shots_v2", fake_shots)
    with pytest.raises(storyboard_prompt.StoryboardPromptError) as error:
        await generate_ass_story_outline(
            segments=[
                {"index": 0, "start": 0, "end": 5, "lyrics": "第一句", "segmentType": "lyric"},
                {"index": 1, "start": 5, "end": 10, "lyrics": "第二句", "segmentType": "lyric"},
            ],
            emotion={},
            selected_humans=[{"id": "human-1", "name": "女主"}],
            extra_requirement="",
        )
    assert error.value.usage_records[0] == completed_call
    assert error.value.usage_records[1]["operation"] == "ass_shots_v2"
    assert error.value.usage == {"input_tokens": 42, "output_tokens": 8}


def test_ass_timeline_splits_gaps_with_two_part_rule_and_chinese_labels() -> None:
    segments = group_cues([AssCue(21.88, 25.0, "第一句"), AssCue(50.0, 53.0, "第二句")])
    assert [item["segmentType"] for item in segments] == ["intro", "intro", "lyric", "interlude", "interlude", "lyric", "outro"]
    assert [item["timelineLabel"] for item in segments] == ["前奏一", "前奏二", "第一句", "间奏一", "间奏二", "第二句", "尾奏"]
    assert (segments[0]["start"], segments[0]["end"]) == (0.0, 11.0)
    assert (segments[1]["start"], segments[1]["end"]) == (11.0, 21.88)
    assert (segments[3]["start"], segments[3]["end"]) == (25.0, 38.0)
    assert (segments[4]["start"], segments[4]["end"]) == (38.0, 50.0)
    assert segments[-1]["start"] == 53.0 and segments[-1]["end"] == 63.0
    assert [item["index"] for item in segments] == list(range(7))


def test_ass_timeline_keeps_short_gaps_single_and_splits_beyond_thirty_seconds() -> None:
    segments = group_cues([AssCue(5.0, 8.0, "A"), AssCue(48.0, 51.0, "B"), AssCue(60.0, 62.0, "C")])
    labels = [item["timelineLabel"] for item in segments]
    assert labels == ["前奏", "A", "间奏一", "间奏二", "间奏三", "B", "间奏", "C", "尾奏"]
    structural = [item for item in segments if item["segmentType"] != "lyric"]
    assert all(item["end"] - item["start"] <= 15 for item in structural)
    middle = [item for item in segments if item["timelineLabel"].startswith("间奏") and item["start"] >= 8.0 and item["end"] <= 48.0]
    assert len(middle) == 3
    assert sum(item["end"] - item["start"] for item in middle) == pytest.approx(40.0)


def test_ass_timeline_merges_consecutive_short_lyrics_without_crossing_interlude() -> None:
    segments = group_cues(
        [
            AssCue(0, 4, "第一句"),
            AssCue(4, 8, "第二句"),
            AssCue(8, 12, "第三句"),
            AssCue(15, 19, "第四句"),
            AssCue(19, 24, "第五句"),
        ]
    )
    lyrics = [item for item in segments if item["segmentType"] == "lyric"]
    assert [(item["start"], item["end"], item["lyrics"]) for item in lyrics] == [
        (0, 8, "第一句 第二句"),
        (8, 12, "第三句"),
        (15, 24, "第四句 第五句"),
    ]
    assert any(item["segmentType"] == "interlude" and item["start"] == 12 for item in segments)


def test_scene_plan_requires_exact_count_and_full_coverage() -> None:
    global_visual = {
        "visualStyle": "电影写实",
        "colorPalette": "冷蓝",
        "lighting": "夜景",
        "weather": "雨",
        "timeOfDay": "夜",
        "continuityRules": ["服装不变"],
    }
    scenes = [make_scene(0, 7), make_scene(8, 15, "天台"), make_scene(16, 23, "海边"), make_scene(24, 31, "车站"), make_scene(32, 38, "房间")]
    assert _check_scene_plan({"globalVisual": global_visual, "scenes": scenes}, lyric_count=39, expected_scenes=5)["scenes"][0]["lineEnd"] == 7
    with pytest.raises(ValueError, match="必须规划 5 个大场景"):
        _check_scene_plan({"globalVisual": global_visual, "scenes": scenes[:4]}, lyric_count=39, expected_scenes=5)
    overlapped = [dict(scene) for scene in scenes]
    overlapped[1] = {**overlapped[1], "lineStart": 7}
    with pytest.raises(ValueError, match="连续覆盖"):
        _check_scene_plan({"globalVisual": global_visual, "scenes": overlapped}, lyric_count=39, expected_scenes=5)
    missing_tail = [dict(scene) for scene in scenes]
    missing_tail[-1] = {**missing_tail[-1], "lineEnd": 36}
    with pytest.raises(ValueError, match="连续覆盖"):
        _check_scene_plan({"globalVisual": global_visual, "scenes": missing_tail}, lyric_count=39, expected_scenes=5)


def test_scene_plan_requires_distinct_wardrobe_for_each_big_scene() -> None:
    global_visual = {
        "visualStyle": "电影写实",
        "colorPalette": "冷蓝",
        "lighting": "夜景",
        "weather": "雨",
        "timeOfDay": "夜",
        "continuityRules": ["面部一致、按场景换装"],
    }
    scenes = [
        make_scene(0, 0, wardrobe={"a": "黑色风衣、白衬衫、皮靴"}),
        make_scene(1, 1, "天台", wardrobe={"a": "米色针织衫、深蓝长裤、运动鞋"}),
    ]
    normalized = _check_scene_plan({"globalVisual": global_visual, "scenes": scenes}, lyric_count=2, expected_scenes=2, role_ids=["a"])
    assert normalized["scenes"][1]["wardrobeByCharacter"]["a"].startswith("米色")
    repeated = [scenes[0], {**scenes[1], "wardrobeByCharacter": scenes[0]["wardrobeByCharacter"]}]
    with pytest.raises(ValueError, match="必须更换明显不同"):
        _check_scene_plan({"globalVisual": global_visual, "scenes": repeated}, lyric_count=2, expected_scenes=2, role_ids=["a"])

    changes_inside_scene = [
        make_scene(0, 0, wardrobe={"a": "室内穿浅色睡衣；出门后换成白衬衫与牛仔裤"}),
        scenes[1],
    ]
    with pytest.raises(ValueError, match="不得描述场景内换装"):
        _check_scene_plan(
            {"globalVisual": global_visual, "scenes": changes_inside_scene},
            lyric_count=2,
            expected_scenes=2,
            role_ids=["a"],
        )


def test_segment_body_checks_structure_and_repairs_minor_issues() -> None:
    scene_segments = [
        {"segmentType": "intro", "start": 0.0, "end": 11.0},
        {"segmentType": "lyric", "start": 11.0, "end": 14.0},
        {"segmentType": "lyric", "start": 17.0, "end": 19.0},
    ]
    body = {
        "motifs": [{"id": "rain", "name": "雨", "meaning": "压抑", "maxAppearances": 2}],
        "shots": [
            make_segment_shot(0, "empty"),
            make_segment_shot(1, "character", ("a", "ghost"), motifIds=["rain", "unknown"], gapAfterAllocation="current"),
            make_segment_shot(2, "character", ("a",), gapAfterAllocation="bogus"),
        ],
    }
    normalized = _check_segment_body(body, segment_count=3, role_ids=["a", "b"], scene_index=0, scene_segments=scene_segments)
    assert normalized["motifs"][0]["id"] == "s1.rain"
    assert normalized["shots"][1]["requiredCharacterIds"] == ["a"]
    assert normalized["shots"][1]["motifIds"] == ["s1.rain"]
    assert normalized["shots"][1]["gapAfterAllocation"] == "none"
    assert normalized["shots"][2]["gapAfterAllocation"] == "none"
    with pytest.raises(ValueError, match="必须包含 3 条"):
        _check_segment_body({**body, "shots": body["shots"][:2]}, segment_count=3, role_ids=["a"], scene_index=0, scene_segments=scene_segments)
    with pytest.raises(ValueError, match="无人空镜"):
        _check_segment_body(
            {**body, "shots": [make_segment_shot(0, "character", ("a",))] + body["shots"][1:]}, segment_count=3, role_ids=["a"], scene_index=0, scene_segments=scene_segments
        )
    with pytest.raises(ValueError, match="至少一个已选人物"):
        _check_segment_body(
            {**body, "shots": body["shots"][:1] + [make_segment_shot(1, "character", ("ghost",))] + body["shots"][2:]},
            segment_count=3,
            role_ids=["a"],
            scene_index=0,
            scene_segments=scene_segments,
        )


def test_assign_scene_segments_attaches_structural_parts_to_neighbors() -> None:
    segments = group_cues([AssCue(21.88, 25.0, "第一句"), AssCue(50.0, 53.0, "第二句")])
    scenes = [make_scene(0, 0), make_scene(1, 1, "天台")]
    groups = _assign_scene_segments(segments, scenes)
    assert [item.get("timelineLabel") for item in groups[0]] == ["前奏一", "前奏二", "第一句"]
    assert [item.get("timelineLabel") for item in groups[1]] == ["间奏一", "间奏二", "第二句", "尾奏"]


def test_finalize_shot_durations_allocates_short_gaps() -> None:
    segments = [
        {"start": 1.0, "end": 3.0, "lyrics": "first"},
        {"start": 4.0, "end": 6.0, "lyrics": "second"},
        {"start": 9.0, "end": 11.0, "lyrics": "third"},
    ]
    shots = [make_segment_shot(index) for index in range(3)]
    shots[0]["gapAfterAllocation"] = "next"
    finalize_shot_durations(shots, segments)
    assert shots[0]["materialDuration"] == 2.0
    assert shots[0]["generationDuration"] == 4
    assert shots[1]["materialDuration"] == 3.0
    assert shots[1]["gapAfter"] == 3.0
    assert shots[1]["gapAfterAllocation"] == "none"


def test_placeholder_shot_marks_failed_outline() -> None:
    shot = _placeholder_shot()
    assert shot["outlineStatus"] == "failed"
    assert shot["shotType"] == "empty"
    assert shot["requiredCharacterIds"] == []


def test_video_duration_accepts_full_provider_range_and_normalizes_plans() -> None:
    assert VideoGenerationCreate(prompt="test", duration=4).duration == 4
    assert VideoGenerationCreate(prompt="test", duration=15).duration == 15
    for invalid in (0, 31):
        with pytest.raises(ValidationError):
            VideoGenerationCreate(prompt="test", duration=invalid)
    assert normalize_video_duration(1.2) == 4
    assert normalize_video_duration(9.6) == 10
    assert normalize_video_duration(20) == 15


async def test_ass_story_bible_has_shared_arc_and_character_plan() -> None:
    bible = await build_ass_story_bible(
        segments=[{"lyrics": str(index)} for index in range(6)],
        emotion={"songCode": "10012204", "songName": "他不爱我", "materialCategory": "流行歌曲-爱情消极-失恋", "seasons": "冬", "atmosphere": "冷色调"},
        role_ids=["a", "b"],
        extra_requirement="电影感",
        outline=make_outline([{"lyrics": str(index)} for index in range(6)], {0, 3}, ("a", "b")),
    )
    assert bible["shots"][0]["requiredCharacterIds"] == []
    assert bible["shots"][-1]["requiredCharacterIds"] == ["a", "b"]
    assert bible["shots"][1]["shotType"] == "character"
    assert bible["visualContinuity"]["season"] == "冬"
    assert bible["scenePlan"][0]["locationId"] == "place-0"
    assert bible["failedSegments"] == []
    assert bible["shots"][2]["sceneIndex"] == 1
    assert bible["shots"][2]["outlineStatus"] == "ready"

    single = await build_ass_story_bible(
        segments=[{"lyrics": "single"}],
        emotion={"songCode": "1"},
        role_ids=["a", "b"],
        extra_requirement="",
        outline=make_outline([{"lyrics": "single"}], role_ids=("a", "b")),
    )
    assert single["shots"][0]["requiredCharacterIds"] == ["a", "b"]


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


def test_random_general_storyboard_skips_outline_and_builds_shot_type_prompts(client) -> None:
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
            "extra_requirement": "夏日公路旅行",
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
    assert "夏日公路旅行" in empty_prompt
    assert "不得出现人物" in empty_prompt
    assert character_prompts == ["音乐属性：流行歌曲 / 通用积极 / 生活。额外要求：夏日公路旅行。【随机生成】\n人物表情自然不僵硬，视频整体画质类似实拍视频。"] * 2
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


# ---------- 场景段重试：后台任务 + 幂等 ----------


async def _make_segment_retry_task(db, with_storyboard=True):
    """创建测试任务，返回 task_id。"""
    # 注意：必须用 username 锁定 admin。`limit(1)` 无 ORDER BY 时 SQLite 可能走主键覆盖索引，
    # 返回 id 字典序最小的用户——其它测试先跑创建用户后会让归属漂移，导致 client(admin) 404。
    user = (await db.execute(select(UserModel.id).where(UserModel.username == "admin"))).scalar_one()
    dhs = (await db.execute(select(DigitalHumanModel.id).where(DigitalHumanModel.deleted_at.is_(None)).limit(2))).scalars().all()
    project = ProjectModel(id=uid("proj"), user_id=user, name="test")
    db.add(project)
    await db.flush()
    sb = {}
    if with_storyboard:
        sb = {
            "storyBible": {
                "logline": "test",
                "characterPolicy": "",
                "shots": [
                    {
                        "index": 0,
                        "shotType": "character",
                        "requiredCharacterIds": [dhs[0]],
                        "locationId": "loc-0",
                        "intent": "t",
                        "characterAction": "",
                        "emotionalFocus": "",
                        "cameraPurpose": "",
                        "gapAfterAllocation": "none",
                    },
                    {
                        "index": 1,
                        "shotType": "empty",
                        "requiredCharacterIds": [],
                        "locationId": "loc-0",
                        "intent": "t",
                        "characterAction": "",
                        "emotionalFocus": "",
                        "cameraPurpose": "",
                        "gapAfterAllocation": "none",
                    },
                ],
                "scenePlan": [
                    {
                        "sceneIndex": 0,
                        "locationId": "loc-0",
                        "lineStart": 0,
                        "lineEnd": 1,
                        "locationName": "t",
                        "mood": "c",
                        "emotion": "s",
                        "visualTone": "d",
                        "narrativePurpose": "i",
                    }
                ],
                "failedSegments": [{"sceneIndex": 0, "locationName": "t", "error": "model error"}],
                "locations": [{"id": "loc-0", "name": "t", "purpose": "i"}],
                "motifs": [],
                "globalVisual": {},
            },
        }
    task = ProjectTaskModel(
        id=uid("task"),
        project_id=project.id,
        title="test",
        storyboard_type="ass" if with_storyboard else "general",
        status="generating",
        storyboard_config=sb,
    )
    db.add(task)
    await db.flush()
    if with_storyboard:
        for i in range(2):
            db.add(
                StoryboardLineModel(
                    id=uid("line"),
                    project_task_id=task.id,
                    sort_order=i,
                    lyrics=f"line {i}",
                    start_time=float(i * 5),
                    end_time=float((i + 1) * 5),
                    shot_options={"outlineStatus": "failed" if i == 0 else "done", "segmentType": "lyric", "timelineLabel": f"line {i}"},
                    planned_duration=5,
                )
            )
        db.add(ProjectCastModel(id=uid("cast"), project_task_id=task.id, digital_human_id=dhs[0], sort_order=0))
    await db.commit()
    return task.id


@pytest.mark.asyncio
async def test_segment_retry_202_and_409(client):
    """POST segment regenerate 返回 202，重复提交返回 409。"""
    async with session_factory() as db:
        task_id = await _make_segment_retry_task(db)

    r = client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/0/regenerate")
    assert r.status_code == 202
    assert r.json()["status"] == "segment_retrying"
    assert r.json()["jobId"]
    async with session_factory() as db:
        job = await db.get(GenerationJobModel, r.json()["jobId"])
        assert job is not None
        assert job.kind == "ass_segment_retry"
        assert job.project_task_id == task_id
        assert job.user_id is not None
        assert job.request["scene_index"] == 0
        assert job.request["segments"]
        assert job.request["scene_plan"]
        assert job.request["story_bible"]
        assert job.request["selected_humans"]

    r2 = client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/0/regenerate")
    assert r2.status_code == 409
    assert "正在重新生成" in r2.json()["detail"]

    r3 = client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/99/regenerate")
    assert r3.status_code == 422

    async with session_factory() as db:
        gid = await _make_segment_retry_task(db, with_storyboard=False)
    r4 = client.post(f"/api/tasks/{gid}/storyboard-outline/segments/0/regenerate")
    assert r4.status_code == 422
    assert "ASS" in r4.json()["detail"]


@pytest.mark.asyncio
async def test_segment_retry_progress_in_task(client):
    """段重试进度可通过 GET /tasks/{id} 查询 outlineProgress。"""
    async with session_factory() as db:
        task_id = await _make_segment_retry_task(db)

    client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/0/regenerate")

    r = client.get(f"/api/tasks/{task_id}")
    assert r.status_code == 200
    progress = (r.json().get("storyboardConfig") or {}).get("outlineProgress") or {}
    assert progress.get("phase") == "segment_retry"
    assert progress.get("sceneIndex") == 0


# ---------- 段重试失败路径与模型输出宽松解析 ----------


@pytest.mark.asyncio
async def test_segment_retry_failure_marks_progress(client, monkeypatch):
    """段重试后台任务失败：outlineProgress 落为 segment_retry_failed 并带回错误信息。"""
    import time

    from app import domain

    async with session_factory() as db:
        task_id = await _make_segment_retry_task(db)

    async def boom(**kwargs):
        raise RuntimeError("LLM 抖动")

    monkeypatch.setattr(domain, "regenerate_ass_scene_segment", boom)
    response = client.post(f"/api/tasks/{task_id}/storyboard-outline/segments/0/regenerate")
    assert response.status_code == 202

    deadline = time.monotonic() + 3
    progress = {}
    while time.monotonic() < deadline:
        task = client.get(f"/api/tasks/{task_id}").json()
        progress = (task.get("storyboardConfig") or {}).get("outlineProgress") or {}
        if progress.get("phase") == "segment_retry_failed":
            break
        time.sleep(0.01)
    assert progress.get("phase") == "segment_retry_failed"
    assert progress.get("sceneIndex") == 0
    assert "LLM 抖动" in progress.get("error", "")


def test_extract_json_accepts_fenced_and_padded_output() -> None:
    """LLM 输出的常见噪声（围栏、前导说明、尾部寒暄）都应被宽容解析。"""
    from app.storyboard_prompt import _extract_json

    assert _extract_json('{"a": 1}') == {"a": 1}
    assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert _extract_json('```\n{"a": 1}\n```') == {"a": 1}
    assert _extract_json('好的，以下是结果：{"a": 1}') == {"a": 1}
    assert _extract_json('{"a": 1}\n希望对你有帮助') == {"a": 1}
    assert _extract_json('前言 {"a": 1} 后记 {"b": 2}') == {"a": 1}


def test_extract_json_rejects_non_object_and_garbage() -> None:
    from app.storyboard_prompt import _extract_json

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


# ---------- 通用分镜：无二级分类曲风（戏曲/中文喊麦） ----------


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
