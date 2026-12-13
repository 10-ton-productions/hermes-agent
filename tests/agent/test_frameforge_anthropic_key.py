"""FrameForge's saved Anthropic key wins; every read failure keeps the env fallback."""

import json
import os
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from agent import anthropic_credentials as ac


@pytest.fixture(autouse=True)
def _isolate_credentials(monkeypatch):
    for name in (
        "ANTHROPIC_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "ANTHROPIC_API_KEY",
        "HERMES_AI_KEY_READ_TOKEN",
        "FRAMEFORGE_API_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ac, "_resolve_anthropic_pool_token", lambda **_kwargs: None)
    monkeypatch.setattr(ac, "read_claude_code_credentials", lambda: None)
    ac._FRAMEFORGE_KEY_CACHE.clear()
    yield
    ac._FRAMEFORGE_KEY_CACHE.clear()


def _enable_read(monkeypatch):
    monkeypatch.setenv("FRAMEFORGE_API_URL", "https://frameforge.test/")
    monkeypatch.setenv("HERMES_AI_KEY_READ_TOKEN", "READ_TOKEN")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ENV_KEY")


def _json_opener(payload):
    response = MagicMock()
    response.read.return_value = json.dumps(payload).encode("utf-8")
    opener = MagicMock()
    opener.return_value.__enter__.return_value = response
    return opener, response


def _http_error(status):
    return urllib.error.HTTPError("https://frameforge.test", status, "request failed", None, None)


def test_saved_key_200_uses_saved_key_and_authenticated_endpoint(monkeypatch):
    _enable_read(monkeypatch)
    opener, _response = _json_opener(
        {"provider": "anthropic", "key": "SAVED_KEY", "readAt": "2026-12-13T00:00:00Z"}
    )
    with patch.object(ac, "open_credentialed_url", opener) as open_url:
        assert ac.resolve_anthropic_token() == "SAVED_KEY"
    request = open_url.call_args.args[0]
    assert request.full_url == "https://frameforge.test/api/v1/frameforge/ai-keys/anthropic"
    assert request.get_header("Authorization") == "Bearer READ_TOKEN"
    assert open_url.call_args.kwargs["timeout"] == 5.0


def test_missing_saved_key_404_falls_back_to_env(monkeypatch):
    _enable_read(monkeypatch)
    with patch.object(ac, "open_credentialed_url", side_effect=_http_error(404)):
        assert ac.resolve_anthropic_token() == "ENV_KEY"


@pytest.mark.parametrize("failure", [_http_error(500), urllib.error.URLError("offline"), TimeoutError()])
def test_read_failures_fall_back_to_env(monkeypatch, failure):
    _enable_read(monkeypatch)
    with patch.object(ac, "open_credentialed_url", side_effect=failure):
        assert ac.resolve_anthropic_token() == "ENV_KEY"


def test_unset_read_token_skips_fetch(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ENV_KEY")
    monkeypatch.setenv("FRAMEFORGE_API_URL", "https://frameforge.test")
    with patch.object(ac, "open_credentialed_url") as open_url:
        assert ac.resolve_anthropic_token() == "ENV_KEY"
    open_url.assert_not_called()


def test_saved_key_is_cached_for_30_seconds(monkeypatch):
    _enable_read(monkeypatch)
    opener, response = _json_opener({"provider": "anthropic", "key": "SAVED_ONE"})
    response.read.side_effect = [
        json.dumps({"provider": "anthropic", "key": "SAVED_ONE"}).encode("utf-8"),
        json.dumps({"provider": "anthropic", "key": "SAVED_TWO"}).encode("utf-8"),
    ]
    with patch.object(ac, "open_credentialed_url", opener) as open_url, patch.object(
        ac.time, "monotonic", side_effect=[100.0, 101.0, 131.0]
    ):
        assert ac.resolve_anthropic_token() == "SAVED_ONE"
        assert ac.resolve_anthropic_token() == "SAVED_ONE"
        assert ac.resolve_anthropic_token() == "SAVED_TWO"
    assert open_url.call_count == 2


def test_missing_key_response_is_also_cached(monkeypatch):
    _enable_read(monkeypatch)
    with patch.object(ac, "open_credentialed_url", side_effect=_http_error(404)) as open_url, patch.object(
        ac.time, "monotonic", side_effect=[100.0, 101.0]
    ):
        assert ac.resolve_anthropic_token() == "ENV_KEY"
        assert ac.resolve_anthropic_token() == "ENV_KEY"
    open_url.assert_called_once()


def test_cache_does_not_cross_profile_homes(monkeypatch):
    _enable_read(monkeypatch)
    opener, response = _json_opener({"provider": "anthropic", "key": "PROFILE_ONE"})
    response.read.side_effect = [
        json.dumps({"provider": "anthropic", "key": "PROFILE_ONE"}).encode("utf-8"),
        json.dumps({"provider": "anthropic", "key": "PROFILE_TWO"}).encode("utf-8"),
    ]
    monkeypatch.setattr(ac, "hermes_home_key", lambda: os.environ["HERMES_HOME"])
    with patch.object(ac, "open_credentialed_url", opener) as open_url:
        monkeypatch.setenv("HERMES_HOME", "/tmp/hermes-profile-one")
        assert ac.resolve_anthropic_token() == "PROFILE_ONE"
        monkeypatch.setenv("HERMES_HOME", "/tmp/hermes-profile-two")
        assert ac.resolve_anthropic_token() == "PROFILE_TWO"
    assert open_url.call_count == 2


def test_key_and_bearer_never_enter_logs(monkeypatch, caplog):
    _enable_read(monkeypatch)
    caplog.set_level("DEBUG", logger=ac.__name__)
    opener, _response = _json_opener({"provider": "anthropic", "key": "SAVED_KEY"})
    with patch.object(ac, "open_credentialed_url", opener):
        assert ac.resolve_anthropic_token() == "SAVED_KEY"
    ac._FRAMEFORGE_KEY_CACHE.clear()
    failure = urllib.error.URLError("SAVED_KEY READ_TOKEN")
    with patch.object(ac, "open_credentialed_url", side_effect=failure):
        assert ac.resolve_anthropic_token() == "ENV_KEY"
    assert "SAVED_KEY" not in caplog.text
    assert "READ_TOKEN" not in caplog.text
