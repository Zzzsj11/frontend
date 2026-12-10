from __future__ import annotations

import json
import math
from typing import Any

from app import config as app_config
from app import error_logging, generation_context
from app.llm_policy import outline_contract
from app.prompts import get_prompt
from app.storyboard_prompts import ass_structure, contract, general_structure, model_call


async def _generate_general_story_outline_v2(
    *,
    config: dict[str, Any],
    selected_humans: list[dict[str, Any]],
    on_progress: contract.ProgressCallback | None,
    call_override: contract.LlmCallOverride | None,
) -> dict[str, Any]:
    empty_count = int(config.get("empty_shot_count", 0))
    character_count = int(config.get("character_shot_count", 0))
    expected_count = empty_count + character_count
    role_ids = [item["id"] for item in selected_humans]
    wardrobe_group_count = math.ceil(expected_count / contract.GENERAL_WARDROBE_GROUP_SIZE) if role_ids else 0
    if on_progress:
        await on_progress({"phase": "generating", "shotsDone": 0, "shotsTotal": expected_count})
    system_prompt = await get_prompt("general.story_outline_v2.system")
    rules_prompt = await get_prompt("general.story_outline_v2.rules")
    retry_prompt = await get_prompt("general.story_outline_v2.retry_user")
    suffix_prompt = await get_prompt("common.pure_json_suffix")
    payload = {
        "music": [config.get("genre"), config.get("secondary_category"), config.get("tertiary_category")],
        "look": [config.get("season"), config.get("age_group"), config.get("visual_style")],
        "counts": {"total": expected_count, "empty": empty_count, "character": character_count},
        "seconds": config.get("total_duration", 0),
        "requirement": config.get("extra_requirement", ""),
        "characters": ass_structure._compact_characters(selected_humans),
        "rules": [
            *rules_prompt.render_json(empty_count=empty_count, character_count=character_count),
            *(
                [
                    f"必须额外输出 wardrobeGroups 共 {wardrobe_group_count} 组，每组按全局镜头序号连续覆盖 3 镜，最后一组可不足 3 镜",
                    "服装决策优先级固定为：用户明确要求 > 季节 > 歌曲曲风分类 > 歌词情绪与叙事 > 本组三镜场景和动作 > 光线、主色与视觉风格；wardrobeByCharacter 必须为每个已选人物设计完整服装、鞋履和必要配饰，并严格符合所选季节的温度、天气与穿着逻辑",
                    "同组服装保持一致，相邻组必须明显更换整套服装；服装材质、色彩、层次和正式程度必须服务画面氛围，不得照抄人物参考图原服装",
                ]
                if role_ids
                else []
            ),
        ],
        "schema": {"shots": [{"i": 0, "t": "e|c", "s": "短场景", "b": "短节拍", "c": [], "a": "短动作", "e": "短情绪", "m": "短运镜"}]},
    }
    if role_ids:
        payload["schema"]["wardrobeGroups"] = [
            {
                "groupIndex": index,
                "shotStart": index * contract.GENERAL_WARDROBE_GROUP_SIZE,
                "shotEnd": min(expected_count - 1, index * contract.GENERAL_WARDROBE_GROUP_SIZE + contract.GENERAL_WARDROBE_GROUP_SIZE - 1),
                "visualIntent": "该组三镜的场景、光线、色彩与情绪意境",
                "wardrobeByCharacter": {role_id: "与该组画面氛围协调的完整服装、鞋履与关键配饰" for role_id in role_ids},
            }
            for index in range(wardrobe_group_count)
        ]
    messages = [
        {"role": "system", "content": system_prompt.render() + outline_contract(payload)},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + suffix_prompt.render()},
    ]
    client, usage_records = generation_context.AsyncOpenAI(api_key=app_config.settings.llm_api_key, base_url=app_config.settings.llm_base_url, timeout=120, max_retries=0), []
    last_error: Exception | None = None
    for attempt in range(3):
        operation = "general_story_outline_v2" if attempt == 0 else "general_story_outline_v2_retry"
        try:
            call = call_override or model_call._call
            budget = max(3400, 128 * expected_count + 160 * wardrobe_group_count)
            text = await call(client, messages, budget, usage_records=usage_records, operation=operation, prompt_key=system_prompt.key, prompt_version=system_prompt.version)
            shots = general_structure._check_general_outline_v2(
                contract._extract_json(text),
                expected_count=expected_count,
                empty_count=empty_count,
                character_count=character_count,
                role_ids=role_ids,
            )["shots"]
            return {
                "shots": shots,
                "protocolVersion": "v2",
                "usageRecords": usage_records,
                "usage": contract._sum_usage(usage_records),
                "requestId": usage_records[-1].get("requestId") if usage_records else None,
            }
        except ValueError as exc:
            last_error = exc
            messages.extend([{"role": "assistant", "content": text}, {"role": "user", "content": retry_prompt.render(error=exc)}])
        except Exception as exc:
            raise contract.StoryboardPromptError(str(exc), usage_records=usage_records) from exc
    raise contract.StoryboardPromptError(str(last_error), usage_records=usage_records)


