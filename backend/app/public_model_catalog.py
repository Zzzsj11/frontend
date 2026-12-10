"""Project model selection fields without exposing upstream routing or diagnostics."""


def _scalars(item, keys):
    return {key: item[key] for key in keys if key in item and isinstance(item[key], (str, float, int, bool))}


def public_capabilities(capabilities):
    if not isinstance(capabilities, dict):
        return {}
    result = _scalars(
        capabilities,
        (
            "providerCode",
            "sortOrder",
            "executionConcurrency",
            "audioToggle",
            "watermarkToggle",
            "nativeAudio",
            "referenceTotalMax",
            "referenceAudioRequiresVisual",
            "defaultDuration",
            "structuredOutput",
        ),
    )
    for key in ("ratios", "resolutions", "referenceResolutions", "durationOptions", "h3Modes", "referenceModes"):
        items = capabilities.get(key)
        if isinstance(items, list):
            result[key] = [item for item in items if isinstance(item, (str, int, float))]
    for key in ("durations", "referenceImage", "referenceVideo", "referenceAudio"):
        if isinstance(capabilities.get(key), dict):
            result[key] = _scalars(capabilities[key], ("min", "max"))
    if isinstance(capabilities.get("billing"), dict):
        result["billing"] = _scalars(capabilities["billing"], ("provider", "billingMode", "balanceCheck", "currency", "unitPricePerSecond"))
    if isinstance(capabilities.get("resolutionLabels"), dict):
        result["resolutionLabels"] = _scalars(capabilities["resolutionLabels"], [*result.get("resolutions", []), *result.get("referenceResolutions", [])])
    return result


def public_platform_model(item):
    model = _scalars(item, ("id", "name", "kind", "object", "owned_by", "created"))
    if "capabilities" in item:
        model["capabilities"] = public_capabilities(item["capabilities"])
    return model


def public_channels(catalog):
    items = []
    for item in catalog.get("channels", []):
        if not isinstance(item, dict) or not isinstance(item.get("channel"), str):
            continue
        row = _scalars(item, ("channel", "name", "priority", "available", "unavailable_reason"))
        row.setdefault("name", row["channel"])
        row.setdefault("priority", 100)
        row.setdefault("available", False)
        row.setdefault("unavailable_reason", None)
        items.append(row)
    return {"selection_parameter": "channel", "channels": items}
