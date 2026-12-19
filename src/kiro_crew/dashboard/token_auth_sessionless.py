"""Internal-secret calls that name no session: from the host, an app backend, or the sandbox.

An ``X-Internal-Secret`` call that names no session is attributed to the person:
``token_auth_callers.derive_caller_app`` answers ``""`` and no per-session limit
applies. That is right for the callers that run on the host -- the gateway's own
calls, the CLI in the person's terminal, the desktop app -- and it is not the
attribution two other kinds of caller should get:

* an app backend this gateway spawned. It can read the secret, and it is the app's
  code, not the person: the call is attributed to that app (``request["app"]``) and
  held to the app's own scope, the one an app token gets, in every mode;
* any other process the kernel does not place on the host, such as one inside the
  agent sandbox. Most of Kiro Crew's own in-sandbox components name the session they
  act for; log mode exists to surface the ones that do not before the default moves
  to refusing.

Where the caller runs is read from the kernel, with the evidence the local
owner-token mint already uses (``member_memory_auth.local_owner_bootstrap_provenance``):
the peer pid of the connection, over the unix socket or loopback TCP, matched against
the app backends this gateway spawned, then on Linux its namespaces, on macOS its
sandbox state. Windows has no OS sandbox: there only the app-backend match is made.

``dashboard.sessionless_internal_calls`` decides what happens to a caller that is
neither on the host nor an app backend:

* ``"log"`` (the default) admits the call. A caller and path pair not placed on the
  host writes at most one security-log row every :data:`LOG_WINDOW_SECS`, so the rows
  show which callers would be refused;
* ``"enforce"`` refuses it with 403 ``session_required``.

Every session-less call is checked, in both modes: an unchecked admission would take
an app backend for the person. The lookup runs on :func:`internal_caller_executor`, so
a burst waits for a worker rather than blocking the event loop.

A host caller the kernel check cannot place is counted with the sandboxed ones: a
gateway whose service unit gives it a private mount namespace, a CLI that reaches a
containerized gateway through a mounted socket, a peer whose process table entry
cannot be read. The local owner-token mint has the same limit. That is what the log
mode is for.

Served through :mod:`kiro_crew.dashboard.token_auth`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections import Counter
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.origin import is_proxied_request
from kiro_crew.dashboard.token_auth_callers import KNOWN_INTERNAL_CALLERS, live_dashboard_mode
from kiro_crew.internal_caller_pool import internal_caller_executor
from kiro_crew.sel import sel as _sel_fn

logger = logging.getLogger("kiro_crew.dashboard.token_auth")

#: The values ``dashboard.sessionless_internal_calls`` takes, the default first.
SESSIONLESS_INTERNAL_CALL_MODES = ("log", "enforce")

#: Seconds one ``(caller, path)`` pair writes at most one log-mode row in.
LOG_WINDOW_SECS = 600.0
#: Pairs remembered for that window; the oldest is forgotten past this.
_MAX_TRACKED = 512

#: The surface key the dashboard's own UI sends; it names no session.
_NO_SESSION_KEYS = frozenset({"", "dashboard:ui"})

#: Log-mode counts and last emission times for tracked not-on-host caller/path pairs.
#: Host verdicts are never cached: a pid may be reused by a sandboxed process.
_SESSIONLESS_COUNTS: Counter[tuple[str, str]] = Counter()
_sessionless_log_last: dict[tuple[str, str], float] = {}


def sessionless_internal_call_mode() -> str:
    """The configured mode, from the live config; ``"log"`` when unset or unreadable."""
    return live_dashboard_mode("sessionless_internal_calls", SESSIONLESS_INTERNAL_CALL_MODES)


def _platform_has_sandbox() -> bool:
    """Whether this OS has an agent sandbox to tell apart from the host; Windows has none."""
    return sys.platform != "win32"


def _names_no_session(request: web.Request) -> bool:
    return request.headers.get("X-Session-Key", "").strip() in _NO_SESSION_KEYS


def _caller_on_host(request: web.Request) -> bool:
    """Whether the kernel places the calling process on the host, outside the sandbox."""
    from kiro_crew.member_memory_auth import local_owner_bootstrap_provenance

    return local_owner_bootstrap_provenance(request) is not None


def _caller_placement(request: web.Request) -> bool | str:
    """Where the session-less check places the calling process.

    The app's name for a backend child this gateway spawned, including one still
    starting or being stopped; ``True`` for any other host process; ``False`` for a
    process it does not place on the host. The name is for attribution only: the
    host check other callers make is :func:`_caller_on_host`, which it does not widen.
    """
    from kiro_crew.member_memory_auth import _request_peer_pid, local_owner_bootstrap_provenance

    pid = _request_peer_pid(request)
    if isinstance(pid, int):
        from kiro_crew.apps.backend import spawned_child_app

        app = spawned_child_app(pid)
        if app:
            return app
    provenance = local_owner_bootstrap_provenance(request)
    if provenance is None:
        return False
    return provenance.app or True


async def sessionless_internal_call_verdict(
    request: web.Request, path: str, *, capability_granted: bool, clock: Any = time.monotonic
) -> tuple[bool, str]:
    """``(refuse, app)`` for this internal-secret call; logs it in ``"log"`` mode.

    Only a call that names no session is checked, and not one the agent socket
    admitted on a capability (that binds a session of its own). *app* names the app
    whose spawned backend made the call, so the caller holds the call to that app's
    scope; it is ``""`` for every other caller. *refuse* is ``True`` only in
    ``"enforce"`` mode, for a caller that is neither on the host nor an app backend.
    """
    if capability_granted or not _names_no_session(request):
        return False, ""
    caller = request.headers.get("X-Internal-Caller", "")
    caller = caller if caller in KNOWN_INTERNAL_CALLERS else "other"
    loop = asyncio.get_running_loop()
    placement = await loop.run_in_executor(internal_caller_executor(), _caller_placement, request)
    if isinstance(placement, str) and placement:
        _audit(request, caller, path, "attributed_to_app", f"names no session; app={placement}")
        return False, placement
    if placement or not _platform_has_sandbox():
        return False, ""
    enforce = sessionless_internal_call_mode() == "enforce"
    if not enforce and not _row_due(
        _SESSIONLESS_COUNTS, _sessionless_log_last, (caller, path), clock
    ):
        return False, ""
    _audit(
        request,
        caller,
        path,
        "denied" if enforce else "would_deny",
        "names no session; caller not verified as a host process",
    )
    return enforce, ""


async def sessionless_internal_call_refused(
    request: web.Request, path: str, *, capability_granted: bool, clock: Any = time.monotonic
) -> bool:
    """The *refuse* half of :func:`sessionless_internal_call_verdict`."""
    refuse, _app = await sessionless_internal_call_verdict(
        request, path, capability_granted=capability_granted, clock=clock
    )
    return refuse


def _row_due(
    counts: Counter[tuple[str, str]],
    last_row: dict[tuple[str, str], float],
    bucket: tuple[str, str],
    clock: Any,
) -> bool:
    """Count *bucket*; ``True`` when its last row is older than :data:`LOG_WINDOW_SECS`.

    No await here: requests on the event loop cannot interleave this update.
    """
    if bucket not in counts and len(counts) >= _MAX_TRACKED:
        oldest = next(iter(counts))
        counts.pop(oldest)
        last_row.pop(oldest, None)
    counts[bucket] += 1
    now = clock()
    last = last_row.get(bucket)
    if last is not None and now - last < LOG_WINDOW_SECS:
        return False
    last_row[bucket] = now
    return True


def _audit(request: web.Request, caller: str, path: str, outcome: str, error: str) -> None:
    try:
        _sel_fn().log_api_access(
            caller=caller,
            forwarded=is_proxied_request(request),
            operation="internal_auth.sessionless_caller",
            outcome=outcome,
            source="token_auth",
            resources=path,
            error=error,
        )
    except Exception:  # noqa: BLE001 - auditing never decides the request
        logger.debug("sessionless internal call audit failed", exc_info=True)
