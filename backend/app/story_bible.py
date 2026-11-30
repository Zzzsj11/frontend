from __future__ import annotations

from math import ceil
from typing import Any

from .media_constraints import MAX_VIDEO_DURATION, MIN_VIDEO_DURATION, normalize_video_duration
from .prompts import get_prompt

STORY_BIBLE_VERSION = "story-bible-v6"


def _stage(index: int, total: int) -> str:
    if index == 0:
        return "建立世界与情绪"
    if index == total - 1:
        return "留白、回应与收束"
    position = (index + 0.5) / max(1, total)
    if position <= 0.2:
        return "建立世界与情绪"
    if position <= 0.45:
        return "引入人物与关系"
    if position <= 0.75:
        return "推进行动与情感升温"
    if position <= 0.9:
        return "情绪高点与视觉高潮"
    return "留白、回应与收束"


async def build_ass_story_bible(*, segments: list[dict[str, Any]], emotion: dict[str, Any], role_ids: list[str], extra_requirement: str, outline: dict[str, Any]) -> dict[str, Any]:
    # 策略文案由提示词注册中心提供（后台可编辑/回滚）；or 缺省逻辑留在代码
    logline_prompt = await get_prompt("story_bible.ass.logline")
    style_priority_prompt = await get_prompt("story_bible.ass.style_priority_default")
    character_policy_prompt = await get_prompt("story_bible.ass.character_policy")
    negative_constraints_prompt = await get_prompt("story_bible.ass.negative_constraints")
    location_rule_prompt = await get_prompt("story_bible.ass.location_rule")
    total = len(segments)
    shots = [
        {
            **plan,
            "index": index,
            "stage": _stage(index, total),
            "lyrics": segment.get("lyrics", ""),
            "segmentType": segment.get("segmentType", "lyric"),
            "timelineLabel": segment.get("timelineLabel") or segment.get("lyrics", ""),
            "requiredCharacterIds": list(plan["requiredCharacterIds"]),
            "sourceDuration": plan.get("sourceDuration", round(max(0.0, float(segment.get("end") or 0) - float(segment.get("start") or 0)), 2)),
            "gapBefore": plan.get("gapBefore", 0.0),
            "gapAfter": plan.get("gapAfter", 0.0),
            "gapAfterAllocation": plan.get("gapAfterAllocation", "none"),
            "materialDuration": plan.get("materialDuration", round(max(0.0, float(segment.get("end") or 0) - float(segment.get("start") or 0)), 2)),
            "generationDuration": plan.get(
                "generationDuration",
                normalize_video_duration(plan.get("materialDuration", float(segment.get("end") or 0) - float(segment.get("start") or 0))),
            ),
        }
        for index, (segment, plan) in enumerate(zip(segments, outline["shots"], strict=True))
    ]
    return {
        "version": STORY_BIBLE_VERSION,
        "logline": logline_prompt.render(song_name=emotion.get("songName") or emotion.get("songCode"), material_category=emotion.get("materialCategory") or "歌曲情感"),
        "globalVisual": outline["globalVisual"],
        "locations": outline["locations"],
        "motifs": outline["motifs"],
        "scenePlan": outline.get("scenePlan") or [],
        "failedSegments": outline.get("failedSegments") or [],
        "visualContinuity": {
            "season": emotion.get("seasons"),
            "atmosphere": emotion.get("atmosphere"),
            "stylePriority": extra_requirement or style_priority_prompt.render(),
        },
        "characterPolicy": character_policy_prompt.render(),
        "technicalPolicy": {
            "negativeConstraints": negative_constraints_prompt.render_json(),
            "locationRule": location_rule_prompt.render(),
        },
        "shots": shots,
    }


