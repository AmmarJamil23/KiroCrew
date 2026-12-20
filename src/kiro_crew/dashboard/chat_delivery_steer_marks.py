"""Small readers of a slot's steer state, for ``chat_delivery.steer_into_running_turn``.

Each reads what the slot already records about a steer and changes nothing: which
turn a steer is aimed at, who a client is told wrote it, and the log line for a
steer that raced a stop. ``chat_delivery`` re-exports them, and its import path is
the one callers use.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION

#: The delivery module's logger: a stop race is part of that steer's story.
logger = logging.getLogger("kiro_crew.dashboard.chat_delivery")


def _log_stop_race(slot: Any, stop_gen: int, *, preserved: bool) -> None:
    """Record a steer that raced a stop, and which way it resolved."""
    logger.info(
        "steer for slot %s raced a stop (generation %d -> %d); message %s",
        slot.key,
        stop_gen,
        int(getattr(slot, "_stop_generation", 0) or 0),
        "preserved" if preserved else "discarded",
    )


def steer_origin_kwargs(slot: Any, message: str) -> dict[str, str]:
    """The keywords that tell a client's ``steer`` who wrote *message*.

    ``origin`` is automation while the slot holds *message* as an automation steer
    (a work-ledger wake, or a resource wake by the identity held for its requeue),
    so the agent is not told the user wrote it. A user's or a peer's steer passes
    nothing, so its call is the one every client always took.
    """
    held = getattr(slot, "_steer_attachment_meta", {}).get(message) or {}
    if message in getattr(slot, "_steer_automation", {}) or "resourceSubscription" in held:
        return {"origin": STEER_ORIGIN_AUTOMATION}
    return {}


def _steer_target(slot: Any) -> tuple[object, bool, int]:
    """The turn a steer is aimed at: its task, whether it has finished, and the stop count."""
    task = getattr(slot, "task", None)
    return (
        task,
        bool(task is not None and task.done()),
        int(getattr(slot, "_stop_generation", 0) or 0),
    )
