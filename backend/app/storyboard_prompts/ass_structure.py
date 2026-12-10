from __future__ import annotations

import re
from typing import Any

from app.media_constraints import normalize_video_duration
from app.storyboard_prompts import contract


def _empty_ratio_rule(lyric_total: int) -> str:
    """按全歌歌词句数给出空镜占比目标区间（仅 prompt 引导，不做程序校验）。"""
    if lyric_total >= 40:
        lo, hi = 20, 30
    elif lyric_total >= 20:
        lo, hi = 15, 25
    else:
        lo, hi = 10, 20
    return (
        f"全歌共 {lyric_total} 句歌词镜头，其中空镜（不含 intro、interlude、outro 结构段）全歌目标占比约 {lo}%–{hi}%；"
        "请在本场景内依据歌词情绪节奏自然安排空镜，使全歌汇总落在该区间。"
    )


def _check_scene_plan(body: dict[str, Any], *, lyric_count: int, expected_scenes: int, role_ids: list[str] | None = None) -> dict[str, Any]:
    """第一轮场景规划的结构完整性检查（非审美校验）。"""
    if set(body) != {"globalVisual", "scenes"}:
        raise ValueError("场景规划必须严格包含 globalVisual、scenes")
    global_visual = body["globalVisual"]
    if not isinstance(global_visual, dict) or not all(global_visual.get(key) for key in ("visualStyle", "colorPalette", "lighting", "weather", "timeOfDay", "continuityRules")):
        raise ValueError("globalVisual 缺少完整视觉连续性字段")
    if not isinstance(global_visual["continuityRules"], list) or not all(isinstance(value, str) and value.strip() for value in global_visual["continuityRules"]):
        raise ValueError("continuityRules 必须是非空字符串数组")
    scenes = body["scenes"]
    if not isinstance(scenes, list) or len(scenes) != expected_scenes:
        raise ValueError(f"必须规划 {expected_scenes} 个大场景")
    normalized = []
    allowed_roles = set(role_ids or [])
    previous_wardrobe: dict[str, str] = {}
    for scene in scenes:
        required = {"lineStart", "lineEnd", "locationName", "mood", "emotion", "visualTone", "narrativePurpose", "wardrobeByCharacter"}
        if not isinstance(scene, dict) or set(scene) != required:
            raise ValueError(f"每个场景必须严格包含：{sorted(required)}")
        if not isinstance(scene["lineStart"], int) or not isinstance(scene["lineEnd"], int) or not 0 <= scene["lineStart"] <= scene["lineEnd"] < lyric_count:
            raise ValueError(f"场景行号范围必须在 0 到 {lyric_count - 1} 之间且 lineStart 不大于 lineEnd")
        if not all(isinstance(scene.get(key), str) and scene[key].strip() for key in ("locationName", "mood", "emotion", "visualTone", "narrativePurpose")):
            raise ValueError("场景地点、意境、情绪、视觉基调与叙事功能不能为空")
        wardrobe = scene["wardrobeByCharacter"]
        if not isinstance(wardrobe, dict) or set(wardrobe) != allowed_roles:
            raise ValueError("每个大场景必须为全部已选人物提供 wardrobeByCharacter 服装方案")
        normalized_wardrobe = {}
        for human_id, outfit in wardrobe.items():
            if not isinstance(outfit, str) or not outfit.strip():
                raise ValueError("每个人物的场景服装必须是非空描述")
            normalized_outfit = outfit.strip()
            if re.search(r"换成|换上|改穿|更换为|脱下.{0,20}穿上|室内.{0,30}出门", normalized_outfit):
                raise ValueError("同一大场景内每个人物只能有一套服装，不得描述场景内换装")
            if previous_wardrobe.get(human_id) == normalized_outfit:
                raise ValueError("同一人物在相邻大场景必须更换明显不同的整套服装")
            normalized_wardrobe[human_id] = normalized_outfit
        previous_wardrobe = normalized_wardrobe
        normalized.append({**scene, "locationName": scene["locationName"].strip(), "wardrobeByCharacter": normalized_wardrobe})
    ordered = sorted(normalized, key=lambda item: item["lineStart"])
    if ordered[0]["lineStart"] != 0 or ordered[-1]["lineEnd"] != lyric_count - 1 or any(right["lineStart"] != left["lineEnd"] + 1 for left, right in zip(ordered, ordered[1:])):
        raise ValueError(f"各场景必须按顺序连续覆盖第 0 到 {lyric_count - 1} 句歌词，不得重叠或遗漏")
    return {"globalVisual": global_visual, "scenes": ordered}


