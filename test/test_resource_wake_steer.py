"""Opt-in ``steer`` resource subscriptions.

A subscription made with ``steer=True`` steers its wake into the session's running
turn instead of queueing it behind that turn. An idle session starts a turn as
before, a turn that cannot take a steer gets the wake queued, and a subscription
without the flag is unchanged. A steered wake keeps the resource origin (its row,
a requeued entry's kind, the quiet sound), a steer the person discarded is not
queued again, and a resubscribe that omits the flag keeps the saved choice.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from steer_requeue_helpers import _running_slot

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.dashboard import chat_delivery
from kiro_crew.dashboard import resource_wakes as rw
from kiro_crew.dashboard import session_deliver
from kiro_crew.dashboard.chat_delivery import SOUND_AUTOMATION_META_KEY
from kiro_crew.dashboard.chat_runner import _requeue_unconsumed_steers
from kiro_crew.dashboard.chat_turn.steer_queue import (
    _actor_for_queue_items,
    _drop_stale_resource_wakes,
)
from kiro_crew.dashboard.chat_utils_injected_rows import RESOURCE_WAKE_KIND
from kiro_crew.dashboard.state import WEBHOOK_WAKE_PREFIX
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
    SubscriptionMeta,
)
from kiro_crew.mcp_gateway.resource_subscriptions import (
    EVENT_UPDATED,
    ResourceEvent,
    ResourceSubscriptionService,
)

SESSION = "dashboard:steer-tab"
SLOT = "steer-tab"
SERVER = "fake"
URI = "crux://reviews/CR-11"
SUB_ID = "rsub_00000000000000a1"
DAY = "2026-12-20"
WAKE_TEXT = f"{WEBHOOK_WAKE_PREFIX} resource {URI} changed"


@pytest.fixture(autouse=True)
def _no_active_service() -> Iterator[None]:
    rs._UNRETIRED.clear()
    yield
    rs.set_active_service(None)
    rs._UNRETIRED.clear()


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.notify = MagicMock()
    return st


@pytest.fixture
def turns() -> Iterator[list[str]]:
    texts: list[str] = []

    def _run_chat(_state: Any, _slot: Any, text: str, **_kw: Any) -> MagicMock:
        texts.append(text)
        return MagicMock(name="turn-coro")

    with (
        patch("kiro_crew.dashboard.chat_runner._run_chat", _run_chat),
        patch("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", return_value=MagicMock()),
    ):
        yield texts


async def _service(tmp_path: Path, *, steer: bool) -> ResourceSubscriptionService:
    store = ResourceSubscriptionStore(tmp_path / "subs.json")
    store.put(
        HolderRecord(
            session_key=SESSION,
            channel_id="",
            server=SERVER,
            register={"server_name": SERVER},
            initialize={},
            uris=[URI],
            subscriptions={
                URI: SubscriptionMeta(id=SUB_ID, instruction="Read it.", wake_day=DAY, steer=steer)
            },
        )
    )
    off = McpResourceSubscriptionsConfig(enabled=False)
    service = ResourceSubscriptionService(
        store=store, socket_path=lambda: None, sink=rs.RecordingSink(), settings=lambda: off
    )
    await service.start()
    rs.set_active_service(service)
    return service


async def _one_window(service: ResourceSubscriptionService, state: Any) -> None:
    async def _no_wait(_secs: float) -> None:
        return None

    dispatcher = rw.ResourceWakeDispatcher(
        service, lambda: state, today=lambda: DAY, sleep=_no_wait
    )
    dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
    tasks = dispatcher.window_tasks()
    assert tasks
    await asyncio.wait_for(asyncio.gather(*tasks), 30)
    await dispatcher.close()


def test_steer_round_trips_through_the_store_and_defaults_off() -> None:
    assert SubscriptionMeta.from_json(SubscriptionMeta(id=SUB_ID, steer=True).to_json()).steer
    assert SubscriptionMeta.from_json({"id": SUB_ID}).steer is False
    assert SubscriptionMeta.from_json({"id": SUB_ID, "steer": "yes"}) is None


@pytest.mark.asyncio
async def test_flag_off_a_busy_session_still_queues_the_wake(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=False)
    slot = _running_slot(state, SLOT)
    steer = MagicMock()
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state)
    steer.assert_not_called()
    (entry,) = slot._queue
    assert entry["kind"] == RESOURCE_WAKE_KIND


@pytest.mark.asyncio
async def test_steer_when_busy_steers_the_wake_into_the_running_turn(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=True)
    slot = _running_slot(state, SLOT)
    seen: list[str] = []

    async def _steer(_state: Any, _slot: Any, text: str, **kw: Any) -> str:
        assert kw["user_origin"] is False
        seen.append(text)
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        await _one_window(service, state)
    (text,) = seen
    assert text.startswith(WEBHOOK_WAKE_PREFIX)
    assert slot._queue == []
    assert turns == []
    meta = service.subscription(SESSION, SERVER, URI)
    assert meta is not None and meta.wakes == 1


@pytest.mark.asyncio
async def test_steer_when_idle_starts_a_turn_as_before(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=True)
    state.get_or_create_slot(SLOT)
    steer = MagicMock()
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state)
    steer.assert_not_called()
    assert [t for t in turns if t.startswith(WEBHOOK_WAKE_PREFIX)]


@pytest.mark.asyncio
async def test_a_steer_the_turn_cannot_take_is_queued_instead(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=True)
    slot = _running_slot(state, SLOT)

    async def _unavailable(*_a: Any, **_kw: Any) -> str:
        return chat_delivery.STEER_UNAVAILABLE

    with patch.object(chat_delivery, "steer_into_running_turn", _unavailable):
        await _one_window(service, state)
    (entry,) = slot._queue
    assert entry["kind"] == RESOURCE_WAKE_KIND


def _steer_client(on_steer: Any = None) -> MagicMock:
    client = MagicMock()
    client.supports_steer = True
    client.steer = on_steer or AsyncMock(return_value=True)
    return client


async def _deliver_steered(state: Any, slot: Any) -> str:
    return await session_deliver.deliver(
        state,
        slot,
        WAKE_TEXT,
        session_deliver.resource(SERVER, SUB_ID, steer=True),
        admission={},
    )


class TestSteeredWakeProvenance:
    """A steered wake keeps the resource origin its queued twin has."""

    @pytest.mark.asyncio
    async def test_the_steered_row_is_the_wakes_inject_row(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()

        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED

        (row,) = [m for m in slot.messages if m.get("content") == WAKE_TEXT]
        assert row["role"] == "inject"
        meta = row["meta"]
        assert meta["injectKind"] == "resource"
        assert meta["resourceServer"] == SERVER
        assert meta["resourceSubscription"] == SUB_ID
        assert meta["steer"] is True
        assert HUMAN_TURN_META_KEY not in meta
        events = [c.args[0] for c in state.broadcast_ws.call_args_list]
        assert "steer_push" not in events, "a steer_push is drawn as the person's bubble"
        assert slot._run_automation_started is True, "an unattended wake must not chime"
        assert slot._acp_client.steer.await_args.kwargs == {"origin": STEER_ORIGIN_AUTOMATION}

    @pytest.mark.asyncio
    async def test_a_requeued_steer_keeps_the_resource_wake_kind(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        slot.queue_append("my own words", directive_user_origin=True)
        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED

        _requeue_unconsumed_steers(state, slot)

        head = slot._queue[0]
        assert head["content"] == WAKE_TEXT
        assert head["kind"] == RESOURCE_WAKE_KIND
        assert head["meta"]["resourceServer"] == SERVER
        assert head["meta"]["resourceSubscription"] == SUB_ID
        assert SOUND_AUTOMATION_META_KEY not in head["meta"]
        assert head.get("_directive_user_origin") is not True
        assert rw.queued_wake(slot, SUB_ID)
        assert _actor_for_queue_items([head]) == "resource"
        # No active subscription: the stale-wake sweep drops it like a queued wake.
        _drop_stale_resource_wakes(state, slot)
        assert [q["content"] for q in slot._queue] == ["my own words"]


class TestDiscardedSteer:
    @pytest.mark.asyncio
    async def test_a_force_stop_discard_is_not_queued_again(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)

        def _hard_kill(*_a: Any, **_kw: Any) -> bool:
            slot._pending_steers.clear()
            slot._steer_delivery_ids.clear()
            slot._steer_attachment_meta.clear()
            slot._stop_generation = int(getattr(slot, "_stop_generation", 0) or 0) + 1
            return True

        slot._acp_client = _steer_client(AsyncMock(side_effect=_hard_kill))

        assert await _deliver_steered(state, slot) == session_deliver.DISCARDED
        assert slot._queue == []
        assert [m for m in slot.messages if m.get("content") == WAKE_TEXT] == []

    @pytest.mark.asyncio
    async def test_an_unavailable_steer_is_still_queued(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client(AsyncMock(return_value=False))

        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_QUEUED
        (entry,) = slot._queue
        assert entry["kind"] == RESOURCE_WAKE_KIND

    @pytest.mark.asyncio
    async def test_the_dispatcher_keeps_a_discarded_wake_charged_and_does_not_retry(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        service = await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)

        async def _discarded(*_a: Any, **_kw: Any) -> str:
            return chat_delivery.STEER_DISCARDED

        async def _no_wait(_secs: float) -> None:
            return None

        dispatcher = rw.ResourceWakeDispatcher(
            service, lambda: state, today=lambda: DAY, sleep=_no_wait
        )
        with patch.object(chat_delivery, "steer_into_running_turn", _discarded):
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            await asyncio.wait_for(asyncio.gather(*dispatcher.window_tasks()), 30)
        assert slot._queue == []
        assert turns == []
        assert dispatcher.window_tasks() == []
        assert (SESSION, SERVER, URI) in dispatcher._missed
        meta = service.subscription(SESSION, SERVER, URI)
        assert meta is not None and meta.wakes == 1
        await dispatcher.close()


class _Holder:
    def __init__(self) -> None:
        self._uris: list[str] = []
        self.paused_reason = ""
        self.paused_code = ""

    @property
    def uris(self) -> list[str]:
        return list(self._uris)

    async def subscribe(self, uri: str) -> dict:
        if uri not in self._uris:
            self._uris.append(uri)
        return {"jsonrpc": "2.0", "id": "x", "result": {}}

    async def unsubscribe(self, uri: str) -> None:
        self._uris.remove(uri)

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_a_resubscribe_that_omits_steer_keeps_the_saved_choice(tmp_path: Path) -> None:
    store = ResourceSubscriptionStore(tmp_path / "subs.json")
    record = HolderRecord(
        session_key=SESSION,
        channel_id="",
        server=SERVER,
        register={"server_name": SERVER},
        initialize={"method": "initialize", "params": {}},
        uris=[],
    )
    store.put(record)
    on = McpResourceSubscriptionsConfig(enabled=True)
    service = ResourceSubscriptionService(
        store=store, socket_path=lambda: None, sink=rs.RecordingSink(), settings=lambda: on
    )
    service._records[record.key] = record
    service._holders[record.key] = _Holder()  # type: ignore[assignment]

    def _steer() -> bool:
        meta = service.subscription(SESSION, SERVER, URI)
        assert meta is not None
        return meta.steer

    assert "result" in await service.subscribe(SESSION, SERVER, URI, instruction="a")
    assert _steer() is False, "a new subscription starts with steer off"
    assert "result" in await service.subscribe(SESSION, SERVER, URI, instruction="b", steer=True)
    assert _steer() is True
    assert "result" in await service.subscribe(SESSION, SERVER, URI, instruction="c")
    assert _steer() is True, "omitted keeps the saved opt-in"
    assert "result" in await service.subscribe(SESSION, SERVER, URI, instruction="d", steer=False)
    assert _steer() is False
    await service.close()


class TestRequeuedResourceSteerShowsOnce:
    """A requeued resource-wake steer's ``inject`` row is superseded by its drained twin."""

    @staticmethod
    def _rows(slot: Any) -> list[dict]:
        return [m for m in slot.messages if m.get("content") == WAKE_TEXT]

    @pytest.mark.asyncio
    async def test_the_drain_supersedes_the_requeued_inject_row(
        self, tmp_path: Path, state: Any
    ) -> None:
        from kiro_crew.dashboard import chat_runner

        await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED
        _requeue_unconsumed_steers(state, slot)
        slot.append("stop_event", "Stopped", "msg msg-stop", meta={"kind": "stop_event"})
        slot.task = None
        (old,) = self._rows(slot)
        old_mid = old["meta"]["mid"]
        assert old["meta"]["steerState"] == "requeued"

        with (
            patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
            patch.object(chat_runner, "_run_chat", MagicMock()),
        ):
            assert await chat_runner._start_next_queued_turn(state, slot) is True

        old_row, fresh = self._rows(slot)
        assert old_row is old
        assert fresh["role"] == "inject" and fresh["meta"]["injectKind"] == "resource"
        assert not fresh["meta"].get("steer")
        assert old_row["meta"]["steerState"] == "superseded"
        assert old_row["meta"]["supersededBy"] == fresh["meta"]["mid"] != old_mid
        visible = [r for r in self._rows(slot) if r["meta"].get("steerState") != "superseded"]
        assert visible == [fresh]

    @pytest.mark.asyncio
    async def test_the_requeue_card_carries_the_resource_wake_kind(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED
        state.broadcast_ws.reset_mock()

        _requeue_unconsumed_steers(state, slot)

        (push,) = [
            c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_push"
        ]
        assert push["queue_id"] == slot._queue[0]["id"]
        assert push["meta"]["kind"] == RESOURCE_WAKE_KIND


@pytest.mark.asyncio
async def test_a_resubscribe_during_a_steer_keeps_the_new_subscriptions_wake(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=True)
    _running_slot(state, SLOT)
    new_id = "rsub_00000000000000b2"
    steered: list[str] = []

    async def _no_wait(_secs: float) -> None:
        return None

    dispatcher = rw.ResourceWakeDispatcher(
        service, lambda: state, today=lambda: DAY, sleep=_no_wait
    )

    async def _steer(_state: Any, _slot: Any, text: str, **_kw: Any) -> str:
        steered.append(text)
        if len(steered) == 1:
            # The session resubscribes while the first steer is in flight, and the
            # new subscription's first update arrives before that steer returns.
            record = service._records[(SESSION, SERVER)]
            record.subscriptions[URI] = SubscriptionMeta(id=new_id, wake_day=DAY, steer=True)
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        for _ in range(5):
            tasks = dispatcher.window_tasks() + list(dispatcher._tasks)
            if not tasks:
                break
            await asyncio.wait_for(asyncio.gather(*tasks), 30)
    await dispatcher.close()
    assert len(steered) == 2, "the new subscription's first wake must still be delivered"
    assert SUB_ID in steered[0] and new_id in steered[1]
