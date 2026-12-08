"""10 Ton patches hand-merged onto upstream v1.0.0: the behaviours the merge could have lost.

* a human claim preempts an automated one-shot holder (and nothing else does),
* the sidebar ACL treats an in-process call as internal and an identified caller as filtered.
"""

import itertools
from types import SimpleNamespace

import pytest

from hermes_cli import active_sessions
from hermes_cli.active_sessions import (
    AUTOMATED_TURN_KEY,
    SESSION_NOT_OWNED,
    active_session_registry_snapshot,
    try_acquire_active_session,
)

_seq = itertools.count()


@pytest.fixture(autouse=True)
def _isolated_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))


def _claim(session_id, surface, automated=False):
    metadata = {"live_session_id": f"live-{next(_seq)}"}
    if automated:
        metadata[AUTOMATED_TURN_KEY] = True
    return try_acquire_active_session(
        session_id=session_id, surface=surface, config={}, metadata=metadata)


def test_human_claim_preempts_automated_holder(monkeypatch):
    killed = []
    monkeypatch.setattr(active_sessions, "_terminate_preempted", lambda entry: killed.append(entry) or True)
    held, _ = _claim("S", "cli", automated=True)
    assert held is not None

    lease, refusal = _claim("S", "desktop")

    assert refusal is None and lease is not None
    assert len(killed) == 1
    assert len(active_session_registry_snapshot()) == 1


def test_human_claim_is_refused_when_the_automated_holder_will_not_stop(monkeypatch):
    monkeypatch.setattr(active_sessions, "_terminate_preempted", lambda entry: False)
    _claim("S", "cli", automated=True)

    lease, refusal = _claim("S", "desktop")

    assert lease is None and refusal.reason == SESSION_NOT_OWNED


def test_interactive_holder_is_never_preempted(monkeypatch):
    monkeypatch.setattr(active_sessions, "_terminate_preempted", lambda entry: pytest.fail("preempted a human"))
    _claim("S", "tui")

    lease, refusal = _claim("S", "desktop")

    assert lease is None and refusal.reason == SESSION_NOT_OWNED


def test_automated_claim_never_preempts(monkeypatch):
    monkeypatch.setattr(active_sessions, "_terminate_preempted", lambda entry: pytest.fail("automation preempted"))
    _claim("S", "cli", automated=True)

    lease, refusal = _claim("S", "cli", automated=True)

    assert lease is None and refusal.reason == SESSION_NOT_OWNED


def test_sidebar_acl_internal_call_is_unrestricted_and_identified_caller_is_filtered(monkeypatch):
    from hermes_cli import profile_acl
    from hermes_cli.web_routers import profiles

    assert profiles._acl_visible_profiles(None) is None

    identity = SimpleNamespace(email="artist@example.com", user_id="u1", provider="google")
    request = SimpleNamespace(state=SimpleNamespace(session=identity))
    monkeypatch.setattr(profile_acl, "identity_from", lambda session: "artist@example.com")
    monkeypatch.setattr(profile_acl, "allowed_profiles", lambda ident: {"artist"})
    assert profiles._acl_visible_profiles(request) == {"artist"}
    assert profiles._acl_cache_token(request) == ("__acl__", frozenset({"artist"}))

    def boom(ident):
        raise RuntimeError("acl broken")

    monkeypatch.setattr(profile_acl, "allowed_profiles", boom)
    assert profiles._acl_visible_profiles(request) == set()


def test_session_privacy_gate_guards_every_session_route():
    from hermes_cli.web_routers import sessions

    for router in (sessions.list_router, sessions.search_router, sessions.manage_router):
        assert router.routes, "router has no routes: the gate was appended before any route existed"
        for route in router.routes:
            gates = [d.dependency for d in route.dependencies]
            assert sessions._session_privacy_gate in gates, f"{route.path} is not behind the privacy gate"
