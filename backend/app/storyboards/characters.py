from __future__ import annotations

from app.models import DigitalHumanModel


def _identity_only_human(item: DigitalHumanModel) -> dict[str, str]:
    """发送给分镜模型的最小人物身份信息，禁止人物库服装/年代/曲风污染当前 MV。"""
    identity = "，".join(value for value in (item.age_description, item.gender) if value) or item.name
    return {
        "id": item.id,
        "name": item.name,
        "gender": item.gender or "",
        "ageDescription": item.age_description or "",
        "identityDescription": identity,
    }


def _general_character_composition(shot: dict, config: dict, selected_humans: list[dict]) -> dict | None:
    if shot.get("shotType") != "character":
        return None
    humans_by_id = {str(item.get("id")): item for item in selected_humans}
    selected = [humans_by_id[item_id] for item_id in shot.get("requiredCharacterIds", []) if item_id in humans_by_id]
    if selected:
        demographics = ["".join(value for value in (str(item.get("ageDescription") or ""), str(item.get("gender") or "")) if value) or "人物" for item in selected]
    else:
        gender = str(config.get("gender") or "人物")
        age = str(config.get("age_group") or "")
        if gender in {"男女", "女女", "男男"}:
            genders = {"男女": ("男性", "女性"), "女女": ("女性", "女性"), "男男": ("男性", "男性")}[gender]
            demographics = [f"{age}{item}" for item in genders]
        elif gender.startswith("多"):
            demographics = [f"{age}{gender}"]
        else:
            demographics = [f"{age}{'女性' if gender == '女' else '男性' if gender == '男' else gender}"]
    count = len(demographics)
    count_label = {1: "单人", 2: "双人", 3: "三人"}.get(count, f"{count}人")
    demographic_label = "/".join(demographics)
    return {
        "count": count,
        "countLabel": count_label,
        "demographicLabel": demographic_label,
        "label": f"人物镜*{count_label}*{demographic_label}",
        "protagonists": [str(item.get("identityDescription") or item.get("name") or demographics[index]) for index, item in enumerate(selected)],
    }
