from __future__ import annotations

import asyncio
import json
from typing import Any

from app import config as app_config
from app import error_logging, generation_context
from app.prompts import get_prompt
from app.storyboard_prompts import ass_structure, contract, model_call


async def _plan_ass_scenes(
    client: generation_context.AsyncOpenAI,
    *,
    lyric_lines: list[dict[str, Any]],
    structural_notes: list[str],
    emotion: dict[str, Any],
    selected_humans: list[dict[str, Any]],
    extra_requirement: str,
    expected_scenes: int,
    usage_records: list[dict[str, Any]],
) -> dict[str, Any]:
    system_prompt = await get_prompt("ass.scene_plan.system")
    rules_prompt = await get_prompt("ass.scene_plan.rules")
    suffix_prompt = await get_prompt("common.pure_json_suffix")
    retry_prompt = await get_prompt("ass.scene_plan.retry_user")
    system = system_prompt.render(expected_scenes=expected_scenes)
    payload = {
        "songEmotion": emotion,
        "lyricLines": lyric_lines,
        "structuralSegments": structural_notes,
        "selectedCharacters": ass_structure._compact_characters(selected_humans) if app_config.settings.outline_protocol_version == "v2" else selected_humans,
        "overallRequirement": extra_requirement,
        "wardrobeDirection": (
            "每个大场景先结合 globalVisual 与本场 locationName、mood、emotion、visualTone、narrativePurpose，确定服装在色彩、材质、层次、年代感和正式程度上的设计意图；"
            "再为每位已选人物设计完整服装、鞋履和关键配饰。服装必须融入画面氛围而不是孤立好看，同场一致，相邻大场景明显换整套，人物面部身份保持不变，发型可随场景自然调整。"
        ),
        "rules": rules_prompt.render_json(),
        "conciseLimits": {
            "locationName": 12,
            "moodEmotionTonePurpose": 20,
            "globalVisualField": 30,
            "continuityRule": 20,
            "wardrobePerCharacter": 36,
        },
        "schema": {
            "globalVisual": {
                "visualStyle": "全片视觉风格",
                "colorPalette": "主色、辅色和避免色",
                "lighting": "统一光线规则",
                "weather": "统一天气",
                "timeOfDay": "统一或合理推进的时间",
                "continuityRules": ["人物面部与身份全片一致", "同一大场景内服装一致、切换大场景必须换装", "空间移动必须可解释"],
            },
            "scenes": [
                {
                    "lineStart": 0,
                    "lineEnd": 7,
                    "locationName": "明确地点",
                    "mood": "场景意境",
                    "emotion": "情绪状态",
                    "visualTone": "视觉基调",
                    "narrativePurpose": "叙事功能",
                    "wardrobeByCharacter": {role_id: "该人物在本大场景的完整服装、鞋履与配饰" for role_id in [item["id"] for item in selected_humans]},
                }
            ],
        },
    }
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + suffix_prompt.render()},
    ]
    last_error: Exception | None = None
    for attempt in range(3):
        operation = "ass_scene_plan" if attempt == 0 else "ass_scene_plan_retry"
        try:
            text = await model_call._call(
                client, messages, 2500, usage_records=usage_records, operation=operation, prompt_key=system_prompt.key, prompt_version=system_prompt.version
            )
        except Exception as exc:
            # API 层错误（网络、4xx/5xx）携带留痕记录后中止：重试只针对结构检查失败
            raise contract.StoryboardPromptError(str(exc), usage_records=usage_records) from exc
        try:
            return ass_structure._check_scene_plan(
                contract._extract_json(text), lyric_count=len(lyric_lines), expected_scenes=expected_scenes, role_ids=[item["id"] for item in selected_humans]
            )
        except ValueError as exc:
            last_error = exc
            await error_logging.log_background_error(
                path=f"/tasks/ass_scene_plan/{operation}",
                status_code=502,
                error_type="LLMParseError",
                message=f"场景规划第{attempt + 1}次解析失败：{type(exc).__name__}",
                response_chars=len(text),
            )
            messages.append({"role": "assistant", "content": text})
            messages.append(
                {
                    "role": "user",
                    "content": retry_prompt.render(error=exc, expected_scenes=expected_scenes, last_line=len(lyric_lines) - 1),
                }
            )
    raise contract.StoryboardPromptError(str(last_error), usage_records=usage_records)


