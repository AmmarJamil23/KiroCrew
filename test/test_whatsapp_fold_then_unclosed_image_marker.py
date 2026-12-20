"""After a fold, a WhatsApp reply keeps the words after an image opener that never closes.

While a reply streams, a frame hides an unclosed ``![`` (``Great news![1]``) and
everything after it; the finished reply shows that text again. Below a
fold the last segment is read apart from the text above it, and is read as the
frames read it unless the whole turn keeps the same words as the two parts. A
seam that only changes how a line LOOKS (a heading or bullet marker left above
the receipt, a link or a table cut in two) must pass that check: read as the
frames read it, every word after the opener would never be sent, though the turn
ended well.
"""

from __future__ import annotations

import pytest
from test_whatsapp_turn_renderer import make, settle

INTRO = "I checked the pipeline after your change and read the logs.\n\n"
TAIL = "\n\nGreat news![1] The migration finished and all 214 tests pass."
RECEIPT = "Got it, adding that to this reply."


async def _screen(before: str, after: str) -> list[str]:
    """Stream *before*, fold, stream *after*, end the turn; the chat, top to bottom."""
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
    r._last_edit_at = 0.0  # skip the 2.5 s throttle; the flush itself is awaited
    await r.on_text_chunk(before)
    await settle(r)
    assert order, "the first bubble opened before the follow-up"
    r.note_message_below()  # what _handle_busy does, then it posts the receipt
    order.append("receipt")
    shown["receipt"] = RECEIPT
    r._last_edit_at = 0.0
    await r.on_text_chunk(after)
    await settle(r)
    await r.on_done("end_turn")
    return [shown[message_id] for message_id in order]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "before,after",
    [
        pytest.param(INTRO + "## Res", "ults" + TAIL, id="heading-marker-at-the-seam"),
        pytest.param(INTRO + "- Upload fixed\n- Ex", "port fixed" + TAIL, id="bullet-at-the-seam"),
        pytest.param(
            INTRO + "See [the CI",
            " run](https://ci.example.com/4411) for details." + TAIL,
            id="link-cut-by-the-seam",
        ),
        pytest.param(
            INTRO + "| job | state |\n|---|---|\n| build | ok |\n",
            "| test | ok |" + TAIL,
            id="table-cut-by-the-seam",
        ),
    ],
)
async def test_words_after_an_unclosed_opener_below_a_fold_reach_the_chat(
    before: str, after: str
) -> None:
    screen = await _screen(before, after)
    text = "\n".join(screen)
    assert text.count("The migration finished and all 214 tests pass.") == 1, screen
    assert screen.index(RECEIPT) < len(screen) - 1, screen


@pytest.mark.asyncio
async def test_an_opener_that_starts_a_list_item_keeps_the_item_and_the_rest() -> None:
    """The fold lands after the opener, so the seal cuts before its word."""
    screen = await _screen(
        INTRO + "- Done![1] The migration fin",
        "ished and all 214 tests pass.\n- The flaky test is gone too.",
    )
    text = "\n".join(screen)
    assert text.count("The migration finished and all 214 tests pass.") == 1, screen
    assert text.count("The flaky test is gone too.") == 1, screen


@pytest.mark.asyncio
async def test_a_plain_seam_is_unchanged() -> None:
    """Unchanged: a seam inside a sentence already read the same apart."""
    screen = await _screen(INTRO + "The upload is fi", "xed now." + TAIL)
    assert (
        screen[-1] == "fixed now.\n\nGreat news![1] The migration finished and all 214 tests pass."
    )


@pytest.mark.asyncio
async def test_reasoning_whose_tag_a_colour_code_splits_stays_hidden_below_a_fold() -> None:
    """The check reads the text screened as the reply is, colour codes stripped first."""
    screen = await _screen(
        INTRO + "<think\x1b[0ming> plan ![x</thinking>",
        "](</data/p.png>) Answer text ![1] private reasoning here",
    )
    text = "\n".join(screen)
    assert "private reasoning" not in text, screen
    assert "Answer text" in text, screen
