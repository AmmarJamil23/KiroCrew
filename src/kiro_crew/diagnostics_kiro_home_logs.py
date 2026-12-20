"""kiro-cli 3.x's per-process protocol logs, ``<kiro home>/logs/<stamp>-<pid>/``.

kiro-cli 3.x writes each process's logs to a folder of its own under the Kiro home
(``<stamp>-<pid>``; earlier 3.x builds name it ``<stamp>`` alone, and any name is
read), which none of the shared ``kiro-log`` folders ``diagnostics._kiro_log_dirs``
lists reaches, so a host can hold an empty ``kiro-log`` copy of ``mcp.log`` while the
populated one sits here. :func:`protocol_logs` adds these to
``diagnostics._kiro_cli_extra_logs``, the one source list behind both the
``kiro_cli_logs`` tool and the bundle, so every guard that list's readers apply
covers them unchanged. Only ``mcp.log`` is taken; nothing else a folder holds
(``kiro.log``, ``powers.log``) is ever returned. Every folder's log has the same name,
so :func:`folder_of` gives each one its folder's name to be labelled by. Its lines are
JSON events, and :func:`json_event_timestamp` reads the timestamp that makes one a log
record.

Each start of the engine deletes all but its newest few folders, so a runtime's own
folder is gone a few hours after the runtime exits. :func:`keep_exited` copies that
folder's ``mcp.log`` under the data home's ``logs/`` when the runtime's exit is seen,
and :func:`protocol_logs` reads those copies after the live folders.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
from collections.abc import Collection
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.config.paths import config_dir, kiro_home

logger = logging.getLogger(__name__)

#: How many per-process folders are read, newest first: the last few processes
#: are the ones a failure report is about, and the tool's response budget is
#: divided among its sources. The kept copies are counted apart from the live folders.
MAX_FOLDERS = 3

#: A kept copy is swept once its log is older than this, or once the newer copies
#: already hold :data:`KEEP_MAX_BYTES`; each copy holds at most the newest
#: :data:`KEEP_LOG_BYTES` of its log.
KEEP_SECS = 24 * 3600
KEEP_MAX_BYTES = 4 * 1024 * 1024
KEEP_LOG_BYTES = 1024 * 1024

#: FAT stores an mtime to 2 s and HFS+ to 1 s, so a log written just after the
#: spawn can read as written before it.
MTIME_SLACK_SECS = 2.0

#: Serializes :func:`keep_exited` across the exit workers of this process.
_KEEP_LOCK = threading.Lock()
#: How ``diagnostics._read_log_tail``'s truncation marker starts.
_TRUNCATED_PREFIX = b"...[truncated:"


def _root() -> Path:
    return kiro_home() / "logs"


def _kept_root() -> Path:
    return config_dir() / "logs" / "exited-runtimes"


def _newest(root: Path) -> list[tuple[float, str, Path]]:
    """Each folder of *root* holding a non-empty ``mcp.log``, newest log first.

    The root and each folder must pass ``diagnostics._usable_dir`` and each log
    ``diagnostics._usable_log``, so a linked (symlink or junction) root, folder or log
    is never followed.
    """
    # Imported here: diagnostics imports this module, and the guards stay one definition.
    from kiro_crew.diagnostics import _usable_dir, _usable_log

    try:
        # Inside the try: on Python 3.12 `is_dir()` raises for an unsearchable Kiro home.
        if not _usable_dir(root):
            return []
        children = list(root.iterdir())
    except OSError:
        return []
    found: list[tuple[float, str, Path]] = []
    for child in children:
        try:
            log = child / "mcp.log"
            if _usable_dir(child) and _usable_log(log) and log.stat().st_size > 0:
                found.append((log.stat().st_mtime, child.name, log))
        except OSError:
            continue
    found.sort(reverse=True)
    return found


def protocol_logs(*, every_kept: bool = False) -> list[Path]:
    """The non-empty ``mcp.log`` of the :data:`MAX_FOLDERS` newest folders, then the kept copies.

    A folder counts only when it holds one, and the newest is the one whose
    ``mcp.log`` was written last. A kept copy follows, newest first, unless its
    folder is one of those already listed or it is past :data:`KEEP_SECS` (the sweep
    runs only at a runtime exit); the :data:`MAX_FOLDERS` newest are taken, or all of
    them with *every_kept* (the bundle, which the size cap bounds).
    """
    live = _newest(_root())[:MAX_FOLDERS]
    listed = {name for _, name, _ in live}
    now = time.time()
    kept = [
        log
        for mtime, name, log in _newest(_kept_root())
        if name not in listed and now - mtime <= KEEP_SECS
    ]
    return [log for _, _, log in live] + (kept if every_kept else kept[:MAX_FOLDERS])


def keep_exited(pids: Collection[int], since: float) -> None:
    """Copy the ``mcp.log`` of each folder an exited runtime's processes wrote, then sweep.

    A folder is taken when its name ends in ``-<pid>`` for one of *pids*, the runtime's
    root and its recorded descendants (which of them writes the folder depends on the
    harness and the sandbox), and its log was written at or after *since*, the
    runtime's spawn, so a folder an older process with a reused number left is not.
    The copy keeps the folder's name, under the same link guards :func:`protocol_logs`
    reads through, and its age counts from now. Copies are dropped past
    :data:`KEEP_SECS`, then oldest first once the newer ones hold :data:`KEEP_MAX_BYTES`.
    Blocking file work: callers on the event loop use :func:`keep_exited_off_loop`.
    """
    # One exit at a time: a sweep ranks the copies once, so a copy another exit
    # refreshed after that ranking must not be the one it deletes.
    with _KEEP_LOCK:
        _keep_exited_locked(pids, since)


def _keep_exited_locked(pids: Collection[int], since: float) -> None:
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.diagnostics import _read_log_tail, _usable_dir

    kept_root = _kept_root()
    for mtime, name, log in _newest(_root()):
        owner = name.rpartition("-")[2]
        if mtime < since or not (owner.isascii() and owner.isdigit()) or int(owner) not in pids:
            continue
        dest = kept_root / name
        made = False
        try:
            text = _within_bytes(_read_log_tail(log, KEEP_LOG_BYTES), KEEP_LOG_BYTES)
            if text:
                # Checked before anything is made: a linked root is never followed or written into.
                if platform_compat.is_link_or_junction(kept_root):
                    continue
                kept_root.mkdir(parents=True, exist_ok=True)
                if not _usable_dir(kept_root):
                    continue
                with contextlib.suppress(FileExistsError):
                    dest.mkdir()
                    made = True
                if _usable_dir(dest):
                    atomic_write(dest / "mcp.log", text, newline="")
        except OSError:
            # Only the empty folder this attempt made goes: the sweep below never reaches one.
            if made:
                with contextlib.suppress(OSError):
                    dest.rmdir()
    total = 0
    now = time.time()
    for mtime, _, kept in _newest(kept_root):
        with contextlib.suppress(OSError):
            total += kept.stat().st_size
            if now - mtime > KEEP_SECS or total > KEEP_MAX_BYTES:
                kept.unlink()
                kept.parent.rmdir()


def _within_bytes(text: str | None, limit: int) -> str | None:
    """*text* cut to at most *limit* UTF-8 bytes on a line boundary, keeping its marker.

    The tail reader's truncation marker is added on top of the bytes it read, so the
    text it returns can be a few bytes over the cap it was given.
    """
    if text is None:
        return None
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    head, body = b"", data
    if data.startswith(_TRUNCATED_PREFIX):
        line, _, body = data.partition(b"\n")
        head = line + b"\n"
    room = limit - len(head)
    cut = body.find(b"\n", len(body) - room) if room > 0 else -1
    return (head + (body[cut + 1 :] if cut != -1 else b"")).decode("utf-8")


async def keep_exited_off_loop(pids: Collection[int], spawned_at: float | None) -> None:
    """:func:`keep_exited` on a worker thread; a failure is logged at debug, never raised.

    *spawned_at* is the runtime's spawn on the ``time.time()`` clock, or None when
    unknown, which bounds nothing. It is moved back :data:`MTIME_SLACK_SECS` for file
    systems that store a coarse mtime.
    """
    since = 0.0 if spawned_at is None else spawned_at - MTIME_SLACK_SECS
    try:
        await asyncio.to_thread(keep_exited, frozenset(pids), since)
    except Exception:
        logger.debug("keeping the mcp.log of exited runtime %s failed", sorted(pids), exc_info=True)


def json_event_timestamp(line: str) -> str | None:
    """The ``timestamp`` of a line that is one whole kiro-cli 3.x JSON event; else None.

    3.x's ``mcp.log`` writes one JSON object per line, ``{"timestamp": ...}`` first, so
    such a line starts a record exactly as a date-led text line does. It counts only
    when ``{`` is the line's first character (an indented object is nested in a
    frame) and the WHOLE line parses as an object whose ``timestamp`` is a string
    ``diagnostics._RECORD_START`` matches: a pretty-printed frame's ``{`` or
    ``"key": {`` line does not parse alone, and a JSON-RPC envelope has no such field.
    """
    from kiro_crew.diagnostics import _RECORD_START

    if not line.startswith("{"):
        return None
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        # RecursionError: a planted line of deep nesting must read as a continuation.
        return None
    stamp = event.get("timestamp") if isinstance(event, dict) else None
    return stamp if isinstance(stamp, str) and _RECORD_START.match(stamp) else None


def folder_of(log: Path) -> str | None:
    """The folder name of a log :func:`protocol_logs` returned; None for any other log."""
    return log.parent.name if log.parent.parent in (_root(), _kept_root()) else None
