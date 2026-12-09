"""The Producer is no longer given a status note last on every turn (ticket #1426). A chat
begun while it was, whose conversation alone does not say a fact the note was its only source
for, is told that fact once on its first turn without the note: the numbers of chat pictures
that arrived before pictures said them (#1424; any chat gets those), and each ad's scene
state (#1422). Driven
through the chat with every model faked at the gateway."""

from collections.abc import Callable

import pytest

from agents.changing_facts import CHAT_PICTURES, STATUS_NOTE_GONE, chat_pictures_said
from agents.models import SystemNote
from agents.snapshot import ADS_ONCE
from chat.models import Message
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import Happened, Said, Shown, StepFinished, TurnHandoff

from .conftest import photo
from .test_one_agent_scene_pictures import saved_plan  # noqa: F401 (a fixture)

pytestmark = pytest.mark.django_db(transaction=True)

Say = Callable[..., None]


def given_before_1426() -> None:
    """Make every Producer turn taken so far one that was given the status note, as a turn
    taken before #1426 was recorded."""
    for call in ModelCall.objects.filter(purpose="produce"):
        call.handoff = {**call.handoff, "snapshot": "From the app, not the shop owner: ..."}
        call.save(update_fields=["handoff"])


def notes_told(fake_model: FakeModel, key: str) -> list[StepFinished]:
    """The once-told notes of `key` in the conversation of the latest Producer turn."""
    ids = {
        f"note:{pk}" for pk in SystemNote.objects.filter(fact__key=key).values_list("pk", flat=True)
    }
    return [
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, StepFinished) and each.source_id in ids
    ]


def test_an_unnumbered_chat_picture_is_told_once_with_its_number(
    fake_model: FakeModel, say: Say
) -> None:
    fake_model.respond("produce", turn(says="Nice photo."))
    say("Here is the bottle.", ("bottle.png", photo(81)))
    # Sent before #1424: the owner's message says no chat picture number.
    Message.objects.filter(role=Message.Role.USER).update(says_chat_pictures=False)
    given_before_1426()
    photo_message = Message.objects.get(role=Message.Role.USER).seq

    fake_model.respond("produce", turn(says="Still here."))
    say("Anything else?")

    [note] = notes_told(fake_model, CHAT_PICTURES)
    assert note.passive
    assert f"Chat picture 1: owner photo 1, message {photo_message}." in note.text
    assert not fake_model.turns_taken[-1].handoff.snapshot

    fake_model.respond("produce", turn(says="Yes."))
    say("And now?")

    assert len(notes_told(fake_model, CHAT_PICTURES)) == 1
    assert SystemNote.objects.filter(fact__key=CHAT_PICTURES).count() == 1


def test_a_chat_whose_pictures_say_their_numbers_gets_no_picture_note(
    fake_model: FakeModel, say: Say
) -> None:
    fake_model.respond("produce", turn(says="Nice photo."))
    say("Here is the bottle.", ("bottle.png", photo(81)))
    given_before_1426()

    fake_model.respond("produce", turn(says="Still here."))
    say("Anything else?")

    assert notes_told(fake_model, CHAT_PICTURES) == []
    # No ad has scenes, so there is no ads' state to tell either.
    assert notes_told(fake_model, STATUS_NOTE_GONE) == []


@pytest.mark.usefixtures("saved_plan")
def test_a_planned_ad_of_a_chat_begun_with_the_note_is_told_its_scene_state_once(
    fake_model: FakeModel, say: Say
) -> None:
    fake_model.respond("produce", turn(says="The plan is saved."))
    say("Where are we?")
    given_before_1426()

    fake_model.respond("produce", turn(says="Scene 1 is next."))
    say("And now?")

    [note] = notes_told(fake_model, STATUS_NOTE_GONE)
    assert ADS_ONCE in note.text
    assert "Tries: 0/4. Next: the scene as written, try 1 of 2." in note.text

    fake_model.respond("produce", turn(says="Still scene 1."))
    say("And now?")

    assert len(notes_told(fake_model, STATUS_NOTE_GONE)) == 1


@pytest.mark.usefixtures("saved_plan")
def test_a_chat_begun_without_the_note_gets_no_ads_state(fake_model: FakeModel, say: Say) -> None:
    fake_model.respond("produce", turn(says="The plan is saved."))
    say("Where are we?")
    fake_model.respond("produce", turn(says="Scene 1 is next."))
    say("And now?")

    assert notes_told(fake_model, STATUS_NOTE_GONE) == []


def test_a_turn_recorded_with_the_status_note_still_loads() -> None:
    handoff = TurnHandoff.model_validate(
        {"conversation": [], "tools": ["read_ad"], "snapshot": "The ad as it stood."}
    )

    assert handoff.snapshot == "The ad as it stood."
    assert handoff.model_dump(mode="json")["snapshot"] == "The ad as it stood."


def test_chat_picture_numbers_said_are_read_from_every_wording_but_the_producers() -> None:
    conversation: list[Happened] = [
        Said(by="user", text="Use chat pictures 3, 4 and 5, and chat picture 9."),
        StepFinished(
            text="Portraits ready.",
            pictures=[Shown(label="Host portrait (chat picture 12)", key="portrait.png")],
        ),
        Said(by="agent", text="I will use chat picture 7."),
    ]
    assert chat_pictures_said(conversation) == {3, 4, 5, 9, 12}
