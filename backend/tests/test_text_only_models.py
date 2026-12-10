"""A text-only model is never sent a drawing image, and a refused request is not called unreachable."""
import base64

import pytest

import chat_runtime
from agent_runtime.cerebras_provider import ProviderFailure, UnsupportedCapability
from agent_runtime.openai_compatible_provider import OpenAICompatibleClient

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 32).decode()
HISTORY = [
    {"role": "user", "content": "trace the corridor main"},
    {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "get_candidates_image", "input": {}}]},
    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": [
        {"type": "text", "text": "the candidates"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}]}]},
]


def _client(vision):
    return OpenAICompatibleClient(base_url="https://ai.example.test/v1", model="deepseek-chat", sdk=object(),
                                  service="AI Gateway", provider="openai_compatible", supports_images=True, honor_model=True,
                                  models_source=lambda: {"deepseek-chat", "vision-model"}, vision_source=lambda: vision)


def _payload(client, model="deepseek-chat"):
    return client.messages.payload({"model": model, "system": "s", "messages": HISTORY, "tools": [],
                                    "max_tokens": 100})


def test_a_model_listed_as_text_only_is_not_sent_the_image():
    with pytest.raises(UnsupportedCapability) as e:
        _payload(_client({"deepseek-chat": False, "vision-model": True}))
    assert "deepseek-chat reads text only" in str(e.value) and "no model request was sent" in str(e.value)


def test_a_vision_model_and_a_model_without_caps_still_get_it():
    for vision, model in (({"deepseek-chat": False, "vision-model": True}, "vision-model"), ({}, "deepseek-chat")):
        body = _payload(_client(vision), model)
        assert body["model"] == model
        assert any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
                   for m in body["messages"])


def test_model_vision_capabilities_map_checks_vertex_and_cli_models():
    import llm
    from agent_core import vision
    caps = llm.model_vision_map()
    assert caps["gemini-2.5-flash"] is True
    assert caps["claude-sonnet-4-5@20250929"] is True
    assert vision.sees_images("gemini-2.5-flash") is True
    assert vision.sees_images("deepseek-chat") is False


@pytest.mark.parametrize("status, code", [(400, "error"), (413, "error"), (409, "error"), (None, "provider_unreachable"),
                                          (429, "rate_limited"), (401, "signed_out"), (403, "key_rejected")])
def test_a_refused_request_is_not_called_unreachable(status, code):
    got, message = chat_runtime.classify_error(ProviderFailure("AI service request failed", status))
    assert got == code
    if code == "error":
        assert "refused this model request" in message and "reach" not in message
