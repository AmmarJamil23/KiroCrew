"""A dashboard chat's own save rotates an oversized transcript, keeping its window's rows.

A chat written only by its slot saves (a Bot) never meets ``ConversationLog.append``'s
rotation, so the save rotates it, and only rows older than the open window may leave
the file. The segment it cuts outlives archive retention, as live rows do.
"""

from __future__ import annotations

import asyncio
import os
from collections import Counter

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state


@pytest.mark.asyncio
async def test_save_rotates_only_the_frozen_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    turns = 400
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(turns):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    key = _history_key_for("s1")
    log = state.conversation_log
    path = log._path(key)
    assert slot._disk_older_count == 2 * turns - 500

    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)

    live = [m.get("content") for m in log.read_messages(key)]
    # The window (500 rows, more than _SESSION_KEEP_LINES) stays whole; the prefix left.
    assert len(live) == 501
    assert live[0] == f"question {turns - 250}" and live[-1] == "question new"
    assert log.rotation_generation(key) == 1
    # The slot's count already describes the rotated file: the live rows are its window.
    # The durable count is the absolute position base (session-control cursors, turn
    # ordinals), so it stays; the gap says how many of its rows left the file.
    assert slot._disk_older_count == 0
    assert slot._disk_older_durable_count == 2 * turns - 500
    assert slot._disk_older_rotated_gap == (1, 2 * turns - 500)
    assert slot._disk_older_generation == 1

    # A second save writes nothing twice.
    slot.append("assistant", "answer new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    assert slot._disk_older_count == 0
    full = [m.get("content") for m in log.read_messages_chained_full(key)]
    assert [n for n in Counter(full).values() if n > 1] == []
    want = [t for i in range(turns) for t in (f"question {i}", f"answer {i}")]
    assert full == want + ["question new", "answer new"]


@pytest.mark.asyncio
async def test_save_never_drops_window_rows_over_the_byte_budget(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(50):
        slot.append("user", f"question {i} " + "x" * 2000)
    slot.drain()
    key = _history_key_for("s1")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 10_000)
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    # Every row is in the window, so nothing may leave even though the file is over budget.
    assert len(state.conversation_log.read_messages(key)) == 50
    assert state.conversation_log.rotation_generation(key) == 0


@pytest.mark.asyncio
async def test_pages_after_the_rotating_save_keep_the_bounded_reader(tmp_path, monkeypatch):
    """Before the next save, a page read is checked against the rotated file and passes."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(400):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    key = _history_key_for("s1")
    log = state.conversation_log
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    assert log.rotation_generation(key) == 1

    full_reads: list[str] = []
    real = log.read_messages_chained_full

    def recording(k: str) -> list[dict]:
        full_reads.append(k)
        return real(k)

    monkeypatch.setattr(log, "read_messages_chained_full", recording)
    want = [m.get("content") for m in real(key)]
    async with TestClient(TestServer(_make_app(state))) as client:
        for query, rows in (("?limit=100", want[-100:]), ("?limit=100&before=200", want[100:200])):
            resp = await client.get(f"/api/chat/slots/s1{query}")
            data = await resp.json()
            assert [m["content"] for m in data["messages"]] == rows, query
            assert data["total"] == len(want)
    assert full_reads == []


@pytest.mark.asyncio
async def test_a_saved_segment_outlives_retention(tmp_path, monkeypatch):
    """Retention expires an append's segment; a save's segment waits for the chat's delete."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    import kiro_crew.history_files as history_files
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(400):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    log = state.conversation_log
    key = _history_key_for("s1")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    archive = log._dir / "archive"
    (saved,) = archive.glob("*.jsonl")
    appended = history_files._archive_lines(
        "other_chat", ['{"role": "user", "content": "x"}\n'], "rotate", base=log._dir
    )
    assert appended is not None
    old = 1_000_000.0
    for p in (saved, appended):
        os.utime(p, (old, old))
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    history_files._cleanup_old_archives(retention_days=1, base=log._dir)
    assert saved.exists() and not appended.exists()
    rows = [m.get("content") for m in log.read_messages_chained_full(key)]
    assert rows[0] == "question 0" and len(rows) == 801


@pytest.mark.asyncio
async def test_a_snapshot_save_leaves_rotation_to_the_next_save(tmp_path, monkeypatch):
    """A rewind's save puts its own count back afterwards, so it must not rotate."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(400):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    log = state.conversation_log
    key = _history_key_for("s1")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)
    before = slot._disk_older_count
    await asyncio.to_thread(
        _save_slot_to_history,
        state,
        slot,
        list(slot.messages),
        expected_disk_older_count=slot._disk_older_count,
    )
    # The snapshot save does not cut the frozen prefix itself: the count stays
    # the caller's to put back, and the next ordinary save re-bases it.
    assert slot._disk_older_count == before
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    full = [m.get("content") for m in log.read_messages_chained_full(key)]
    assert [n for n in Counter(full).values() if n > 1] == []
    assert len(full) == 801


@pytest.mark.asyncio
async def test_a_prefix_shorter_than_the_kept_rows_waits(tmp_path, monkeypatch):
    """A save does not cut a segment of a few rows, nor read the file to decide that."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(300):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    key = _history_key_for("s1")
    log = state.conversation_log
    assert slot._disk_older_count == 100 < history._SESSION_KEEP_LINES
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    assert log.rotation_generation(key) == 0
    assert len(log.read_messages(key)) == 601