def _check_segment_body(body: dict[str, Any], *, segment_count: int, role_ids: list[str], scene_index: int, scene_segments: list[dict[str, Any]]) -> dict[str, Any]:
    """第二轮场景段大纲的结构完整性检查；时长、人物、母题引用等小问题直接程序修正。"""
    if set(body) != {"motifs", "shots"}:
        raise ValueError("场景段大纲必须严格包含 motifs、shots")
    prefix = f"s{scene_index + 1}."
    motifs, motif_ids = [], set()
    for motif in body["motifs"] if isinstance(body["motifs"], list) else []:
        if not isinstance(motif, dict) or not all(isinstance(motif.get(key), str) and motif[key].strip() for key in ("id", "name", "meaning")):
            continue
        motif_id = f"{prefix}{motif['id'].strip()}"
        if motif_id in motif_ids:
            continue
        motif_ids.add(motif_id)
        max_appearances = motif.get("maxAppearances")
        motifs.append(
            {
                "id": motif_id,
                "name": motif["name"].strip(),
                "meaning": motif["meaning"].strip(),
                "maxAppearances": max_appearances if isinstance(max_appearances, int) and max_appearances >= 1 else 3,
            }
        )
    shots = body["shots"]
    if not isinstance(shots, list) or len(shots) != segment_count:
        raise ValueError(f"shots 必须包含 {segment_count} 条镜头规划")
    allowed, normalized = set(role_ids), []
    required_fields = {"index", "shotType", "intent", "requiredCharacterIds", "characterAction", "emotionalFocus", "cameraPurpose", "motifIds", "gapAfterAllocation"}
    for position, shot in enumerate(shots):
        if not isinstance(shot, dict) or set(shot) != required_fields:
            raise ValueError(f"每条镜头必须严格包含：{sorted(required_fields)}")
        shot_type = shot["shotType"]
        if shot_type not in {"empty", "character"} or not isinstance(shot["intent"], str) or not shot["intent"].strip():
            raise ValueError("镜头类型或叙事意图不合法")
        required = list(dict.fromkeys(value for value in shot["requiredCharacterIds"] if isinstance(value, str))) if isinstance(shot["requiredCharacterIds"], list) else []
        required = [value for value in required if value in allowed]
        structural = scene_segments[position].get("segmentType") in contract.STRUCTURAL_TYPES
        if structural and shot_type != "empty":
            raise ValueError("前奏、间奏和尾奏必须规划为无人空镜")
        if structural or shot_type == "empty":
            required = []
        if shot_type == "character" and not required:
            raise ValueError("人物镜必须包含至少一个已选人物")
        if not all(isinstance(shot.get(key), str) for key in ("characterAction", "emotionalFocus", "cameraPurpose")):
            raise ValueError("镜头动作、情绪重点和镜头目的必须是字符串")
        motif_refs = [f"{prefix}{value}" for value in shot["motifIds"] if isinstance(value, str)] if isinstance(shot["motifIds"], list) else []
        gap_after = 0.0
        if position + 1 < len(scene_segments):
            gap_after = round(max(0.0, float(scene_segments[position + 1].get("start") or 0) - float(scene_segments[position].get("end") or 0)), 2)
        allocation = shot["gapAfterAllocation"]
        if allocation not in {"current", "next", "none"} or (allocation != "none" and not 0 < gap_after <= 2):
            allocation = "none"
        normalized.append(
            {
                "index": position,
                "shotType": shot_type,
                "intent": shot["intent"].strip(),
                "requiredCharacterIds": required,
                "characterAction": shot["characterAction"].strip(),
                "emotionalFocus": shot["emotionalFocus"].strip(),
                "cameraPurpose": shot["cameraPurpose"].strip(),
                "motifIds": [value for value in motif_refs if value in motif_ids],
                "gapAfterAllocation": allocation if position + 1 < len(scene_segments) else "none",
                "outlineStatus": "ready",
            }
        )
    return {"motifs": motifs, "shots": normalized}


def _placeholder_shot() -> dict[str, Any]:
    return {
        "shotType": "empty",
        "intent": "（本场景段大纲生成失败，请重新生成该段）",
        "requiredCharacterIds": [],
        "characterAction": "",
        "emotionalFocus": "",
        "cameraPurpose": "",
        "motifIds": [],
        "gapAfterAllocation": "none",
        "outlineStatus": "failed",
    }