async def _generate_scene_shots(
    client: generation_context.AsyncOpenAI,
    *,
    scene: dict[str, Any],
    scene_segments: list[dict[str, Any]],
    global_visual: dict[str, Any],
    emotion: dict[str, Any],
    selected_humans: list[dict[str, Any]],
    extra_requirement: str,
    scene_index: int,
    role_ids: list[str],
    lyric_total: int,
    usage_records: list[dict[str, Any]],
) -> dict[str, Any]:
    system_prompt = await get_prompt("ass.scene_shots.system")
    rules_prompt = await get_prompt("ass.scene_shots.rules")
    suffix_prompt = await get_prompt("common.pure_json_suffix")
    retry_prompt = await get_prompt("ass.scene_shots.retry_user")
    system = system_prompt.render()
    segment_items = []
    for position, segment in enumerate(scene_segments):
        gap_after = 0.0
        if position + 1 < len(scene_segments):
            gap_after = round(max(0.0, float(scene_segments[position + 1].get("start") or 0) - float(segment.get("end") or 0)), 2)
        segment_items.append(
            {
                "index": position,
                "segmentType": segment.get("segmentType", "lyric"),
                "timelineLabel": segment.get("timelineLabel") or segment.get("lyrics", ""),
                "lyrics": segment.get("lyrics", ""),
                "durationSeconds": round(max(0.0, float(segment.get("end") or 0) - float(segment.get("start") or 0)), 2),
                "gapAfterSeconds": gap_after,
            }
        )
    payload = {
        "songEmotion": emotion,
        "globalVisual": global_visual,
        "sceneContext": {
            **{key: scene[key] for key in ("locationName", "mood", "emotion", "visualTone", "narrativePurpose")},
            "wardrobeByCharacter": scene.get("wardrobeByCharacter") or {},
        },
        "sceneSegments": segment_items,
        "selectedCharacters": selected_humans,
        "overallRequirement": extra_requirement,
        "rules": rules_prompt.render_json(segment_count=len(scene_segments), empty_ratio_rule=ass_structure._empty_ratio_rule(lyric_total)),
        "schema": {
            "motifs": [{"id": "motif-id", "name": "视觉母题", "meaning": "象征含义", "maxAppearances": 2}],
            "shots": [
                {
                    "index": 0,
                    "shotType": "empty | character",
                    "intent": "本镜叙事意图",
                    "requiredCharacterIds": role_ids,
                    "characterAction": "人物镜写具体动作；空镜写无人物及环境变化",
                    "emotionalFocus": "本镜情绪重点",
                    "cameraPurpose": "景别与运镜服务的叙事目的",
                    "motifIds": [],
                    "gapAfterAllocation": "current | next | none",
                }
            ],
        },
    }
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + suffix_prompt.render()},
    ]
    base = len(usage_records)
    last_error: Exception | None = None
    for attempt in range(3):
        operation = f"ass_scene_segment_{scene_index + 1}" if attempt == 0 else f"ass_scene_segment_{scene_index + 1}_retry"
        try:
            text = await model_call._call(
                client, messages, 3000, usage_records=usage_records, operation=operation, prompt_key=system_prompt.key, prompt_version=system_prompt.version
            )
        except Exception as exc:
            for record in usage_records[base:]:
                record["operation"] = f"{record['operation']}_failed"
            raise contract.StoryboardPromptError(str(exc), usage_records=usage_records[base:]) from exc
        try:
            return ass_structure._check_segment_body(
                contract._extract_json(text), segment_count=len(scene_segments), role_ids=role_ids, scene_index=scene_index, scene_segments=scene_segments
            )
        except ValueError as exc:
            last_error = exc
            await error_logging.log_background_error(
                path=f"/tasks/ass_scene_segment/{operation}",
                status_code=502,
                error_type="LLMParseError",
                message=f"场景段{scene_index + 1}第{attempt + 1}次解析失败：{type(exc).__name__}",
                response_chars=len(text),
            )
            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": retry_prompt.render(error=exc)})
    for record in usage_records[base:]:
        record["operation"] = f"{record['operation']}_failed"
    raise contract.StoryboardPromptError(str(last_error), usage_records=usage_records[base:])


