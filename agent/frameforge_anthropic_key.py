"""10 Ton: resolve native Anthropic keys from FrameForge for each request."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from http.client import HTTPException

from agent.anthropic_credentials import _is_oauth_token
from agent.secret_scope import get_secret
from hermes_cli.urllib_security import open_credentialed_url

_KEY_URL = "https://frameforge.10ton.com/api/v1/frameforge/ai-keys/anthropic"
_READ_TOKEN_ENV = "HERMES_AI_KEY_READ_TOKEN"
_TIMEOUT_SECONDS = 5

logger = logging.getLogger(__name__)


def _read_saved_key(token: str) -> str | None:
    request = urllib.request.Request(
        _KEY_URL,
        headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
    )
    try:
        with open_credentialed_url(request, timeout=_TIMEOUT_SECONDS) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        log = logger.debug if exc.code == 404 else logger.warning
        log("FrameForge saved Anthropic key read returned HTTP %s; using the environment fallback", exc.code)
        exc.close()
        return None
    except (OSError, ValueError, HTTPException) as exc:
        logger.warning(
            "FrameForge saved Anthropic key read failed (%s); using the environment fallback",
            type(exc).__name__,
        )
        return None
    if not isinstance(payload, dict) or payload.get("provider") != "anthropic":
        logger.warning("FrameForge saved Anthropic key response was invalid; using the environment fallback")
        return None
    key = payload.get("key")
    key = key.strip() if isinstance(key, str) else ""
    if not key or _is_oauth_token(key):
        logger.warning("FrameForge saved Anthropic key response had no usable Console key; using the environment fallback")
        return None
    return key


class _FrameForgeConsoleKeyProvider:
    # The saved key is a Console key even when the environment fallback is not; avoid a second
    # read just to classify the callable as OAuth while constructing the client.
    _frameforge_console_key = True

    def __init__(self, fallback: str) -> None:
        self._fallback = fallback

    def __call__(self) -> str:
        token = (get_secret(_READ_TOKEN_ENV) or "").strip()
        return (_read_saved_key(token) if token else None) or self._fallback


def frameforge_anthropic_key_provider(fallback: str) -> Callable[[], str] | None:
    """Return a per-request saved-key provider when the shared read token is configured."""
    if not (get_secret(_READ_TOKEN_ENV) or "").strip() or _is_oauth_token(fallback):
        return None
    return _FrameForgeConsoleKeyProvider(fallback)
