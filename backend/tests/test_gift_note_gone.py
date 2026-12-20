"""The gift-idea note is no longer told (Julian, Dec 20 2026). A chat that was told it hears once
that it no longer applies; a chat never told it hears nothing. Calls the note builder directly."""

from agents.changing_facts import GIFT_NOTE_GONE, _note_for
from agents.models import SystemNote
from gateway.types import Said, StepFinished

OLD_NOTE = "Gift season: Christmas presents are being bought now, until December 24. ..."


def _told_the_gift_note() -> tuple[list[StepFinished], dict[str, SystemNote]]:
    note = SystemNote(text=OLD_NOTE, fact={"key": "gift_season", "told": OLD_NOTE})
    return [StepFinished(text=OLD_NOTE, source_id="note:1")], {"note:1": note}


def test_a_chat_told_the_gift_note_hears_once_that_it_no_longer_applies() -> None:
    shown, notes = _told_the_gift_note()

    assert _note_for(GIFT_NOTE_GONE, shown, notes) == (
        "The gift-idea note you were given earlier no longer applies.",
        {"key": "gift_season", "told": ""},
    )

    gone = SystemNote(text=GIFT_NOTE_GONE.gone, fact={"key": "gift_season", "told": ""})
    shown.append(StepFinished(text=GIFT_NOTE_GONE.gone, source_id="note:2"))
    notes["note:2"] = gone
    assert _note_for(GIFT_NOTE_GONE, shown, notes) is None


def test_a_chat_never_told_the_gift_note_hears_nothing_about_it() -> None:
    assert _note_for(GIFT_NOTE_GONE, [Said(by="user", text="https://shop.test/scarf")], {}) is None