async def build_general_story_bible(*, config: dict[str, Any], shots: list[dict[str, Any]], durations: list[float]) -> dict[str, Any]:
    logline_prompt = await get_prompt("story_bible.general.logline")
    character_policy_prompt = await get_prompt("story_bible.general.character_policy")
    total = len(shots)
    # 部分曲风（戏曲、中文喊麦）没有二级分类，拼接风格路径时跳过空段
    category_path = " / ".join(part for part in (config.get("genre"), config.get("secondary_category")) if part)
    wardrobe_groups = []
    for shot in shots:
        group_index = shot.get("wardrobeGroupIndex")
        if group_index is None or any(item["groupIndex"] == group_index for item in wardrobe_groups):
            continue
        wardrobe_groups.append(
            {
                "groupIndex": group_index,
                "shotStart": group_index * 3,
                "shotEnd": min(len(shots) - 1, group_index * 3 + 2),
                "visualIntent": shot.get("wardrobeIntent") or "",
                "wardrobeByCharacter": shot.get("wardrobePlanByCharacter") or shot.get("wardrobeByCharacter") or {},
            }
        )
    character_policy = character_policy_prompt.render()
    if wardrobe_groups:
        character_policy += (
            "\n\n服装每三镜一组，同组穿同一套，换组就换一套明显不同的。"
            "穿什么先看你的要求。你没有特别指定，就要穿得符合所选季节的气温和天气。"
            "再考虑曲风、歌词和剧情、场景和动作，最后搭配画面的光线、颜色和整体风格。"
        )
    return {
        "version": STORY_BIBLE_VERSION,
        "logline": logline_prompt.render(category_path=category_path, gender=config.get("gender") or "女"),
        "visualContinuity": {
            "season": config.get("season"),
            "singerGender": config.get("gender"),
            "visualStyle": config.get("visual_style"),
            "ratio": config.get("ratio"),
            "overallPrompt": config.get("overall_prompt"),
        },
        "characterPolicy": character_policy,
        "wardrobeGroups": wardrobe_groups,
        "shots": [
            {
                "index": index,
                "shotType": shot["shotType"],
                "characterComposition": shot.get("characterComposition"),
                "stage": _stage(index, total),
                "outlineScene": shot["outlineScene"],
                "outlineShot": shot["outlineShot"],
                "requiredCharacterIds": shot["requiredCharacterIds"],
                "intent": shot["intent"],
                "characterAction": shot["characterAction"],
                "emotionalFocus": shot["emotionalFocus"],
                "cameraPurpose": shot["cameraPurpose"],
                "wardrobeGroupIndex": shot.get("wardrobeGroupIndex"),
                "wardrobeIntent": shot.get("wardrobeIntent") or "",
                "wardrobeByCharacter": shot.get("wardrobeByCharacter") or {},
                "materialDuration": durations[index],
                "generationDuration": normalize_video_duration(durations[index], config.get("video_model")),
            }
            for index, shot in enumerate(shots)
        ],
    }


def exact_durations(total_duration: float, count: int, capabilities: dict | None = None) -> list[float]:
    limits = (capabilities or {}).get("durations") or {}
    minimum = int(limits.get("min", MIN_VIDEO_DURATION))
    maximum = int(limits.get("max", MAX_VIDEO_DURATION))
    valid_minimum, valid_maximum = (min(MIN_VIDEO_DURATION, minimum), max(MAX_VIDEO_DURATION, maximum))
    if count < 1 or total_duration < count * valid_minimum or total_duration > count * valid_maximum:
        raise ValueError(f"总时长必须在 {count * valid_minimum}–{count * valid_maximum} 秒之间")
    units = round(total_duration * 10)
    base, remainder = divmod(units, count)
    values = [base + (1 if index < remainder else 0) for index in range(count)]
    durations = [value / 10 for value in values]
    if capabilities is None:
        return durations
    limits = capabilities.get("durations") or {}
    minimum = int(limits.get("min", MIN_VIDEO_DURATION))
    maximum = int(limits.get("max", MAX_VIDEO_DURATION))
    allowed = list(range(minimum, maximum + 1))
    options = capabilities.get("durationOptions")
    if isinstance(options, list) and options:
        allowed = [value for value in allowed if value in options]
    if not allowed:
        raise ValueError("该视频模型没有可用的生成时长，请检查模型能力配置")
    if len(allowed) == 1:
        return [allowed[0]] * count
    # Contiguous durations and all current discrete catalog options are evenly
    # spaced. Pick the nearest feasible total (lower on ties), then distribute
    # adjacent duration choices; this minimizes squared deviation in O(count).
    step = allowed[1] - allowed[0]
    if all(right - left == step for left, right in zip(allowed, allowed[1:])):
        steps = ceil((total_duration - allowed[0] * count) / step - 0.5)
        steps = max(0, min(steps, (len(allowed) - 1) * count))
        low, longer = divmod(steps, count)
        return [allowed[low] + step] * longer + [allowed[low]] * (count - longer)

    # Find the closest feasible total, then the most even allocation. Replanning
    # the adjusted total is stable even for discrete options such as [4, 8].
    target = total_duration / count
    plans: dict[int, tuple[float, list[int]]] = {0: (0.0, [])}
    for _ in range(count):
        next_plans: dict[int, tuple[float, list[int]]] = {}
        for subtotal, (cost, plan) in plans.items():
            for value in allowed:
                candidate = (cost + (value - target) ** 2, [*plan, value])
                if subtotal + value not in next_plans or candidate[0] < next_plans[subtotal + value][0]:
                    next_plans[subtotal + value] = candidate
        plans = next_plans
    actual_total = min(plans, key=lambda value: (abs(value - total_duration), value))
    return sorted(plans[actual_total][1], reverse=True)
