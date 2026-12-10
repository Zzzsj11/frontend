from __future__ import annotations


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
