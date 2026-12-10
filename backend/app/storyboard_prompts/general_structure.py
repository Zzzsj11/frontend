from __future__ import annotations

import math
import re
from typing import Any

from app.storyboard_prompts import contract


def _check_general_outline(body: dict[str, Any], *, expected_count: int, empty_count: int, character_count: int, role_ids: list[str]) -> dict[str, Any]:
    """通用分镜大纲的结构完整性检查。"""
    expected_fields = {"shots", "wardrobeGroups"} if role_ids else {"shots"}
    if set(body) != expected_fields:
        raise ValueError(f"大纲必须严格包含：{sorted(expected_fields)}")
    shots = body["shots"]
    if not isinstance(shots, list) or len(shots) != expected_count:
        raise ValueError(f"shots 必须包含 {expected_count} 条镜头规划")
    allowed = set(role_ids)
    required_fields = {"index", "shotType", "outlineScene", "outlineShot", "requiredCharacterIds", "intent", "characterAction", "emotionalFocus", "cameraPurpose"}
    normalized = []
    for position, shot in enumerate(shots):
        if not isinstance(shot, dict) or set(shot) != required_fields:
            raise ValueError(f"每条镜头必须严格包含：{sorted(required_fields)}")
        shot_type = shot["shotType"]
        if shot_type not in {"empty", "character"}:
            raise ValueError("shotType 必须为 empty 或 character")
        for key in ("outlineScene", "outlineShot", "intent", "characterAction", "emotionalFocus", "cameraPurpose"):
            if not isinstance(shot[key], str) or not shot[key].strip():
                raise ValueError(f"{key} 必须是非空字符串")
        required = [value for value in shot["requiredCharacterIds"] if isinstance(value, str)] if isinstance(shot["requiredCharacterIds"], list) else []
        required = [value for value in required if value in allowed]
        if shot_type == "empty":
            required = []
        elif shot_type == "character" and not required:
            raise ValueError("人物镜必须包含至少一个已选人物")
        normalized.append(
            {
                "index": position,
                "shotType": shot_type,
                "outlineScene": shot["outlineScene"].strip(),
                "outlineShot": shot["outlineShot"].strip(),
                "requiredCharacterIds": required,
                "intent": shot["intent"].strip(),
                "characterAction": shot["characterAction"].strip(),
                "emotionalFocus": shot["emotionalFocus"].strip(),
                "cameraPurpose": shot["cameraPurpose"].strip(),
            }
        )
    actual_empty = sum(shot["shotType"] == "empty" for shot in normalized)
    actual_character = len(normalized) - actual_empty
    if actual_empty != empty_count or actual_character != character_count:
        raise ValueError(f"镜头类型配额不一致：要求空镜 {empty_count} 条、人物镜 {character_count} 条，实际为空镜 {actual_empty} 条、人物镜 {actual_character} 条")
    return {"shots": _apply_general_wardrobe_groups(normalized, body.get("wardrobeGroups"), role_ids)}


def _check_general_outline_v2(body: dict[str, Any], *, expected_count: int, empty_count: int, character_count: int, role_ids: list[str]) -> dict[str, Any]:
    expected_fields = {"shots", "wardrobeGroups"} if role_ids else {"shots"}
    if set(body) != expected_fields:
        missing, extra = sorted(expected_fields - set(body)), sorted(set(body) - expected_fields)
        raise ValueError(f"大纲顶层字段不正确：缺少 {missing}；多余 {extra}。必须包含 {sorted(expected_fields)}")
    if not isinstance(body["shots"], list):
        raise ValueError("shots 必须是数组")
    if len(body["shots"]) != expected_count:
        raise ValueError(f"shots 必须严格包含 {expected_count} 条，实际 {len(body['shots'])} 条")
    allowed = set(role_ids)
    normalized: list[dict[str, Any]] = []
    required_fields = {"i", "t", "s", "b", "c", "a", "e", "m"}
    for position, raw in enumerate(body["shots"]):
        if not isinstance(raw, dict) or set(raw) != required_fields or raw.get("i") != position:
            raise ValueError(f"第 {position} 镜字段或序号不正确")
        shot_type = "empty" if raw.get("t") == "e" else "character" if raw.get("t") == "c" else ""
        if not shot_type:
            raise ValueError(f"第 {position} 镜 t 必须为 e 或 c")
        cast = [value for value in raw.get("c", []) if isinstance(value, str) and value in allowed] if isinstance(raw.get("c"), list) else []
        if shot_type == "empty":
            cast = []
        elif role_ids and not cast:
            raise ValueError(f"第 {position} 个人物镜缺少合法人物")
        values = {key: str(raw.get(key) or "").strip() for key in ("s", "b", "a", "e", "m")}
        if not all(values.values()):
            raise ValueError(f"第 {position} 镜存在空决策字段")
        normalized.append(
            {
                "index": position,
                "shotType": shot_type,
                "outlineScene": values["s"],
                "outlineShot": f"{values['a']}；{values['m']}",
                "requiredCharacterIds": cast,
                "intent": values["b"],
                "characterAction": values["a"],
                "emotionalFocus": values["e"],
                "cameraPurpose": values["m"],
            }
        )
    actual_empty = sum(item["shotType"] == "empty" for item in normalized)
    if actual_empty != empty_count or len(normalized) - actual_empty != character_count:
        raise ValueError(
            f"镜头类型配额不一致：要求空镜 {empty_count} 条、人物镜 {character_count} 条，实际为空镜 {actual_empty} 条、人物镜 {len(normalized) - actual_empty} 条；请调整镜头内容与 t/c 字段，保持总数和连续序号"
        )
    return {"shots": _apply_general_wardrobe_groups(normalized, body.get("wardrobeGroups"), role_ids)}