async def _generate_ass_shots_v2(
    client: generation_context.AsyncOpenAI,
    *,
    segments: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    emotion: dict[str, Any],
    selected_humans: list[dict[str, Any]],
    extra_requirement: str,
    usage_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    scene_groups = ass_structure._assign_scene_segments(segments, scenes)
    flattened = [(scene_index, segment) for scene_index, group in enumerate(scene_groups) for segment in group]
    system_prompt = await get_prompt("ass.shots_v2.system")
    suffix_prompt = await get_prompt("common.pure_json_suffix")
    payload = {
        "emotion": emotion,
        "requirement": extra_requirement,
        "characters": ass_structure._compact_characters(selected_humans),
        "scenes": [
            {
                "i": index,
                "location": scene["locationName"],
                "mood": scene["mood"],
                "tone": scene["visualTone"],
                "purpose": scene["narrativePurpose"],
                "wardrobe": scene.get("wardrobeByCharacter") or {},
            }
            for index, scene in enumerate(scenes)
        ],
        "segments": [
            {
                "i": index,
                "scene": scene_index,
                "kind": segment.get("segmentType", "lyric"),
                "text": segment.get("lyrics") or segment.get("timelineLabel") or "",
                "seconds": round(max(0.0, float(segment.get("end") or 0) - float(segment.get("start") or 0)), 2),
            }
            for index, (scene_index, segment) in enumerate(flattened)
        ],
        "rules": [
            f"shots 恰好 {len(flattened)} 条且 i 从0连续；每条严格只有 i,t,b,c,a,e,m",
            "intro/interlude/outro 必须 t=e 且 c=[]；其他空镜同样 c=[]",
            "人物镜 t=c，c 只能引用 characters.id；相邻镜头的动作、构图和运镜不得雷同",
            ass_structure._empty_ratio_rule(sum(1 for item in segments if item.get("segmentType", "lyric") == "lyric")),
            "长度硬约束：b/e/m各不超过12个汉字，a不超过24个汉字；不得复述歌词或场景设定",
        ],
        "schema": {"shots": [{"i": 0, "t": "e|c", "b": "短节拍", "c": [], "a": "短动作", "e": "短情绪", "m": "短运镜"}]},
    }
    messages = [
        {"role": "system", "content": system_prompt.render()},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + suffix_prompt.render()},
    ]
    last_error: Exception | None = None
    for attempt in range(2):
        operation = "ass_shots_v2" if attempt == 0 else "ass_shots_v2_retry"
        text = await model_call._call(client, messages, 3200, usage_records=usage_records, operation=operation, prompt_key=system_prompt.key, prompt_version=system_prompt.version)
        try:
            return ass_structure._check_ass_shots_v2(contract._extract_json(text), flattened=flattened, scenes=scenes, role_ids=[item["id"] for item in selected_humans])
        except ValueError as exc:
            last_error = exc
            messages.extend(
                [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": f"结构错误：{exc}。修正并重新输出完整纯 JSON。"},
                ]
            )
    raise contract.StoryboardPromptError(str(last_error), usage_records=usage_records)