def _assign_scene_segments(segments: list[dict[str, Any]], scenes: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """把结构段就近并入相邻歌词场景：间奏归后段开头，前奏归首段，尾奏归末段。"""
    scene_groups: list[list[dict[str, Any]]] = [[] for _ in scenes]
    pending_structural: list[dict[str, Any]] = []
    lyric_order = 0
    for segment in segments:
        if segment.get("segmentType") in contract.STRUCTURAL_TYPES:
            pending_structural.append(segment)
            continue
        scene_position = next(position for position, scene in enumerate(scenes) if scene["lineStart"] <= lyric_order <= scene["lineEnd"])
        scene_groups[scene_position].extend(pending_structural)
        pending_structural = []
        scene_groups[scene_position].append(segment)
        lyric_order += 1
    scene_groups[-1].extend(pending_structural)
    return scene_groups


def finalize_shot_durations(shots: list[dict[str, Any]], segments: list[dict[str, Any]]) -> None:
    for index, shot in enumerate(shots):
        start, end = float(segments[index].get("start") or 0), float(segments[index].get("end") or 0)
        gap_before = round(max(0.0, start - float(segments[index - 1].get("end") or start)), 2) if index else 0.0
        gap_after = round(max(0.0, float(segments[index + 1].get("start") or end) - end), 2) if index + 1 < len(segments) else 0.0
        source_duration = round(max(0.0, end - start), 2)
        assigned_before = gap_before if index and shots[index - 1]["gapAfterAllocation"] == "next" and gap_before <= 2 else 0.0
        assigned_after = gap_after if shot["gapAfterAllocation"] == "current" and gap_after <= 2 else 0.0
        shot.update(
            sourceDuration=source_duration,
            gapBefore=gap_before,
            gapAfter=gap_after,
            materialDuration=round(source_duration + assigned_before + assigned_after, 2),
        )
        shot["generationDuration"] = normalize_video_duration(shot["materialDuration"])


def _compact_characters(selected_humans: list[dict[str, Any]]) -> list[dict[str, str]]:
    """大纲只需要选角索引，不重复发送定妆系统提示词等大段描述。"""
    return [
        {
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or ""),
            "gender": str(item.get("gender") or ""),
            "age": str(item.get("ageDescription") or ""),
        }
        for item in selected_humans
    ]


def _check_ass_shots_v2(
    body: dict[str, Any],
    *,
    flattened: list[tuple[int, dict[str, Any]]],
    scenes: list[dict[str, Any]],
    role_ids: list[str],
) -> list[dict[str, Any]]:
    if set(body) != {"shots"} or not isinstance(body["shots"], list) or len(body["shots"]) != len(flattened):
        raise ValueError(f"shots 必须严格包含 {len(flattened)} 条")
    allowed = set(role_ids)
    normalized: list[dict[str, Any]] = []
    for position, (raw, (scene_index, segment)) in enumerate(zip(body["shots"], flattened, strict=True)):
        required = {"i", "t", "b", "c", "a", "e", "m"}
        if not isinstance(raw, dict) or set(raw) != required or raw.get("i") != position:
            raise ValueError(f"第 {position} 镜字段或序号不正确")
        structural = segment.get("segmentType") in contract.STRUCTURAL_TYPES
        shot_type = "empty" if raw.get("t") == "e" else "character" if raw.get("t") == "c" else ""
        if not shot_type or (structural and shot_type != "empty"):
            raise ValueError(f"第 {position} 镜类型不正确")
        cast = [value for value in raw.get("c", []) if isinstance(value, str) and value in allowed] if isinstance(raw.get("c"), list) else []
        if shot_type == "empty":
            cast = []
        elif not cast:
            raise ValueError(f"第 {position} 个人物镜缺少合法人物")
        values = {key: str(raw.get(key) or "").strip() for key in ("b", "a", "e", "m")}
        if not all(values.values()):
            raise ValueError(f"第 {position} 镜存在空决策字段")
        scene = scenes[scene_index]
        normalized.append(
            {
                "index": position,
                "shotType": shot_type,
                "intent": values["b"],
                "requiredCharacterIds": cast,
                "characterAction": values["a"],
                "emotionalFocus": values["e"],
                "cameraPurpose": values["m"],
                "motifIds": [],
                "gapAfterAllocation": "none",
                "locationId": scene["locationId"],
                "locationChange": position == 0 or flattened[position - 1][0] != scene_index,
                "sceneIndex": scene_index,
                "wardrobeByCharacter": scene.get("wardrobeByCharacter") or {},
            }
        )
    return normalized
