"""A follow-up folded in while a WhatsApp reply writes a table keeps the table whole.

WhatsApp shows a markdown pipe table as one labelled bullet per row
(``flatten_pipe_tables``), because raw pipes wrap into ragged text on a phone.
When the person sends a follow-up mid-turn, the dispatcher calls
``note_message_below`` and posts its receipt, and the renderer seals the text
before the fold at a clean cut, so the rest arrives in a new bubble below the
receipt. A cut inside a table would convert each half apart: the header (and the
rows so far) above the receipt and the remaining rows below it as raw
``| a | b |`` source with no column names. So the cut moves to the table's first
line and the whole table goes below the receipt.
"""

from __future__ import annotations

import pytest
from test_whatsapp_turn_renderer import make, settle

INTRO = "Here is what I found after reading the build log carefully.\n\n"
TABLE = "| test | result |\n|---|---|\n| alpha | passed |\n| beta | failed |\n| gamma | passed |\n"
FIRST_ROW = "| test | result |\n|---|---|\n| alpha | passed |\n"
OUTRO = "\nOnly beta needs a look: its fixture path changed."
REPLY = INTRO + TABLE + OUTRO
RECEIPT = "Got it, adding that to this reply."


async def _screen(fold_after: str, reply: str = REPLY) -> list[str]:
    """Stream *reply* in two frames, folding after *fold_after*; the chat, top to bottom."""
    r, transport, client = make()
    shown: dict[str, str] = {}
    order: list[str] = []
    send = transport.send_message

    async def _send(jid: str, content: str) -> str:
        message_id = await send(jid, content)
        shown[message_id] = content
        order.append(message_id)
        return message_id

    async def _edit(jid: str, message_id: str, text: str) -> bool:
        shown[message_id] = text
        return True

    transport.send_message = transport.send_rendered = _send  # type: ignore[method-assign]
    client.edit_text = _edit  # type: ignore[method-assign]
    await r.on_turn_start()
    assert reply.startswith(fold_after)
    for index, part in enumerate((fold_after, reply[len(fold_after) :])):
        r._last_edit_at = 0.0  # skip the 2.5 s throttle; the flush itself is awaited
        await r.on_text_chunk(part)
        await settle(r)
        if index == 0:
            assert order, "the first bubble opened before the follow-up"
            r.note_message_below()
            order.append("receipt")
            shown["receipt"] = RECEIPT
    await r.on_done()
    return [shown[message_id] for message_id in order]


def _raw_rows(screen: list[str]) -> list[str]:
    return [line for text in screen for line in text.split("\n") if line.lstrip().startswith("|")]


TABLE_ROWS = [row.split("|")[1].strip() for row in TABLE.splitlines()[2:]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fold_after",
    [
        pytest.param(INTRO + "| test | res", id="mid-header"),
        pytest.param(INTRO + "| test | result |", id="end-of-header"),
        pytest.param(INTRO + "| test | result |\n|---|---|\n", id="after-header"),
        pytest.param(INTRO + FIRST_ROW, id="after-a-row"),
        pytest.param(INTRO + FIRST_ROW + "| beta | fa", id="mid-row"),
    ],
)
async def test_a_fold_inside_a_table_keeps_the_table_whole_below(fold_after: str) -> None:
    screen = await _screen(fold_after)
    assert _raw_rows(screen) == [], screen
    receipt = screen.index(RECEIPT)
    below = "\n".join(screen[receipt + 1 :])
    for name in TABLE_ROWS:
        assert f"*test:* {name}" in below, screen
    assert "Only beta needs a look" in below, screen
    assert screen[0].startswith("Here is what I found") and "test:" not in screen[0], screen


@pytest.mark.asyncio
async def test_a_fold_after_the_table_ended_keeps_it_above() -> None:
    """Unchanged: the table finished before the fold, so it stays sealed above."""
    screen = await _screen(INTRO + TABLE + "\nOnly beta ")
    assert _raw_rows(screen) == [], screen
    receipt = screen.index(RECEIPT)
    above = "\n".join(screen[:receipt])
    for name in TABLE_ROWS:
        assert f"*test:* {name}" in above, screen
    assert "needs a look" in "\n".join(screen[receipt + 1 :]), screen


@pytest.mark.asyncio
async def test_a_fold_in_prose_before_a_table_is_unchanged() -> None:
    """Unchanged: a fold in the prose seals the prose; the table streams below."""
    lead = "The results of the last run, one row per test, are in this table:\n\n"
    reply = INTRO + lead + TABLE + OUTRO
    screen = await _screen(INTRO + "The results of the last run, one row ", reply=reply)
    receipt = screen.index(RECEIPT)
    assert screen[:receipt] == [INTRO + "The results of the last run, one row..."], screen
    assert _raw_rows(screen) == [], screen
    for name in TABLE_ROWS:
        assert f"*test:* {name}" in screen[receipt + 1], screen


@pytest.mark.asyncio
async def test_a_reply_ending_in_a_table_with_the_fold_at_its_end_sends_nothing_more() -> None:
    """Unchanged: a fold after the last row, with nothing after it, adds no message."""
    reply = INTRO + TABLE.rstrip("\n")
    screen = await _screen(reply, reply=reply)
    assert screen[-1] == RECEIPT, screen
    assert _raw_rows(screen) == [], screen


@pytest.mark.asyncio
async def test_a_table_that_opens_the_reply_still_puts_the_answer_below() -> None:
    """Unchanged: no text precedes the table, so the fold seals inside it as before."""
    reply = TABLE + OUTRO
    screen = await _screen(FIRST_ROW, reply=reply)
    receipt = screen.index(RECEIPT)
    assert receipt == 1, screen
    assert "Only beta needs a look" in screen[2], screen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("\n\n", id="blank-lines"),
        pytest.param("<thinking>I will tabulate.</thinking>\n\n", id="hidden-reasoning"),
    ],
)
async def test_a_table_after_text_that_shows_nothing_still_puts_the_answer_below(
    prefix: str,
) -> None:
    """Nothing shows before the table, so the fold seals inside it as before."""
    reply = prefix + TABLE + OUTRO
    screen = await _screen(prefix + FIRST_ROW, reply=reply)
    receipt = screen.index(RECEIPT)
    assert "Only beta needs a look" in "\n".join(screen[receipt + 1 :]), screen


@pytest.mark.asyncio
async def test_prose_that_opens_with_a_pipe_is_not_a_table() -> None:
    """Unchanged: with no separator row the line is prose, cut at the word."""
    reply = INTRO + "| This is ordinary prose that continues here.\nAfter."
    screen = await _screen(INTRO + "| This is ordinary prose that cont", reply=reply)
    receipt = screen.index(RECEIPT)
    assert screen[:receipt] == [INTRO + "| This is ordinary prose that..."], screen


@pytest.mark.asyncio
async def test_a_fold_in_a_table_longer_than_one_message_still_puts_the_answer_below() -> None:
    """Its header is in a message already sent, so the fold seals at the row as before."""
    rows = "".join(f"| case_number_{n:03} | passed in {n} ms |\n" for n in range(120))
    reply = INTRO + "| case | result |\n|---|---|\n" + rows + OUTRO
    fold_after = reply[: reply.index("| case_number_110 |") + len("| case_numb")]
    screen = await _screen(fold_after, reply=reply)
    receipt = screen.index(RECEIPT)
    assert receipt > 1, screen
    assert "Only beta needs a look" in "\n".join(screen[receipt + 1 :]), screen