def _apply_general_wardrobe_groups(shots: list[dict[str, Any]], raw_groups: Any, role_ids: list[str]) -> list[dict[str, Any]]:
    """Validate three-shot wardrobe groups and copy the active outfit contract onto every shot."""
    if not role_ids:
        return shots
    expected_count = math.ceil(len(shots) / contract.GENERAL_WARDROBE_GROUP_SIZE)
    if not isinstance(raw_groups, list) or len(raw_groups) != expected_count:
        raise ValueError(f"wardrobeGroups 必须包含 {expected_count} 个每 3 镜服装组")
    allowed_roles, previous = set(role_ids), {}
    groups: list[dict[str, Any]] = []
    required = {"groupIndex", "shotStart", "shotEnd", "visualIntent", "wardrobeByCharacter"}
    for index, group in enumerate(raw_groups):
        start = index * contract.GENERAL_WARDROBE_GROUP_SIZE
        end = min(len(shots) - 1, start + contract.GENERAL_WARDROBE_GROUP_SIZE - 1)
        if not isinstance(group, dict) or set(group) != required:
            raise ValueError(f"第 {index + 1} 个服装组字段不完整")
        if group["groupIndex"] != index or group["shotStart"] != start or group["shotEnd"] != end:
            raise ValueError(f"第 {index + 1} 个服装组必须覆盖镜头 {start}–{end}")
        visual_intent = group["visualIntent"]
        if not isinstance(visual_intent, str) or not visual_intent.strip():
            raise ValueError("每个服装组必须说明与场景、光线、色彩和情绪匹配的 visualIntent")
        wardrobe = group["wardrobeByCharacter"]
        if not isinstance(wardrobe, dict) or set(wardrobe) != allowed_roles:
            raise ValueError("每个服装组必须为全部已选人物规划服装")
        normalized_wardrobe: dict[str, str] = {}
        for human_id, outfit in wardrobe.items():
            if not isinstance(outfit, str) or not outfit.strip():
                raise ValueError("服装组中的人物服装不能为空")
            normalized_outfit = outfit.strip()
            if re.search(r"换成|换上|改穿|更换为|脱下.{0,20}穿上|先穿.{0,30}再穿", normalized_outfit):
                raise ValueError("同一服装组内每个人物只能有一套服装，不得描述镜头内换装")
            if previous.get(human_id) == normalized_outfit:
                raise ValueError("同一人物在相邻服装组必须更换明显不同且符合新氛围的整套服装")
            normalized_wardrobe[human_id] = normalized_outfit
        previous = normalized_wardrobe
        groups.append({**group, "visualIntent": visual_intent.strip(), "wardrobeByCharacter": normalized_wardrobe})
    return [
        {
            **shot,
            "wardrobeGroupIndex": group["groupIndex"],
            "wardrobeIntent": group["visualIntent"],
            "wardrobePlanByCharacter": group["wardrobeByCharacter"],
            "wardrobeByCharacter": {human_id: group["wardrobeByCharacter"][human_id] for human_id in shot["requiredCharacterIds"]},
        }
        for shot in shots
        for group in [groups[shot["index"] // contract.GENERAL_WARDROBE_GROUP_SIZE]]
    ]
