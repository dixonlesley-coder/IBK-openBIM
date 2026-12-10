"""The Assistant names an ended AI sign-in and an AI service failure in plain words."""
import ai_features
import chat_runtime
from agent_runtime.cerebras_provider import ProviderFailure


class _Status(Exception):
    def __init__(self, status):
        self.status_code = status
        super().__init__(f"status {status}")


def test_an_ended_sign_in_says_sign_in_again():
    for e in (ai_features.AiSignInRequired(feature="hosted_models"),
              ProviderFailure("request failed", 401, "provider_access_denied"),
              _Status(401)):
        code, message = chat_runtime.classify_error(e)
        assert code == "signed_out", e
        assert message.startswith("Your Google or Claude AI sign-in ended. Sign in again")


def test_a_platform_failure_says_try_again():
    for e in (ai_features.AiFeatureError("AI service answered 500", status=500),
              ProviderFailure("request failed", 500, "provider_failure"),
              ProviderFailure("request failed", 502, "provider_failure"),
              _Status(500)):
        code, message = chat_runtime.classify_error(e)
        assert code == "service_error", e
        assert message.startswith("The AI service had a problem. Try again")


def test_the_others_keep_their_meaning():
    assert chat_runtime.classify_error(ai_features.AiFeatureError("AI service unreachable (ConnectError)", status=503))[0] == "service_error"
    assert chat_runtime.classify_error(ai_features.AiFeatureError("AI service unreachable (ConnectError)", status=0))[0] == "provider_unreachable"
    assert chat_runtime.classify_error(ai_features.AiFeatureError("AI service answered 429", status=429))[0] == "rate_limited"
    assert chat_runtime.classify_error(ProviderFailure("request failed", 403, "provider_access_denied"))[0] == "key_rejected"
    assert chat_runtime.classify_error(ProviderFailure("request failed", 429, "provider_rate_limited"))[0] == "rate_limited"
    assert chat_runtime.classify_error(ProviderFailure("stream failed", None, "provider_failure"))[0] == "provider_unreachable"
    assert chat_runtime.classify_error(_Status(503))[0] == "overloaded"


def test_the_chat_route_answers_them_with_their_codes(monkeypatch):
    import main
    assert main._CHAT_ERROR_HTTP["signed_out"] == 403, "never 401: that would sign the app's own session out"
    assert main._CHAT_ERROR_HTTP["service_error"] == 502
