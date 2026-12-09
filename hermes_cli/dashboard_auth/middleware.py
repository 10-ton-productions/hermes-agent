"""Auth-gate middleware for the dashboard.

Engaged when ``app.state.auth_required is True``; a no-op otherwise (loopback
mode is handled by the legacy ``_SESSION_TOKEN`` ``auth_middleware``). Allows
the auth-bootstrap routes and static assets through unauthenticated; for
everything else demands a bearer token or a valid session cookie and attaches
the verified :class:`Session` to ``request.state.session``. On the gateway's
Webapp a cookie session also needs its sign-in binding to the browser credential
(``hermes_cli.webapp_sign_in``), and its cookie writes, sign-out included, must come
from the Webapp's own origin; elsewhere a cookie write the browser marks as another page's
(``Sec-Fetch-Site``) is refused. HTML routes are
redirected to ``/login``; ``/api/*`` routes get a 401 JSON envelope.
"""
from __future__ import annotations

import logging
from typing import Awaitable, Callable, Optional
from urllib.parse import parse_qsl, quote, urlencode

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from hermes_cli import webapp_sign_in
from hermes_cli.dashboard_auth import list_interactive_providers, list_session_providers
from hermes_cli.dashboard_auth.audit import AuditEvent, audit_log
from hermes_cli.dashboard_auth.base import ProviderError
from hermes_cli.dashboard_auth.cookies import (
    clear_session_cookies, clear_sso_attempt_cookie, detect_https, read_session_cookies,
    read_session_provider, read_sso_attempt_cookie, set_session_cookies,
    set_session_provider_cookie, set_sso_attempt_cookie)
from hermes_cli.dashboard_auth.prefix import prefix_from_request
from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS
from hermes_cli.dashboard_auth.refresh_singleflight import refresh_session_coalesced
from hermes_cli.profile_acl import (
    identity_from as _acl_identity, profile_allowed as _acl_profile_allowed,
    requested_profile as _acl_requested_profile)

from hermes_cli.dashboard_auth.request_utils import (
    access_token_max_age as _expires_in_seconds, client_ip as _client_ip,
    cookie_origin_is_allowed, extract_bearer as _extract_bearer, is_safe_next_path,
    scan_session_providers, unreachable_response)

_log = logging.getLogger(__name__)

# Prefix-matched bypass list: auth bootstrap routes and static asset mounts. ``/assets/`` with
# the trailing slash matches ``/assets/foo.css`` but not ``/assetsleak``.
_GATE_PUBLIC_PREFIXES: tuple[str, ...] = (
    "/auth/login", "/auth/callback", "/auth/native/authorize", "/auth/native/token",
    "/auth/native/refresh", "/auth/password-login", "/auth/logout", "/login",
    "/api/auth/providers", "/api/mcp/oauth/callback/",
    # A saved gateway's sign-in redirect: its one-use state is the credential (gateway_connections_oauth).
    "/webapp/gateway-connections/oauth/callback",
    # forwardAuth target for the reverse proxy (/cards). Must be public HERE, or this gate 401s it
    # before the handler can run and no request is ever authorized. The handler performs the same
    # session verification itself (it calls gated_auth_middleware directly), so nothing is bypassed.
    "/api/auth/verify",
    "/assets/", "/dashboard-plugins/", "/favicon.ico", "/ds-assets/", "/fonts/", "/fonts-terminal/")

# Root files matched exactly. Browsers fetch the page icons without cookies (the Webapp's page icon and
# home-screen icon are ``/apple-touch-icon.png``), so behind the gate they hit the sign-in redirect
# and log an auto-SSO ``login_start`` with no sign-in behind it. The browser fetches the Webapp's
# notification worker again for each update check, which a notification click can start long after
# the sign-in expired; a redirect there fails the update and starts the same stray ``login_start``.
_GATE_PUBLIC_FILES: frozenset[str] = frozenset({"/apple-touch-icon.png", "/notification-worker.js"})