async def generate_ass_story_outline(
    *,
    segments: list[dict[str, Any]],
    emotion: dict[str, Any],
    selected_humans: list[dict[str, Any]],
    extra_requirement: str,
    on_progress: contract.ProgressCallback | None = None,
) -> dict[str, Any]:
    if not app_config.settings.llm_api_key:
        raise RuntimeError("LLM_API_KEY 未配置")
    role_ids = [item["id"] for item in selected_humans]
    lyric_only = [segment for segment in segments if segment.get("segmentType", "lyric") == "lyric"]
    lyric_lines = [{"line": order, "lyrics": segment.get("lyrics", ""), "start": segment.get("start"), "end": segment.get("end")} for order, segment in enumerate(lyric_only)]
    structural_notes: list[str] = []
    lyric_seen = 0
    for segment in segments:
        if segment.get("segmentType", "lyric") == "lyric":
            lyric_seen += 1
            continue
        label = segment.get("timelineLabel") or segment.get("segmentType", "")
        duration = round(max(0.0, float(segment.get("end") or 0) - float(segment.get("start") or 0)), 2)
        position = "歌曲开头" if lyric_seen == 0 else (f"第 {lyric_seen} 句之后" if lyric_seen < len(lyric_only) else "全曲末尾")
        structural_notes.append(f"{position}有 {duration} 秒的{label}（无人空镜素材）")
    lyric_count = len(lyric_lines)
    expected_scenes = 5 if lyric_count >= 15 else (4 if lyric_count >= 9 else max(2, min(3, lyric_count)))
    client, usage_records = generation_context.AsyncOpenAI(api_key=app_config.settings.llm_api_key, base_url=app_config.settings.llm_base_url, timeout=120, max_retries=0), []
    if on_progress:
        progress = {"phase": "planning", "segmentsDone": 0, "segmentsTotal": 0}
        if app_config.settings.outline_protocol_version == "v2":
            progress.update(stagesDone=0, stagesTotal=2)
        await on_progress(progress)
    try:
        plan = await _plan_ass_scenes(
            client,
            lyric_lines=lyric_lines,
            structural_notes=structural_notes,
            emotion=emotion,
            selected_humans=selected_humans,
            extra_requirement=extra_requirement,
            expected_scenes=expected_scenes,
            usage_records=usage_records,
        )
    except Exception as exc:
        raise contract.StoryboardPromptError(str(exc), usage_records=usage_records) from exc
    scenes = [{**scene, "locationId": f"loc-{position + 1}"} for position, scene in enumerate(plan["scenes"])]
    scene_groups = ass_structure._assign_scene_segments(segments, scenes)
    if app_config.settings.outline_protocol_version == "v2":
        progress = {"phase": "shots", "stagesDone": 1, "stagesTotal": 2}
        if on_progress:
            await on_progress(dict(progress))
        try:
            all_shots = await _generate_ass_shots_v2(
                client,
                segments=segments,
                scenes=scenes,
                emotion=emotion,
                selected_humans=selected_humans,
                extra_requirement=extra_requirement,
                usage_records=usage_records,
            )
        except Exception as exc:
            raise contract.StoryboardPromptError(str(exc), usage_records=usage_records) from exc
        progress["stagesDone"] = 2
        if on_progress:
            await on_progress(dict(progress))
        ass_structure.finalize_shot_durations(all_shots, segments)
        return {
            "globalVisual": plan["globalVisual"],
            "locations": [{"id": scene["locationId"], "name": scene["locationName"], "purpose": scene["narrativePurpose"]} for scene in scenes],
            "motifs": [],
            "shots": all_shots,
            "scenePlan": [
                {
                    "sceneIndex": position,
                    "locationId": scene["locationId"],
                    "lineStart": scene["lineStart"],
                    "lineEnd": scene["lineEnd"],
                    **{key: scene[key] for key in ("locationName", "mood", "emotion", "visualTone", "narrativePurpose", "wardrobeByCharacter")},
                }
                for position, scene in enumerate(scenes)
            ],
            "failedSegments": [],
            "protocolVersion": "v2",
            "usageRecords": usage_records,
            "usage": contract._sum_usage(usage_records),
            "requestId": usage_records[-1].get("requestId") if usage_records else None,
        }

    progress = {"phase": "segments", "segmentsDone": 0, "segmentsTotal": len(scenes)}
    if on_progress:
        await on_progress(dict(progress))

    async def run_scene(position: int, scene: dict[str, Any]) -> dict[str, Any]:
        try:
            return await _generate_scene_shots(
                client,
                scene=scene,
                scene_segments=scene_groups[position],
                global_visual=plan["globalVisual"],
                emotion=emotion,
                selected_humans=selected_humans,
                extra_requirement=extra_requirement,
                scene_index=position,
                role_ids=role_ids,
                lyric_total=lyric_count,
                usage_records=usage_records,
            )
        finally:
            progress["segmentsDone"] += 1
            if on_progress:
                await on_progress(dict(progress))

    results = await asyncio.gather(*(run_scene(position, scene) for position, scene in enumerate(scenes)), return_exceptions=True)
    all_shots, all_motifs, failed_segments = [], [], []
    for position, result in enumerate(results):
        if isinstance(result, Exception):
            failed_segments.append({"sceneIndex": position, "locationName": scenes[position]["locationName"], "error": str(result)[:500]})
            segment_shots = [ass_structure._placeholder_shot() for _ in scene_groups[position]]
        else:
            segment_shots = result["shots"]
            all_motifs.extend(result["motifs"])
        for local_index, shot in enumerate(segment_shots):
            shot.update(
                index=len(all_shots),
                locationId=scenes[position]["locationId"],
                locationChange=local_index == 0,
                sceneIndex=position,
                wardrobeByCharacter=scenes[position]["wardrobeByCharacter"],
            )
            all_shots.append(shot)
    ass_structure.finalize_shot_durations(all_shots, segments)
    return {
        "globalVisual": plan["globalVisual"],
        "locations": [{"id": scene["locationId"], "name": scene["locationName"], "purpose": scene["narrativePurpose"]} for scene in scenes],
        "motifs": all_motifs,
        "shots": all_shots,
        "scenePlan": [
            {
                "sceneIndex": position,
                "locationId": scene["locationId"],
                "lineStart": scene["lineStart"],
                "lineEnd": scene["lineEnd"],
                **{key: scene[key] for key in ("locationName", "mood", "emotion", "visualTone", "narrativePurpose", "wardrobeByCharacter")},
            }
            for position, scene in enumerate(scenes)
        ],
        "failedSegments": failed_segments,
        "protocolVersion": "v1",
        "usageRecords": usage_records,
        "usage": contract._sum_usage(usage_records),
        "requestId": usage_records[-1].get("requestId") if usage_records else None,
    }


