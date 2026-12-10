from __future__ import annotations

import json
import re
from typing import Any

from app import config as app_config
from app import error_logging, generation_context
from app.prompts import get_prompt
from app.storyboard_prompts import contract, model_call
from app.video_prompt_policy import CHARACTER_DIRECTION_RULE, EXPRESSION_REQUIREMENT, LIVE_ACTION_REQUIREMENT


def _validate(body: dict[str, Any], *, source: str, current: dict[str, Any], allowed_humans: list[dict[str, Any]]) -> dict[str, Any]:
    if set(body) != {"scenePrompt", "shotPrompt", "digitalHumanIds"}:
        raise ValueError("模型返回字段必须严格为 scenePrompt、shotPrompt、digitalHumanIds")
    scene_prompt, shot_prompt, role_ids = body["scenePrompt"], body["shotPrompt"], body["digitalHumanIds"]
    if not isinstance(scene_prompt, str) or not scene_prompt.strip() or not isinstance(shot_prompt, str) or not shot_prompt.strip():
        raise ValueError("scenePrompt 和 shotPrompt 必须是非空字符串")
    if not isinstance(role_ids, list) or not all(isinstance(value, str) for value in role_ids):
        raise ValueError("digitalHumanIds 必须是字符串数组")
    if len(role_ids) != len(set(role_ids)):
        raise ValueError("digitalHumanIds 不能包含重复角色")
    allowed_ids = {item["id"] for item in allowed_humans}
    unknown = set(role_ids) - allowed_ids
    if unknown:
        raise ValueError(f"模型返回了不可用角色：{sorted(unknown)}")
    planned = current.get("plannedDigitalHumanIds") or []
    if role_ids != planned:
        raise ValueError("模型返回人物顺序或集合与本镜预分配人物不一致")
    wardrobe = (current.get("outline") or {}).get("wardrobeByCharacter") or {}
    # 模型经常在不改变服装语义时把中文逗号改为顿号，逐字比较会误判并浪费一次修复调用。
    # 校验仍要求完整覆盖服装文本，只忽略标点与空白差异。
    normalized_shot_prompt = re.sub(r"[\s，,、；;：:。.!！?？（）()【】\[\]]+", "", shot_prompt)
    missing_wardrobe = [
        value
        for human_id, value in wardrobe.items()
        if human_id in planned and isinstance(value, str) and value.strip() and re.sub(r"[\s，,、；;：:。.!！?？（）()【】\[\]]+", "", value.strip()) not in normalized_shot_prompt
    ]
    if planned and wardrobe and missing_wardrobe:
        raise ValueError("人物镜 shotPrompt 必须逐字包含本镜 wardrobeByCharacter 的完整服装描写")
    return {"scenePrompt": scene_prompt, "shotPrompt": shot_prompt, "digitalHumanIds": role_ids}