def _path_is_public(path: str) -> bool:
    """:data:`PUBLIC_API_PATHS` (shared with the legacy middleware) and :data:`_GATE_PUBLIC_FILES`
    matched exactly so ``/api/status`` never exposes ``/api/status/extension``;
    :data:`_GATE_PUBLIC_PREFIXES` prefix-matched."""
    return path in PUBLIC_API_PATHS or path in _GATE_PUBLIC_FILES or any(
        path == p or path.startswith(p) for p in _GATE_PUBLIC_PREFIXES)


def _safe_next_target(request: Request) -> str:
    """URL-encoded ``next`` value for the login redirect, or ``""``. Only same-origin paths outside
    the auth flow and ``/api`` are kept (query preserved); dropped deep links fall back to the
    SPA's ``sessionStorage["hermes.lastLocation"]``.

    Behind a reverse proxy at a sub-path (``X-Forwarded-Prefix``, e.g. ``/hermes``), the prefix
    is prepended AFTER validation so the post-login redirect lands within the mount
    (``/hermes/sessions`` rather than bare ``/sessions``)."""
    path = request.url.path
    if not path or not is_safe_next_path(path):
        return ""
    prefix = prefix_from_request(request)
    if prefix:
        path = prefix + path
    query = request.url.query
    return quote(f"{path}?{query}" if query else path, safe="")


#: The 403 detail for a cookie write from another origin; only the gateway's Webapp checks
#: (``SurfacePolicy.own_origin_cookie_writes``), so it names the public URL that listener reads.
_CROSS_ORIGIN_WRITE_DETAIL = ("Cookie-authenticated writes must come from the Webapp's own origin. "
                              "Behind a reverse proxy, set webapp.public_url to the URL the browser uses.")
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
#: The 403 detail for a cookie write the browser itself says another page made, on a surface
#: without the Webapp's own-origin check.
_OTHER_PAGE_WRITE_DETAIL = "Cookie-authenticated writes must come from this dashboard's own page."
#: ``Sec-Fetch-Site`` verdicts naming a request another page made. ``same-site`` is a sibling
#: (another port or subdomain) that ``SameSite=Lax`` still sends the session cookies from.
_OTHER_PAGE_FETCH_SITES = frozenset({"same-site", "cross-site"})


def _own_origin_writes(request: Request) -> bool:
    from hermes_cli.web_server_surface import policy
    return policy(request.app.state).own_origin_cookie_writes


def _browser_says_other_page(request: Request) -> bool:
    """The browser's own ``Sec-Fetch-Site`` verdict names another page. Pages cannot set the
    header and the browser computes it against the URL it addressed, so it holds behind any proxy;
    a request without Fetch Metadata (a plain-HTTP origin, a non-browser client) is not judged."""
    return any(value.strip().lower() in _OTHER_PAGE_FETCH_SITES
               for value in request.headers.getlist("sec-fetch-site"))


def _unauth_response(request: Request, *, reason: str) -> Response:
    """API routes -> 401 JSON with ``login_url``; HTML routes -> 302 -> /login. fetch() follows a
    302 opaquely into the cross-origin OAuth dance, so API routes never get redirects; the SPA's
    401 handler navigates to ``login_url`` on ``unauthenticated`` / ``session_expired``."""
    next_param = _safe_next_target(request)
    prefix = prefix_from_request(request)
    login_url = f"{prefix}/login?next={next_param}" if next_param else f"{prefix}/login"
    if request.url.path.startswith("/api/"):
        expired = reason == "invalid_or_expired_session"
        # Same reason the client already receives. Never include the bearer.
        audit_log(AuditEvent.SESSION_REJECTED, reason=reason, path=request.url.path,
                  ip=_client_ip(request))
        return JSONResponse(
            {"error": "session_expired" if expired else "unauthenticated", "detail": "Unauthorized",
             "reason": reason, "login_url": login_url}, status_code=401)
    return RedirectResponse(url=login_url, status_code=302)


