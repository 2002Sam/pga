"""Model IDs used by the Antigravity CLI."""

EFFORTS = ("low", "medium", "high", "xhigh", "max")
LEGACY_MODELS = {
    "gemini-4-neon": ("high", "xhigh", "medium", "low"),
    "gemini-4-carbon": ("high", "medium", "low"),
}
FALLBACK_MODELS = [f"{base}-{level}" for base, levels in LEGACY_MODELS.items() for level in levels]


def model_id(model: str, effort: str | None = None) -> str:
    levels = LEGACY_MODELS.get(model)
    if not levels:
        return model
    if effort == "max" and "xhigh" in levels:
        effort = "xhigh"
    level = effort if effort in levels else "high"
    return f"{model}-{level}"


def has_embedded_effort(model: str) -> bool:
    return model.rpartition("-")[2] in EFFORTS


def is_orchestrator(model: str) -> bool:
    return model == "gemini-pro-orchestrator" or model.startswith("gemini-pro-orchestrator-")


def supports_effort_flag(model: str) -> bool:
    return not (has_embedded_effort(model) or is_orchestrator(model))