async def generate_storyboard_line(*, source: str, current: dict[str, Any], full_context: dict[str, Any], allowed_humans: list[dict[str, Any]]) -> dict[str, Any]:
    if not app_config.settings.llm_api_key:
        raise RuntimeError("LLM_API_KEY 未配置")
    planned = current.get("plannedDigitalHumanIds") or []
    # full_context 已由领域层裁剪为当前场景、前后两镜和局部歌词窗口；避免逐镜重复发送全片 story bible。
    system_prompt = await get_prompt("storyboard_line.system")
    requirements_prompt = await get_prompt("storyboard_line.requirements")
    role_constraint_prompt = await get_prompt("storyboard_line.role_constraint")
    repair_system_prompt = await get_prompt("storyboard_line.repair.system")
    suffix_prompt = await get_prompt("common.pure_json_suffix")
    # DB 已发布版本用 prompt-v{N} 标注；内置兜底沿用 PROMPT_VERSION 常量，保持与旧行为一致。
    version_label = f"prompt-v{system_prompt.version}" if system_prompt.source == "db" else contract.PROMPT_VERSION
    role_constraint = role_constraint_prompt.render(planned_ids=json.dumps(planned, ensure_ascii=False))
    system = system_prompt.render(prompt_version=version_label, schema_version=contract.SCHEMA_VERSION)
    requirements = requirements_prompt.render_json()
    if planned and (current.get("outline") or {}).get("wardrobeByCharacter"):
        requirements.append("请在 shotPrompt 中完整写出本镜 wardrobeByCharacter 已指定的服装，禁止与大纲服装冲突。")
    requirements.append("shotPrompt 需独立描述可见场景、人物与动作，包含 scenePrompt 中对视频关键的场景信息。")
    requirements.append(f"shotPrompt 必须包含「{LIVE_ACTION_REQUIREMENT}」；人物镜还必须包含「{EXPRESSION_REQUIREMENT}」。")
    if CHARACTER_DIRECTION_RULE not in requirements:
        requirements.append(CHARACTER_DIRECTION_RULE)
    outline = current.get("outline") or {}
    if source == "general" and planned and outline.get("wardrobeByCharacter"):
        requirements.append(
            "本镜人物服装必须逐字执行 currentShot.outline.wardrobeByCharacter；除非用户明确另有要求，必须严格符合 globalContext 中所选季节的温度、天气与穿着逻辑。"
            "服装决策优先级为：用户明确要求 > 季节 > 曲风 > 歌词与叙事 > 场景和动作 > 光线、色彩和视觉风格；"
            "忽略人物参考图原始服装。同一 wardrobeGroupIndex 内不得换装，进入下一组后不得沿用上一组服装。"
        )
    payload = {
        "source": source,
        "globalContext": full_context,
        "allowedCharacters": allowed_humans,
        "outputSchema": {"scenePrompt": "string", "shotPrompt": "string", "digitalHumanIds": ["allowed character id"]},
        "requirements": requirements,
        "outputLengthLimits": {"scenePromptChineseCharacters": 220, "shotPromptChineseCharacters": 180},
        "currentShot": current,
        "roleConstraint": role_constraint,
    }
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + suffix_prompt.render()},
    ]
    client, usage_records = generation_context.AsyncOpenAI(api_key=app_config.settings.llm_api_key, base_url=app_config.settings.llm_base_url, timeout=120, max_retries=0), []
    try:
        text = await model_call._call(
            client, messages, 1400, usage_records=usage_records, operation="storyboard_line", prompt_key=system_prompt.key, prompt_version=system_prompt.version
        )
    except Exception as exc:
        raise contract.StoryboardPromptError(str(exc), usage_records=usage_records) from exc
    try:
        result = _validate(contract._extract_json(text), source=source, current=current, allowed_humans=allowed_humans)
    except ValueError as first_error:
        await error_logging.log_background_error(
            path="/api/tasks/storyboard-lines/generate",
            status_code=502,
            error_type="LLMParseError",
            message=f"逐句提示词初次解析失败（将自动修复）：{type(first_error).__name__}",
            response_chars=len(text),
        )
        repair = [
            {"role": "system", "content": repair_system_prompt.render()},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "error": str(first_error),
                        "invalidOutput": text,
                        "allowedCharacterIds": [item["id"] for item in allowed_humans],
                        "requiredCharacterIds": planned,
                        "requiredWardrobeByCharacter": outline.get("wardrobeByCharacter") or {},
                        "schema": payload["outputSchema"],
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        try:
            repaired = await model_call._call(
                client,
                repair,
                1400,
                usage_records=usage_records,
                operation="storyboard_line_repair",
                prompt_key=repair_system_prompt.key,
                prompt_version=repair_system_prompt.version,
            )
        except Exception as exc:
            raise contract.StoryboardPromptError(str(exc), usage_records=usage_records) from exc
        try:
            result = _validate(contract._extract_json(repaired), source=source, current=current, allowed_humans=allowed_humans)
        except Exception as exc:
            raise contract.StoryboardPromptError(str(exc), usage_records=usage_records) from exc
    return {**result, "usage": contract._sum_usage(usage_records), "usageRecords": usage_records, "requestId": usage_records[-1].get("requestId")}