def _auto_sso_response(request: Request) -> Response | None:
    """302 straight to ``/auth/login`` on an unauthenticated HTML load, or ``None``.

    Only for a document load (not ``/api/*``) when exactly one interactive OAuth-style provider is
    registered (a password provider must render the form) and the one-shot loop-guard cookie is
    absent — a present marker means the portal had no session last time: clear it and fall back
    to ``/login`` rather than ping-pong. Convenience, not a security check.
    """
    if request.url.path.startswith("/api/"):
        return None
    gateway = webapp_sign_in.cookie_gateway(request)
    if read_sso_attempt_cookie(request, gateway):
        resp = _unauth_response(request, reason="no_cookie")
        clear_sso_attempt_cookie(resp, prefix=prefix_from_request(request), gateway=gateway)
        return resp
    providers = list_interactive_providers()
    if len(providers) != 1 or getattr(providers[0], "supports_password", False):
        return None
    provider = providers[0]
    prefix = prefix_from_request(request)
    next_param = _safe_next_target(request)
    auth_login = f"{prefix}/auth/login?provider={quote(provider.name, safe='')}"
    if next_param:
        auth_login = f"{auth_login}&next={next_param}"
    resp = RedirectResponse(url=auth_login, status_code=302)
    set_sso_attempt_cookie(resp, use_https=detect_https(request), prefix=prefix, gateway=gateway)
    audit_log(AuditEvent.LOGIN_START, provider=provider.name, reason="auto_sso",
              ip=_client_ip(request))
    return resp


def _verify_access_token(
    request: Request, *, access_token: str, provider_hint: str | None = None, audit: bool = True):
    """Run ``verify_session`` across the provider stack; Session or ``None``. ``audit=False`` is
    the native-app bearer path (no cookie, no server-side refresh — the desktop rotates via
    ``/auth/native/refresh``); 503-on-outage semantics come from :func:`scan_session_providers`."""
    def _audit_unreachable(provider):
        if audit:
            audit_log(AuditEvent.SESSION_VERIFY_FAILURE, provider=provider.name,
                      reason="provider_unreachable", ip=_client_ip(request))

    return scan_session_providers(
        provider_hint, lambda p: p.verify_session(access_token=access_token),
        phase="verify" if audit else "bearer verify", log=_log, on_unreachable=_audit_unreachable)


def verify_bearer(request: Request, token: str):
    """The verified Session for access token *token* presented on its own (a bearer header, a
    socket's ``?token=``), or ``None``. A token that works alone on this listener
    (``webapp_sign_in.access_token_works_alone``) is verified across the provider stack; on the
    gateway's Webapp any other token works only as a pass its provider's IdP issued straight to a
    native app (``DashboardAuthProvider.issued_to_native_app``), verified by that same provider, so
    no provider vouches for a token another one accepts. One ``verify_session`` per provider tried;
    a ``ProviderError`` (``scan_session_providers``: raised only when no provider admits the token,
    naming the first unreachable one) means answer 503."""
    if webapp_sign_in.access_token_works_alone(request, token):
        return _verify_access_token(request, access_token=token, audit=False)

    def _native_app_session(provider):
        try:
            admitted = provider.issued_to_native_app(token=token)
        except Exception:  # health: allow BLE001 -- a broken hook answers no (a 401), not a 500 or 503
            _log.warning("dashboard auth provider %s failed its native-app check", provider.name, exc_info=True)
            return None
        return provider.verify_session(access_token=token) if admitted else None

    return scan_session_providers(None, _native_app_session, phase="native-app bearer verify", log=_log)


#: The header Hermes Desktop's "Session token" connection presents its token in, and the provider
#: that alone may verify it there: the deployment session token (``HERMES_DASHBOARD_SESSION_TOKEN``).
_SESSION_TOKEN_HEADER = "x-hermes-session-token"
_SESSION_TOKEN_PROVIDER = "session-token"


