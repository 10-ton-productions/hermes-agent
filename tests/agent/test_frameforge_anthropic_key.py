"""10 Ton's native Anthropic client reads FrameForge's saved key per request."""

import io
import json
import urllib.error

from agent import anthropic_adapter
from agent import frameforge_anthropic_key as frameforge_key


def _response(key):
    return io.BytesIO(json.dumps({"provider": "anthropic", "key": key, "readAt": "2026-12-13T00:00:00Z"}).encode())


def test_saved_key_is_read_per_call_with_environment_fallback(monkeypatch, caplog):
    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "test-read-token")
    replies = [
        _response("saved-key-one"),
        _response("saved-key-two"),
        urllib.error.HTTPError(frameforge_key._KEY_URL, 404, "not found", {}, None),
    ]
    requests = []

    def open_reply(request, *, timeout):
        requests.append((request, timeout))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(frameforge_key, "open_credentialed_url", open_reply)
    provider = frameforge_key.frameforge_anthropic_key_provider("environment-fallback")

    assert provider is not None
    assert provider() == "saved-key-one"
    assert provider() == "saved-key-two"
    assert provider() == "environment-fallback"
    assert len(requests) == 3
    assert all(request.get_header("Authorization") == "Bearer test-read-token" for request, _ in requests)
    assert all(timeout == 5 for _, timeout in requests)
    assert "saved-key-one" not in caplog.text
    assert "saved-key-two" not in caplog.text
    assert "test-read-token" not in caplog.text


def test_provider_is_disabled_without_read_token_or_for_oauth_fallback(monkeypatch):
    monkeypatch.delenv("HERMES_AI_KEY_READ_TOKEN", raising=False)
    assert frameforge_key.frameforge_anthropic_key_provider("environment-fallback") is None
    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "test-read-token")
    assert frameforge_key.frameforge_anthropic_key_provider("cc-oauth-fallback") is None


def test_custom_anthropic_route_keeps_its_own_credential(monkeypatch):
    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "test-read-token")
    assert anthropic_adapter._frameforge_saved_key("proxy-key", "https://proxy.example", "anthropic") == "proxy-key"


def test_native_anthropic_client_installs_saved_key_provider(monkeypatch):
    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "test-read-token")
    monkeypatch.setattr(anthropic_adapter, "_require_sdk", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(frameforge_key, "open_credentialed_url", lambda *_args, **_kwargs: _response("saved-key"))
    captured = {}

    def fake_hook(token_provider, *args, **kwargs):
        captured["provider"] = token_provider
        return object()

    monkeypatch.setattr(anthropic_adapter, "_build_anthropic_client_with_bearer_hook", fake_hook)
    anthropic_adapter.build_anthropic_client("environment-fallback", provider="anthropic")

    assert captured["provider"]() == "saved-key"