async def generate_general_story_outline(
    *,
    config: dict[str, Any],
    selected_humans: list[dict[str, Any]],
    on_progress: contract.ProgressCallback | None = None,
    call_override: contract.LlmCallOverride | None = None,
) -> dict[str, Any]:
    """通用分镜大纲生成：单轮 LLM 调用，根据曲风/季节/人物/镜头数量规划完整 MV 分镜。"""
    if not app_config.settings.llm_api_key:
        raise RuntimeError("LLM_API_KEY 未配置")
    if app_config.settings.outline_protocol_version == "v2":
        return await _generate_general_story_outline_v2(
            config=config,
            selected_humans=selected_humans,
            on_progress=on_progress,
            call_override=call_override,
        )
    empty_count: int = config.get("empty_shot_count", 0)
    character_count: int = config.get("character_shot_count", 0)
    expected_count = empty_count + character_count
    role_ids = [item["id"] for item in selected_humans]
    wardrobe_group_count = math.ceil(expected_count / contract.GENERAL_WARDROBE_GROUP_SIZE) if role_ids else 0
    total_duration: float = config.get("total_duration", 0)
    if on_progress:
        await on_progress({"phase": "generating", "shotsDone": 0, "shotsTotal": expected_count})
    system_prompt = await get_prompt("general.story_outline.system")
    rules_prompt = await get_prompt("general.story_outline.rules")
    suffix_prompt = await get_prompt("common.pure_json_suffix")
    retry_prompt = await get_prompt("general.story_outline.retry_user")
    system = system_prompt.render()
    payload = {
        "config": {
            "genre": config.get("genre"),
            "secondaryCategory": config.get("secondary_category"),
            "tertiaryCategory": config.get("tertiary_category"),
            "season": config.get("season"),
            "gender": config.get("gender"),
            "ageGroup": config.get("age_group"),
            "visualStyle": config.get("visual_style"),
            "emptyShotCount": empty_count,
            "characterShotCount": character_count,
            "totalDuration": total_duration,
            "extraRequirement": config.get("extra_requirement", ""),
            "overallPrompt": config.get("overall_prompt", ""),
        },
        "selectedCharacters": selected_humans,
        "wardrobeDirection": (
            "每 3 个全局镜头形成一个服装组。服装决策优先级固定为：用户明确要求 > 季节 > 歌曲曲风 > 歌词情绪与叙事 > 场景和动作 > 光线、色彩与视觉风格。"
            "先以所选季节为硬约束，再综合组内场景、曲风、视觉风格、光线、色彩和叙事情绪形成 visualIntent；"
            "为全部已选人物设计并明确写出严格符合季节的完整服装、鞋履和关键配饰；同组一致，相邻组明显换整套，忽略参考图原服装。"
            if role_ids
            else ""
        ),
        "rules": rules_prompt.render_json(expected_count=expected_count, empty_count=empty_count, character_count=character_count),
        "schema": {
            "shots": [
                {
                    "index": 0,
                    "shotType": "empty | character",
                    "outlineScene": "场景描述（环境、时间、光线、色彩、美术风格）",
                    "outlineShot": "镜头描述（人物表演、构图、景别、运镜、镜头内节奏）",
                    "requiredCharacterIds": role_ids,
                    "intent": "叙事意图",
                    "characterAction": "人物镜写具体动作；空镜写环境变化",
                    "emotionalFocus": "情绪重点",
                    "cameraPurpose": "景别与运镜目的",
                }
            ]
        },
    }
    if role_ids:
        payload["schema"]["wardrobeGroups"] = [
            {
                "groupIndex": index,
                "shotStart": index * contract.GENERAL_WARDROBE_GROUP_SIZE,
                "shotEnd": min(expected_count - 1, index * contract.GENERAL_WARDROBE_GROUP_SIZE + contract.GENERAL_WARDROBE_GROUP_SIZE - 1),
                "visualIntent": "该组三镜的场景、光线、色彩与情绪意境",
                "wardrobeByCharacter": {role_id: "与该组画面氛围协调的完整服装、鞋履与关键配饰" for role_id in role_ids},
            }
            for index in range(wardrobe_group_count)
        ]
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + suffix_prompt.render()},
    ]
    client, usage_records = generation_context.AsyncOpenAI(api_key=app_config.settings.llm_api_key, base_url=app_config.settings.llm_base_url, timeout=120, max_retries=0), []
    last_error: Exception | None = None
    for attempt in range(3):
        operation = "general_story_outline" if attempt == 0 else "general_story_outline_retry"
        if on_progress and attempt > 0:
            await on_progress({"phase": "retry", "shotsDone": 0, "shotsTotal": expected_count, "attempt": attempt + 1})
        try:
            call = call_override or model_call._call
            budget = max(4000, 192 * expected_count + 160 * wardrobe_group_count)
            text = await call(client, messages, budget, usage_records=usage_records, operation=operation, prompt_key=system_prompt.key, prompt_version=system_prompt.version)
        except Exception as exc:
            raise contract.StoryboardPromptError(str(exc), usage_records=usage_records) from exc
        try:
            return {
                "shots": general_structure._check_general_outline(
                    contract._extract_json(text),
                    expected_count=expected_count,
                    empty_count=empty_count,
                    character_count=character_count,
                    role_ids=role_ids,
                )["shots"],
                "usageRecords": usage_records,
                "usage": contract._sum_usage(usage_records),
                "requestId": usage_records[-1].get("requestId") if usage_records else None,
                "protocolVersion": "v1",
            }
        except ValueError as exc:
            last_error = exc
            await error_logging.log_background_error(
                path=f"/tasks/general_story_outline/{operation}",
                status_code=502,
                error_type="LLMParseError",
                message=f"通用分镜大纲第{attempt + 1}次解析失败：{type(exc).__name__}",
                response_chars=len(text),
            )
            messages.append({"role": "assistant", "content": text})
            messages.append(
                {
                    "role": "user",
                    "content": retry_prompt.render(error=exc, expected_count=expected_count, empty_count=empty_count, character_count=character_count),
                }
            )
    raise contract.StoryboardPromptError(str(last_error), usage_records=usage_records)