def _session_token_header_session(request: Request):
    """The Session for the deployment session token in ``X-Hermes-Session-Token``, or ``None``.

    The gate consults it only when no bearer was sent (a bearer wins). Only the registered
    session-token provider verifies the value (constant time), so no other provider's token opens
    anything through this header; on the gateway's Webapp it works only where that token would
    work alone as a bearer. ``None`` leaves the request to the cookie path exactly as before."""
    token = request.headers.get(_SESSION_TOKEN_HEADER, "")
    if not token:
        return None
    provider = next(
        (p for p in list_session_providers() if p.name == _SESSION_TOKEN_PROVIDER), None)
    # Main's rule, never the native-app leg: only this provider verifies the header, so no other
    # provider's token (nor its IdP's outage) reaches anything through it.
    if provider is None or not webapp_sign_in.access_token_works_alone(request, token):
        return None
    return provider.verify_session(access_token=token)


def peek_session(request: Request):
    """The verified Session a request to a PUBLIC path carries, or ``None``, with the gate's own
    checks (Webapp sign-in binding, bearers only a native app was given) and none of its side
    effects: no refresh, no cookie writes, no audit records, no 401. A public route uses it to
    decide how much to show; an expired or unverifiable session reads as signed out."""
    bearer = _extract_bearer(request)
    if bearer:
        try:
            return verify_bearer(request, bearer)
        except ProviderError:
            return None
    gateway = webapp_sign_in.cookie_gateway(request)
    access_token, _rt = read_session_cookies(request, gateway)
    if not access_token and not _rt:
        return _session_token_header_session(request)
    if not access_token or (webapp_sign_in.applies(request) and not webapp_sign_in.check(request)):
        return None
    provider_hint = read_session_provider(request, gateway)
    try:
        return _verify_access_token(
            request, access_token=access_token, provider_hint=provider_hint, audit=False)
    except ProviderError:
        return None


async def _serve_refreshed(request: Request, call_next, new_session, provider: str) -> Response:
    """Serve the request under a just-rotated session and write the rotated cookies back. Writing
    the ROTATED RT is mandatory: Portal runs reuse detection, so replaying the stale RT would
    revoke the session."""
    request.state.session = new_session
    response = await call_next(request)
    set_session_cookies(
        response, access_token=new_session.access_token, refresh_token=new_session.refresh_token,
        access_token_expires_in=_expires_in_seconds(new_session), use_https=detect_https(request),
        prefix=prefix_from_request(request), provider=provider,
        gateway=webapp_sign_in.cookie_gateway(request))
    webapp_sign_in.renew(response, request)
    audit_log(AuditEvent.REFRESH_SUCCESS, provider=provider, user_id=new_session.user_id,
              ip=_client_ip(request))
    return response


def _session_expired_response(request: Request) -> Response:
    """Refresh failed (or no RT): structured 401/redirect and clear the dead cookies under the
    active prefix so the deletion Path matches the set Path."""
    audit_log(AuditEvent.SESSION_VERIFY_FAILURE, reason="no_provider_recognises",
              ip=_client_ip(request))
    response = _unauth_response(request, reason="invalid_or_expired_session")
    clear_session_cookies(response, prefix=prefix_from_request(request),
                          gateway=webapp_sign_in.cookie_gateway(request))
    return response


def _cookie_write_refusal(
        request: Request, *, own_origin: bool, other_page: bool, has_cookies: bool) -> Response | None:
    """The 403 for a cookie write from the wrong page, or ``None``. Where writes must come from the
    listener's own origin, any other origin is refused. Elsewhere main's rule stands (a
    Host-rewriting plain-HTTP proxy's page sends no Fetch Metadata and still writes), but a write
    the browser itself says another page made is refused."""
    if not has_cookies or request.method in _SAFE_METHODS:
        return None
    if own_origin and not cookie_origin_is_allowed(request):
        return JSONResponse(status_code=403, content={"detail": _CROSS_ORIGIN_WRITE_DETAIL})
    if other_page:
        return JSONResponse(status_code=403, content={"detail": _OTHER_PAGE_WRITE_DETAIL})
    return None


