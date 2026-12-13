"""10 Ton's native Anthropic client reads FrameForge's saved key per request."""

import io
import json
import urllib.error

import pytest

from agent import anthropic_adapter
from agent import frameforge_anthropic_key as frameforge_key


def _response(key):
    return io.BytesIO(json.dumps({"provider": "anthropic", "key": key, "readAt": "2026-12-13T00:00:00Z"}).encode())


def _http_error(status):
    return urllib.error.HTTPError(frameforge_key._KEY_URL, status, "read failed", {}, None)


def test_saved_key_is_read_per_call_with_environment_fallback(monkeypatch, caplog):
    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "test-read-token")
    replies = [_response("saved-key-one"), _response("saved-key-two"), _http_error(404)]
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


@pytest.mark.parametrize("status", [401, 503])
def test_auth_and_read_failures_use_environment_fallback_without_leaking(monkeypatch, caplog, status):
    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "test-read-token")

    def fail_read(*_args, **_kwargs):
        raise _http_error(status)

    monkeypatch.setattr(frameforge_key, "open_credentialed_url", fail_read)
    provider = frameforge_key.frameforge_anthropic_key_provider("environment-fallback")

    assert provider is not None
    assert provider() == "environment-fallback"
    assert str(status) in caplog.text
    assert "test-read-token" not in caplog.text
    assert "environment-fallback" not in caplog.text


def test_provider_is_disabled_without_read_token_or_for_oauth_fallback(monkeypatch):
    monkeypatch.delenv("HERMES_AI_KEY_READ_TOKEN", raising=False)
    assert frameforge_key.frameforge_anthropic_key_provider("environment-fallback") is None
    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "test-read-token")
    assert frameforge_key.frameforge_anthropic_key_provider("cc-oauth-fallback") is None


def test_custom_anthropic_route_keeps_its_own_credential(monkeypatch):
    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "test-read-token")
    assert anthropic_adapter._frameforge_saved_key("proxy-key", "https://proxy.example") == "proxy-key"


def test_native_anthropic_client_sends_saved_key_as_api_key_per_request(monkeypatch):
    import httpx

    class FakeSdk:
        @staticmethod
        def Omit():
            return object()

        @staticmethod
        def Anthropic(**kwargs):
            return kwargs

    reads = []

    def open_reply(*_args, **_kwargs):
        reads.append(True)
        return _response("saved-key")

    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "test-read-token")
    monkeypatch.setattr(anthropic_adapter, "_require_sdk", lambda *_args, **_kwargs: FakeSdk)
    monkeypatch.setattr(anthropic_adapter, "normalize_proxy_env_vars", lambda: None)
    monkeypatch.setattr(frameforge_key, "open_credentialed_url", open_reply)

    kwargs = anthropic_adapter.build_anthropic_client("environment-fallback")
    assert reads == [], "client construction must not probe the key or classify it with an extra read"
    http_client = kwargs["http_client"]
    try:
        request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        http_client.event_hooks["request"][0](request)
        assert request.headers["x-api-key"] == "saved-key"
        assert "Authorization" not in request.headers
        assert len(reads) == 1
    finally:
        http_client.close()
