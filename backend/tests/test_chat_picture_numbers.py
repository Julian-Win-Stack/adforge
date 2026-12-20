"""Every picture that reaches the Producer's conversation says its chat picture number, the
number make_picture takes (ticket #1424): an owner photo beside its owner photo number, and a
picture the app posts to the chat beside its own label. Driven through the chat with every
model faked at the gateway; the tests read the conversation the Producer was given."""

from collections.abc import Callable

import pytest
from pytest_django import Settings

from agents.models import ToolCall
from chat.models import Attachment, Message
from gateway.fake import FakeModel, turn
from gateway.types import Said, ToolUse
from jobs.models import Job, ProducedItem

from .conftest import HeldSteps, handoffs, photo
from .test_make_picture import LABEL, PASSES, PROMPT
from .test_one_agent_scene_pictures import draw, saved_plan  # noqa: F401 (a fixture)
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

Say = Callable[..., None]


def owner_messages(fake_model: FakeModel) -> list[str]:
    return [
        each.text
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, Said) and each.by == "user"
    ]


def test_owner_photos_are_named_by_their_chat_picture_numbers(
    fake_model: FakeModel, say: Say
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": PROMPT, "chat_pictures": [1], "label": LABEL})]),
        turn(says="Here's your picture."),
    )
    say("Make a picture of this bottle on grey.", ("bottle.png", photo(81)))

    fake_model.respond("produce", turn(says="Got both."))
    say("Two more photos.", ("left.png", photo(82)), ("right.png", photo(83)))

    *_, first, latest = owner_messages(fake_model)
    assert "owner photo 1 (chat picture 1)" in first
    # The app's picture took chat picture 2, so the owner's next photos are 3 and 4.
    assert "owner photos 2 and 3 (chat pictures 3 and 4)" in latest
    made = next(
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, ToolUse) and each.tool == "make_picture"
    )
    assert "Posted chat picture 2:" in made.result


@pytest.mark.usefixtures("saved_plan")
def test_a_posted_starting_picture_says_its_chat_picture_number_and_make_picture_uses_it(
    fake_model: FakeModel, say: Say, steps: HeldSteps, settings: Settings
) -> None:
    settings.PRODUCER_MOST_NUDGES = 1
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    fake_model.answer_unscripted("produce", lambda _: turn())
    say("Draw the first scene.", ("hand.png", photo(84)))

    steps.run_next()
    # Drawing posts nothing (#1970): the Producer posts it to show it before filming.
    assert not Attachment.objects.filter(scene=1, message__role="agent").exists()
    starting = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    fake_model.respond(
        "produce",
        turn(calls=[("show_pictures", {"pictures": [starting.pk]})]),
        turn(says="Here it is."),
    )
    say("Show me the picture.")
    posted = Attachment.objects.filter(scene=1, message__role="agent").get()
    number = 2  # The owner's photo is chat picture 1.
    [shown] = [
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, ToolUse) and each.tool == "show_pictures"
    ]
    assert posted.file == starting.file
    assert f"starting picture {starting.pk} (chat picture {number})" in shown.result

    fake_model.respond("check_made_picture", PASSES)
    fake_model.respond(
        "produce",
        turn(
            calls=[("make_picture", {"prompt": PROMPT, "chat_pictures": [number], "label": LABEL})]
        ),
        turn(says="Made it."),
    )
    say("Make a picture from that scene's picture.")

    assert ToolCall.objects.get(tool="make_picture").answer == "made"
    (drawing,) = handoffs("make_picture")
    assert posted.file in drawing["pictures"]
    assert Job.objects.count() == 1


def test_an_owner_message_given_before_numbers_were_said_keeps_its_words(
    fake_model: FakeModel, say: Say
) -> None:
    fake_model.respond("produce", turn(says="Nice photo."))
    say("Here is the bottle.", ("bottle.png", photo(81)))
    Message.objects.filter(role=Message.Role.USER).update(says_chat_pictures=False)

    fake_model.respond("produce", turn(says="Still here."))
    say("Anything else?")

    first, _ = owner_messages(fake_model)
    assert first.endswith("[Attached 1 picture: owner photo 1]")