async def _serve_bearer(request: Request, call_next: Callable[[Request], Awaitable[Response]],
                        bearer: str, cookie_logout: bool) -> Response:
    if cookie_logout:
        return await call_next(request)
    try:
        bearer_session = verify_bearer(request, bearer)
    except ProviderError as e:
        if _foreign_token(e, bearer):
            return _session_expired_response(request)
        return unreachable_response(str(e))
    if bearer_session is not None:
        request.state.session = bearer_session
        denied = _profile_acl_denied(request, bearer_session)
        if denied is not None:
            return denied
        return await call_next(request)
    return _unauth_response(request, reason="invalid_or_expired_session")


def _retarget_query_profile(request: Request, old: str, own: str) -> None:
    """Rewrite every ``?profile=<old>`` occurrence to ``own`` (and drop the cached parse).

    ``query_params`` is memoised on first access, and the deny check already forced that access,
    so the cache MUST be dropped or the route still sees the old value.
    """
    scope = request.scope
    qs = scope.get("query_string", b"")
    if isinstance(qs, bytes):
        qs = qs.decode("latin-1")
    pairs = parse_qsl(qs, keep_blank_values=True)
    if any(k == "profile" and v == old for k, v in pairs):
        scope["query_string"] = urlencode(
            [(k, own if (k == "profile" and v == old) else v) for k, v in pairs]).encode("latin-1")
        request.__dict__.pop("_query_params", None)


def _retarget_path_profile(request: Request, old: str, own: str) -> None:
    """Rewrite ``/api/profiles/<old>/...`` to ``/api/profiles/<own>/...``."""
    prefix = "/api/profiles/" + old
    p = request.scope.get("path", "")
    if p == prefix or p.startswith(prefix + "/"):
        request.scope["path"] = "/api/profiles/" + own + p[len(prefix):]


def _is_real_profile(name: str) -> bool:
    """True when ``name`` resolves to an on-disk profile directory.

    The path carrier also holds LITERAL sibling routes (``/api/profiles/import``), which are not
    profiles: rewriting one to a profile path would misroute the call, so those are denied, not
    retargeted.
    """
    try:
        import os
        from hermes_cli.profiles import get_profile_dir
        return os.path.isdir(str(get_profile_dir(str(name))))
    except Exception:
        return False


def _acl_deny(request: Request, identity: str) -> Response:
    _log.warning("profile_acl: denied %s -> %s", identity, request.url.path)
    audit_log(AuditEvent.SESSION_VERIFY_FAILURE, reason="profile_acl_denied",
              ip=_client_ip(request))
    return JSONResponse(
        {"error": "forbidden", "detail": "This profile is not available to your account."},
        status_code=403)


def _profile_acl_denied(request: Request, session) -> Optional[Response]:
    """Deny — or RETARGET — a request that reaches a profile its identity may not use.

    Enforced HERE, in the auth gate, rather than in a route: every request already passes
    through this middleware, so a route cannot bypass the check by resolving its own path, and
    it covers the WebSocket ticket path too. Returns a Response to short-circuit, else None.

    BOTH carriers are checked independently — the ``?profile=`` query param (which most routes
    read) and the ``/api/profiles/<name>/...`` path (which the path-param routes read). Checking
    only the winner left the other carrier free to name a foreign profile.

    A real profile the identity cannot reach is a stale or hardcoded client selection (the
    Desktop's first RPC burst hardcodes ``default``; a persisted bot selection survives a rail
    change), so it is rewritten to the caller's OWN profile and served. Serving the requested
    name unchanged would hand out another person's home; denying it locked a crew member out of
    their own agent. A path segment that is NOT a profile (a literal sibling route) is denied.
    An identity with no mapping is denied too (fail closed).
    """
    try:
        identity = _acl_identity(session)
        if not identity:
            return None
        candidates = []
        q_name = str(request.query_params.get("profile", "") or "").strip()
        if q_name:
            candidates.append(("query", q_name))
        p_name = _acl_requested_profile(request.url.path, "")
        if p_name and p_name != q_name:
            candidates.append(("path", p_name))
        retarget = []
        for where, name in candidates:
            if _acl_profile_allowed(identity, name):
                continue
            if where == "path" and not _is_real_profile(name):
                return _acl_deny(request, identity)  # a literal sibling route, not a profile
            retarget.append((where, name))
        if not retarget:
            return None
        from hermes_cli.profile_acl import profile_for
        own = profile_for(identity)
        if own:
            for where, name in retarget:
                if where == "query":
                    _retarget_query_profile(request, name, own)
                else:
                    _retarget_path_profile(request, name, own)
            _log.info("profile_acl: retargeted %s -> %s (requested %s)",
                      identity, own, ",".join(n for _, n in retarget))
            return None
        return _acl_deny(request, identity)
    except Exception as exc:  # never turn an ACL bug into a 500 for an allowed request
        _log.error("profile_acl: check failed (%s); allowing", exc)
    return None


