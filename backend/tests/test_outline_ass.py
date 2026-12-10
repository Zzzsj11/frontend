from __future__ import annotations

import dataclasses
import json

import pytest
from outline_fixtures import make_outline, make_scene, make_segment_shot
from pydantic import ValidationError

from app import config as app_config
from app.ass_storyboard import AssCue, group_cues
from app.config import settings
from app.media_constraints import normalize_video_duration
from app.schemas import VideoGenerationCreate
from app.story_bible import build_ass_story_bible
from app.storyboard_prompts import ass_outline as outline_ass_outline
from app.storyboard_prompts import contract as outline_contract
from app.storyboard_prompts import model_call as outline_model_call
from app.storyboard_prompts.ass_outline import generate_ass_story_outline
from app.storyboard_prompts.ass_structure import _assign_scene_segments, _check_scene_plan, _check_segment_body, _placeholder_shot, finalize_shot_durations


@pytest.mark.asyncio
async def test_ass_outline_v2_has_one_plan_and_one_full_song_shot_stage(monkeypatch) -> None:

    monkeypatch.setattr(app_config, "settings", dataclasses.replace(settings, outline_protocol_version="v2", llm_api_key="test"))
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

    monkeypatch.setattr(outline_ass_outline, "_plan_ass_scenes", fake_plan)
    monkeypatch.setattr(outline_model_call, "_call", fake_call)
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

    monkeypatch.setattr(app_config, "settings", dataclasses.replace(settings, outline_protocol_version="v2", llm_api_key="test"))
    completed_call = {"operation": "ass_scene_plan", "model": "gpt-6.1-sol-all-in-one", "usage": {"input_tokens": 42, "output_tokens": 8}}

    async def fake_plan(*_args, **kwargs):
        kwargs["usage_records"].append(completed_call)
        return {"globalVisual": {}, "scenes": [make_scene(0, 0, "海边", {"human-1": "白色风衣"}), make_scene(1, 1, "公路", {"human-1": "蓝色夹克"})]}

    async def fake_shots(*_args, **kwargs):
        kwargs["usage_records"].append({"operation": "ass_shots_v2", "status": "error", "requestMessages": [{"role": "user", "content": "请求"}]})
        raise TimeoutError("平台响应晚于客户端等待上限")

    monkeypatch.setattr(outline_ass_outline, "_plan_ass_scenes", fake_plan)
    monkeypatch.setattr(outline_ass_outline, "_generate_ass_shots_v2", fake_shots)
    with pytest.raises(outline_contract.StoryboardPromptError) as error:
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
