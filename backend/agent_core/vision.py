"""Whether the active model reads images."""
from __future__ import annotations

import logging

log = logging.getLogger("spline")

TEXT_ONLY = ("deepseek-chat", "deepseek-reasoner", "gpt-oss-120b")


def _platform_models() -> dict:
    """{model id: {"vision": bool}} from configured model metadata."""
    try:
        import llm
        return {k: {"vision": v} for k, v in llm.model_vision_map().items()}
    except Exception:   # noqa: BLE001 - no answer: the local list decides
        log.debug("model capabilities not read", exc_info=True)
        return {}


def sees_images(model: str) -> bool:
    """False when the model takes no images, or it is a known text-only model."""
    name = str(model or "").strip()
    if not name:
        return True
    caps = _platform_models().get(name)
    if isinstance(caps, dict) and "vision" in caps:
        return bool(caps["vision"])
    return not any(name == t or name.startswith(t + "-") for t in TEXT_ONLY)


TEXT_ONLY_NOTE = ("This model reads text only, so image tools are off this turn. Use the text tools instead (candidate "
                  "quantity previews, room_facts, sheet text), or ask the person to look at the sheet.")
