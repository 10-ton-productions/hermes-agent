#!/usr/bin/env python3
"""CLI auth identity.

RESTORED 2026-10-21 by alfred. Not the upstream module — a faithful stopgap. Replace via
`hermes update` at the first opportunity.

WHAT HAPPENED: at 09:30 today a fleet bot wrote its row-0073 investigation script (an SSH
diagnostic that even `print`s at import time) over this file. The install is editable
(`__editable__.hermes_agent-0.21.4.pth`) with no git and no surviving __pycache__, so the original
was unrecoverable from this box. Result: `cli_commands_mixin.py:35` and `cli_session_mixin.py:17`
both failed to import `current_cli_auth_user_id`, so every `hermes -p <profile> chat` invocation
died — which silently took out the fleet dispatcher, the only thing that wakes a bot. The
dispatcher logged `transport_lost` for six owners and marked two rows `row_dead` at 16:23Z.

SCOPE, MEASURED BEFORE WRITING: the entire dependency surface is the single symbol
`current_cli_auth_user_id`, imported by exactly those two modules and used solely as
`user_id=current_cli_auth_user_id()` when a session row is created.

WHY RETURNING None IS SAFE: `sessions.user_id` is `TEXT` and nullable, and live sessions already
hold NULL (all four of first-frame-fix's, plus two of librarian's; librarian's other two hold
`google:dustin@10ton.com`). So None is an already-shipped state, not a new one.

THE HARD REQUIREMENT: this function must never raise. An exception here breaks session creation
and therefore every CLI turn — which is precisely the outage this file caused.

WHY HERMES_HOME AND NOT HERMES_PROFILE (fix, 2026-10-21 23:5xZ): the first version of this helper
read ``os.environ["HERMES_PROFILE"]``, which the CLI never populates — ``main.py::
_apply_profile_override`` re-homes the process with ``os.environ["HERMES_HOME"] = <profile home>``
and nothing anywhere assigns HERMES_PROFILE. Measured on 14 live ``hermes -p <profile>``
processes: HERMES_PROFILE unset in every one. So every CLI launch, human or bot, returned None and
the attribution fix was a silent no-op. The profile name is derived from HERMES_HOME instead,
which is the same signal the CLI itself uses to pick the home.
"""
from __future__ import annotations

import json
import os
import re

# People profiles: a CLI launched under one of these names is *that person* typing.
# Bot profiles are intentionally absent — their session rows stay unattributed and are classified
# via messages.display_kind instead.
_HUMAN_PROFILES = frozenset({
    "austin", "dustin", "kayson", "mace", "shawn",
})

_PROFILES_RE = re.compile(r"/profiles/([^/]+)/?$")


def _dashboard_identity():
    """Best-effort read of a signed-in identity, shaped 'google:<email>'. Never raises."""
    candidates = (
        os.path.expanduser("~/.hermes/auth.json"),
        "/opt/data/auth.json",
        "/opt/data/state/dashboard-auth.json",
    )
    for path in candidates:
        try:
            if not os.path.exists(path):
                continue
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                continue
            for key in ("user_id", "email", "user"):
                val = data.get(key)
                if isinstance(val, str) and "@" in val:
                    return val if ":" in val else "google:" + val
        except Exception:
            continue
    return None


def _profile_name():
    """The profile this process is re-homed to. Never raises; returns '' when unknown.

    Order: explicit HERMES_PROFILE (set by hand or by a wrapper), then HERMES_HOME
    ('<root>/profiles/<name>' names a profile; the bare root is 'default'), then the sticky
    active_profile file the CLI itself writes on `hermes profile use`.
    """
    try:
        explicit = (os.environ.get("HERMES_PROFILE") or "").strip()
        if explicit:
            return explicit
    except Exception:
        pass
    try:
        home = (os.environ.get("HERMES_HOME") or "").strip()
        if home:
            m = _PROFILES_RE.search(home.rstrip("/"))
            if m:
                return m.group(1)
            # A home directly under the hermes root is the default profile.
            if os.path.basename(home.rstrip("/")) in ("data", ".hermes"):
                return "default"
    except Exception:
        pass
    try:
        for root in (os.environ.get("HERMES_ROOT", ""), "/opt/data", os.path.expanduser("~/.hermes")):
            if not root:
                continue
            active_path = os.path.join(root, "active_profile")
            if os.path.exists(active_path):
                with open(active_path, "r", encoding="utf-8") as fh:
                    val = fh.read().strip()
                if val:
                    return val
    except Exception:
        pass
    return ""


def current_cli_auth_user_id():
    """The current CLI user id, or None when the CLI carries no authenticated identity.

    Priority:
    1. A dashboard OAuth identity if auth.json holds one.
    2. A known-person profile, shaped ``cli:<profile>`` — the profile is read from HERMES_HOME,
       which the CLI sets when it re-homes the process for ``-p <profile>``.
    3. None for bots / unidentifiable launches.

    None is safe: ``sessions.user_id`` is `TEXT` and nullable and many live rows already hold NULL.
    """
    try:
        dash = _dashboard_identity()
        if dash:
            return dash
        profile = _profile_name()
        if profile in _HUMAN_PROFILES:
            return "cli:" + profile
        return None
    except Exception:
        return None


__all__ = ["current_cli_auth_user_id"]