async def gated_auth_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Engaged only when ``app.state.auth_required is True``."""
    if not getattr(request.app.state, "auth_required", False):
        return await call_next(request)
    from hermes_cli.dashboard_auth.plugin_activation import has_plugin_activation_token
    if has_plugin_activation_token(request):
        return await call_next(request)
    # Already authenticated by the token-auth seam (service caller on a registered token
    # route): not a cookie session, must not bounce to /login.
    if (getattr(request.state, "token_authenticated", False)
            or getattr(request.state, "native_http_principal", None)):
        return await call_next(request)
    # Login/callback routes have their own credentials/state checks. Logout is public so an
    # expired session can leave; where cookie writes must come from the listener's own origin, or
    # the browser says another page sent it, it still consumes cookies, so it goes through that
    # check.
    own_origin = _own_origin_writes(request)
    other_page = not own_origin and _browser_says_other_page(request)
    cookie_logout = (own_origin or other_page) and request.url.path == "/auth/logout"
    if _path_is_public(request.url.path) and not cookie_logout:
        return await call_next(request)
    # RFC 8252 native-app bearer path: the same provider-minted access token the cookie flow
    # stores, verified with the same provider stack, no cookie read or set. A presented-but-
    # invalid bearer gets the structured 401 so the desktop refreshes/re-logs instead of
    # following a cookie redirect. On the gateway's Webapp only tokens no browser login there can
    # hold work here (``verify_bearer``: ones it gave a native app's sign-in, the deployment session
    # token, a Portal machine pass): a browser login's tokens work only as its cookies, which
    # sign-out ends.
    bearer = _extract_bearer(request)
    if bearer:
        return await _serve_bearer(request, call_next, bearer, cookie_logout)

    gateway = webapp_sign_in.cookie_gateway(request)
    at, _rt = read_session_cookies(request, gateway)
    provider_hint = read_session_provider(request, gateway)
    refusal = _cookie_write_refusal(
        request, own_origin=own_origin, other_page=other_page, has_cookies=bool(at or _rt))
    if refusal is not None:
        return refusal
    if cookie_logout:
        return await call_next(request)
    if not at and not _rt:
        # Hermes Desktop's "Session token" connection sends the deployment session token in its
        # own header, not as a bearer. It is tried only with no session cookie at all, so a cookie
        # session is served exactly as before; anything else gets main's no-cookie handling.
        header_session = _session_token_header_session(request)
        if header_session is not None:
            request.state.session = header_session
            denied = _profile_acl_denied(request, header_session)
            if denied is not None:
                return denied
            return await call_next(request)
        # No session at all: try the silent portal bounce before /login.
        auto = _auto_sso_response(request)
        return auto if auto is not None else _unauth_response(request, reason="no_cookie")
    if webapp_sign_in.applies(request) and not webapp_sign_in.check(request):
        # A login on the gateway's Webapp holds only while the browser credential it was bound to is
        # in use; signing out replaced it. The cookies stay and open nothing until it signs in again.
        return _unauth_response(request, reason="signed_out")
    # An absent AT with a present RT is the COMMON expiry case (the AT cookie's Max-Age tracks
    # the token TTL, so the browser evicts it first) — skip straight to refresh.
    session = None
    if at:
        try:
            session = _verify_access_token(request, access_token=at, provider_hint=provider_hint)
        except ProviderError as e:
            if _foreign_token(e, at):
                session = None
            else:
                return unreachable_response(str(e))
    if session is None:
        # Rotate via the refresh token before forcing re-login; on success the request is
        # served transparently with the rotated cookies re-set.
        try:
            refreshed = await run_in_threadpool(
                _attempt_refresh, request, refresh_token=_rt, provider_hint=provider_hint)
        except ProviderError as e:
            if _foreign_token(e, at):
                return _session_expired_response(request)
            # Uncertain (provider unreachable), not rejected: keep the cookies.
            return unreachable_response(str(e))
        if refreshed is None:
            return _session_expired_response(request)
        denied = _profile_acl_denied(request, refreshed[0])
        if denied is not None:
            return denied
        return await _serve_refreshed(request, call_next, *refreshed)

    request.state.session = session
    denied = _profile_acl_denied(request, session)
    if denied is not None:
        return denied
    response = await call_next(request)
    if not provider_hint and session.provider:
        set_session_provider_cookie(
            response, provider=session.provider, use_https=detect_https(request),
            prefix=prefix_from_request(request), gateway=gateway)
    return response


def _attempt_refresh(request: Request, *, refresh_token, provider_hint: str | None = None):
    """Rotate an expired session via the refresh token; ``(Session, provider_name)`` or ``None``.
    Concurrent requests carrying the same stale RT are coalesced (``refresh_singleflight``): a
    burst of parallel fetches after AT expiry must not replay a rotated RT into the provider's
    reuse detection. ``RefreshExpiredError`` rejects that candidate only (Basic raises it for
    foreign opaque tokens too); if none succeeds and any raised ``ProviderError`` it is
    re-raised so the caller returns 503 without clearing cookies. Synchronous: the gate runs it
    in the threadpool so a slow IdP never blocks the event loop."""
    if not refresh_token:
        return None

    def _audit_failure(reason):
        return lambda provider: audit_log(
            AuditEvent.REFRESH_FAILURE, provider=provider.name, reason=reason,
            ip=_client_ip(request))

    return refresh_session_coalesced(
        refresh_token, provider_hint or "", phase="refresh", log=_log,
        on_rejected=_audit_failure("refresh_expired"),
        on_unreachable=_audit_failure("provider_unreachable"))


# ---- BEGIN PLUGIN-COMPAT (revert-scheduled; see COMPAT_MANIFEST.md) ----
# Names external plugins imported from this module before the Sep 2026 decomposition.
# Internal code MUST NOT use these (scripts/check_compat_pointers.py fails CI if it does).
# The whole block is removed by reverting the commit that added it.


_PLUGIN_COMPAT_LAZY = {
    'DashboardAuthProvider': ('hermes_cli.dashboard_auth.base', 'DashboardAuthProvider'),
}


def __getattr__(name):  # PEP 562 — lazy so no import cycles
    target = _PLUGIN_COMPAT_LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    from hermes_cli.plugin_compat import warn_once
    warn_once(__name__, name, *target)
    return getattr(importlib.import_module(target[0]), target[1])
# ---- END PLUGIN-COMPAT ----


def _foreign_token(err, token: str = "") -> bool:
    """True when a verify failure means "this credential is not ours".

    A failed verification is normally an outage (503), which must NOT force a re-login. But a
    credential issued by a provider we no longer serve is different: nobody can fix it by waiting,
    and a 503 leaves the client wedged because a 503 never redirects to /login.

    The provider chain re-raises ``ProviderError(provider_name)``, discarding the real reason, so
    the message is often just a provider name and cannot be matched on. Fall back to the credential
    itself: a JWT whose ``iss`` is not one of the issuers we serve is not ours.
    """
    msg = str(err).lower()
    if any(s in msg for s in ("unable to find a signing key that matches",
                              "verification failed", "missing 'sub'")):
        return True
    try:
        import base64 as _b64
        import json as _json
        part = (token or "").split(".")[1]
        part += "=" * (-len(part) % 4)
        iss = str(_json.loads(_b64.urlsafe_b64decode(part)).get("iss", "")).lower()
        return bool(iss) and not iss.endswith("accounts.google.com")
    except Exception:
        return False
