"""profile_acl — per-user profile isolation for the ff-hermes dashboard.

WHY THIS EXISTS
    Hermes profiles isolate STATE (config, .env, sessions, memory) but the dashboard is a
    MACHINE-LEVEL surface: `GET /api/profiles` lists every profile to every signed-in user, and
    every route/RPC that takes a `profile` parameter happily serves any of them. So a signed-in
    artist could select another artist's profile and read their sessions. Hermes ships no per-user
    profile ACL (`gateway.multiplex_profile_allowlist` was removed in a config migration).

TWO SURFACES, ONE MAP
    The dashboard reaches a profile through two different seams, and they carry DIFFERENT identity
    fields:

      * HTTP  - the verified Session, whose ``email`` is the natural key. Enforced in the auth
                middleware (``dashboard_auth/middleware.py``).
      * WS/RPC - the connection's ``auth_identity``, which carries ONLY ``user_id`` (the OIDC
                ``sub``) and ``provider`` - the email is deliberately not propagated to the ticket.
                Enforced in ``tui_gateway/server.py::_profile_scoped``.

    So the map holds BOTH keys for each person (email and OIDC user id) and the lookup is a plain
    dict hit on whichever the caller has. Emails contain ``@`` and user ids are digits, so the two
    never collide.

    The map lives OUTSIDE the container at /opt/data/crew-profile-map.json (host:
    /docker/ff-hermes/data/crew-profile-map.json) so it can be edited without a rebuild.

HOME vs GRANTED (added 2026-10-20)
    ``map[identity]`` is the person's HOME profile - the one their sessions run as when the client
    names none. It stays a SINGLE name: the middleware retargets a stale/unknown selection to it
    and the identity-routing wrapper injects it, and both need one unambiguous answer.

    Reaching a profile you do not own is a SEPARATE axis:

      * ``shared_profiles`` - one list every mapped (non-admin) identity may reach. This is how
        the crew gets the production bots.
      * ``grants`` - ``{identity: [profile, ...]}``, per-person extras on top of the shared list.

    ``allowed_profiles`` returns the union (home + shared + that person's grants); it is what
    filters the profile rail, the Bots roster and the aggregated session listings.
    ``profile_allowed`` is the open-a-profile check. ``profile_for`` still returns the HOME only,
    so routing never becomes ambiguous.

    ``shared_profiles`` is applied ONLY to an identity that already has a home mapping, so an
    identity the map does not know is still denied everything (fail closed) rather than inheriting
    the crew's shared bots.

FAIL-CLOSED
    A missing, unreadable or malformed map denies every non-admin named-profile request. Fail-open
    would silently restore the leak this module exists to close.

DISABLE
    Set "enabled": false in the map file to turn enforcement off without unmounting anything.
    Admins always retain full access, so an operator can never lock themselves out.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional

_log = logging.getLogger("hermes_cli.profile_acl")

MAP_PATH = os.environ.get("HERMES_PROFILE_ACL_MAP", "/opt/data/crew-profile-map.json")

# Cache keyed on (mtime, size) so editing the file takes effect without a restart.
_cache: dict = {"key": None, "data": None}


def _load() -> dict:
    """Read the map. Never raises: an unreadable map returns a deny-all config."""
    try:
        st = os.stat(MAP_PATH)
        key = (st.st_mtime_ns, st.st_size)
        if _cache["key"] == key and _cache["data"] is not None:
            return _cache["data"]
        with open(MAP_PATH, encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raise ValueError("map is not an object")

        def _keys(name: str) -> set:
            return {str(v).strip().lower() for v in (raw.get(name) or []) if str(v).strip()}

        def _names(name: str) -> set:
            """A list of profile NAMES -> lowercased set; a bare string counts as one name."""
            value = raw.get(name) or []
            if isinstance(value, str):
                value = [value]
            if not isinstance(value, (list, tuple, set)):
                return set()
            return {str(v).strip().lower() for v in value if str(v).strip()}

        grants: dict = {}
        raw_grants = raw.get("grants") or {}
        if isinstance(raw_grants, dict):
            for ident, profs in raw_grants.items():
                ident_key = str(ident).strip().lower()
                if not ident_key:
                    continue
                if isinstance(profs, str):
                    profs = [profs]
                if not isinstance(profs, (list, tuple, set)):
                    continue
                names = {str(p).strip().lower() for p in profs if str(p).strip()}
                if names:
                    grants.setdefault(ident_key, set()).update(names)

        data = {
            "enabled": bool(raw.get("enabled", True)),
            "admins": _keys("admin_emails") | _keys("admin_user_ids"),
            "map": {str(k).strip().lower(): str(v).strip()
                    for k, v in (raw.get("map") or {}).items() if str(k).strip() and str(v).strip()},
            "shared": _names("shared_profiles"),
            "grants": grants,
        }
        _cache["key"], _cache["data"] = key, data
        return data
    except FileNotFoundError:
        _log.error("profile_acl: map missing at %s - denying all non-admin access", MAP_PATH)
    except Exception as exc:  # malformed JSON, permissions, ...
        _log.error("profile_acl: map unreadable (%s) - denying all non-admin access", exc)
    return {"enabled": True, "admins": set(), "map": {}, "shared": set(), "grants": {}}


# ---- identity extraction -----------------------------------------------------

def identity_from(session) -> str:
    """Lowercased email for a verified Session, else ''."""
    if session is None:
        return ""
    return str(getattr(session, "email", "") or "").strip().lower()


def identity_from_user_id(raw: str) -> str:
    """OIDC user id (``sub``) for a WS transport identity.

    Accepts either the bare id or the ``<provider>:<user id>`` form
    ``_transport_auth_user_id`` returns. Empty string means 'no interactive login'
    (stdio, internal credential, legacy token) - callers must skip, not deny.
    """
    value = str(raw or "").strip()
    if not value:
        return ""
    return value.split(":", 1)[-1].strip().lower()


# ---- decisions ---------------------------------------------------------------

def is_admin(identity: str) -> bool:
    return bool(identity) and identity in _load()["admins"]


def profile_for(identity: str) -> Optional[str]:
    """The single HOME profile this identity's sessions run as, or None.

    Deliberately still ONE name: the middleware retargets an unreachable selection to it and the
    identity-routing wrapper injects it when the client named none. A set here would make both
    ambiguous. Reachability of OTHER profiles is ``allowed_profiles`` / ``profile_allowed``.
    """
    return _load()["map"].get(str(identity or "").strip().lower())


def allowed_profiles(identity: str) -> Optional[set]:
    """Set of profile names this identity may reach: home + shared + its own grants.

    None means 'no restriction' (enforcement disabled, or an admin). Callers MUST treat None as
    'do not filter'.

    ``shared_profiles`` applies ONLY when the identity has a home mapping - an identity the map
    does not know is still denied everything (fail closed), rather than inheriting the crew's
    shared bots.
    """
    cfg = _load()
    ident = str(identity or "").strip().lower()
    if not cfg["enabled"] or is_admin(ident):
        return None
    home = cfg["map"].get(ident)
    if not home:
        return set()
    return {home} | cfg["shared"] | cfg["grants"].get(ident, set())


def profile_allowed(identity: str, profile: str) -> bool:
    """May `identity` act on `profile`? An empty profile means 'the caller's own default'."""
    cfg = _load()
    ident = str(identity or "").strip().lower()
    if not cfg["enabled"] or is_admin(ident):
        return True
    name = str(profile or "").strip()
    if not name:
        return True  # unscoped = the process default; the caller's own home
    home = cfg["map"].get(ident)
    if not home:
        return False  # unmapped identity: fail closed
    allowed = {home} | cfg["shared"] | cfg["grants"].get(ident, set())
    return name.lower() in allowed


def requested_profile(path: str, query_profile: str) -> str:
    """The profile an HTTP request is trying to reach.

    Two shapes carry it: a `profile` query parameter (most routers), and the path
    `/api/profiles/<name>/...` (the profiles router). Anything else is unscoped.

    The aggregated-listing routes serve many profiles at once and filter rows
    themselves (`sessions`, `sessions/sidebar`, `sessions/pull-requests`,
    `projects/tree`), so their path segments are route names, not profile grabs
    - treating them as profiles 403s every sidebar refresh for every non-admin.
    Every other non-profile segment still resolves to its name and is denied
    downstream (fail closed); genuinely foreign profiles are unaffected.
    """
    if query_profile:
        return str(query_profile).strip()
    prefix = "/api/profiles/"
    if not path.startswith(prefix):
        return ""
    rest = path[len(prefix):]
    if not rest:
        return ""
    if rest == "sessions" or rest.startswith("sessions/") or rest == "projects/tree":
        return ""
    name = rest.split("/", 1)[0]
    if name and name != "active":
        return name
    return ""