async def regenerate_ass_scene_segment(
    *,
    segments: list[dict[str, Any]],
    scene_plan: list[dict[str, Any]],
    scene_index: int,
    global_visual: dict[str, Any],
    emotion: dict[str, Any],
    selected_humans: list[dict[str, Any]],
    extra_requirement: str,
) -> dict[str, Any]:
    """段级重试：保留第一轮场景规划，仅重跑指定场景段的第二轮生成。"""
    if not app_config.settings.llm_api_key:
        raise RuntimeError("LLM_API_KEY 未配置")
    if not 0 <= scene_index < len(scene_plan):
        raise ValueError("场景段序号超出范围")
    role_ids = [item["id"] for item in selected_humans]
    lyric_total = sum(1 for segment in segments if segment.get("segmentType", "lyric") == "lyric")
    scene_groups = ass_structure._assign_scene_segments(segments, scene_plan)
    client, usage_records = generation_context.AsyncOpenAI(api_key=app_config.settings.llm_api_key, base_url=app_config.settings.llm_base_url, timeout=120, max_retries=0), []
    result = await _generate_scene_shots(
        client,
        scene=scene_plan[scene_index],
        scene_segments=scene_groups[scene_index],
        global_visual=global_visual,
        emotion=emotion,
        selected_humans=selected_humans,
        extra_requirement=extra_requirement,
        scene_index=scene_index,
        role_ids=role_ids,
        lyric_total=lyric_total,
        usage_records=usage_records,
    )
    shots = []
    for local_index, shot in enumerate(result["shots"]):
        shot.update(
            locationId=scene_plan[scene_index]["locationId"],
            locationChange=local_index == 0,
            sceneIndex=scene_index,
            wardrobeByCharacter=scene_plan[scene_index].get("wardrobeByCharacter") or {},
        )
        shots.append(shot)
    return {
        "shots": shots,
        "motifs": result["motifs"],
        "shotStart": sum(len(group) for group in scene_groups[:scene_index]),
        "shotCount": len(shots),
        "usageRecords": usage_records,
        "usage": contract._sum_usage(usage_records),
        "requestId": usage_records[-1].get("requestId") if usage_records else None,
    }
