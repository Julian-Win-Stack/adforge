"""Read folded calls and hidden pictures from older chats through the Producer."""

from collections.abc import Callable

import pytest

from adforge import file_store
from agents import playbooks
from agents.models import SystemNote, ToolCall
from chat.models import Attachment, Message
from gateway.fake import FakeModel, turn
from gateway.types import ToolUse
from jobs.models import Job, ProducedItem

from .conftest import (
    REVIEW_FIRST_AD,
    ScriptedProducer,
    given_to_the_producer,
    producer_turns,
    without_fact_notes,
)
from .test_free_scene_plan import free_plan, free_scene
from .test_write_plan import write_through_chat

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_legacy_tool_answer_is_restored_from_its_saved_call_id(
    fake_model: FakeModel, page_read: str, say: Callable[..., None]
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("see", {"what": "library_item", "scene": None, "number": 1})]),
        turn(says="I can see the product from the front."),
    )
    say("Show the front view.")
    earlier = ToolCall.objects.get(tool="see")
    assert earlier.pictures
    earlier.fold_line = "see: made (Showing the first library item)."
    earlier.pictures_hidden = True
    earlier.save(update_fields=["fold_line", "pictures_hidden"])
    fake_model.respond(
        "produce",
        turn(calls=[("read_earlier_call", {"call_id": earlier.call_id})]),
        turn(says="The front view is still available."),
    )

    say("Show the same view again.")

    expected = next(
        each
        for each in fake_model.turns_taken[-2].handoff.conversation
        if isinstance(each, ToolUse) and each.call_id == earlier.call_id
    )
    assert expected.result.startswith(earlier.fold_line)
    assert earlier.call_id in expected.result
    assert earlier.result not in expected.result
    assert expected.pictures == []
    recovered = ToolCall.objects.get(tool="read_earlier_call")
    assert recovered.result == f"Your {earlier.tool} call answered:\n{earlier.result}"
    assert recovered.pictures == earlier.pictures


def test_a_legacy_picture_answer_keeps_its_first_rendering_in_the_prefix(
    fake_model: FakeModel, page_read: str, say: Callable[..., None]
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("see", {"what": "library_item", "scene": None, "number": 1})]),
        turn(says="I can see the first photo."),
    )
    say("Show the first photo.")
    earlier = ToolCall.objects.get(tool="see")
    earlier.fold_line = "see: made (Showing the first library item)."
    earlier.save(update_fields=["fold_line"])
    fake_model.respond(
        "produce",
        turn(calls=[("see", {"what": "library_item", "scene": None, "number": 2})]),
        turn(says="I can see the second photo too."),
    )

    say("Show the second photo.")

    first, following = [each.handoff.conversation for each in fake_model.turns_taken[-2:]]
    (old_answer,) = [
        item for item in first if isinstance(item, ToolUse) and item.call_id == earlier.call_id
    ]
    assert earlier.fold_line not in old_answer.result
    assert old_answer.result.startswith(earlier.result)
    assert following[: len(first)] == first


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_legacy_folded_plan_keeps_its_restored_editing_tips_after_delivery(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plan = free_plan(free_scene(text_only=True))
    write_through_chat(producer, fake_model, product_page_url, plan)
    saved = ToolCall.objects.get(tool="write_plan", job=Job.objects.get())
    saved.fold_line = "write_plan: made (Saved the plan)."
    saved.save(update_fields=["fold_line"])

    producer.told("What's left?", "The ad is ready to edit.")

    (given,) = [
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, ToolUse) and each.call_id == saved.call_id
    ]
    assert given.result.startswith(saved.fold_line)
    assert given.result.endswith(f"{playbooks.read('edit')}\n\n{playbooks.read('sound')}")
    assert playbooks.read("checking") not in given.result

    producer.told(
        "Show me the finished ad.",
        ("create_music", {}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here is the ad.",
    )
    delivered = ProducedItem.objects.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert Attachment.objects.filter(message__role=Message.Role.AGENT, file=delivered.file).exists()
    producer.told("Thanks.", "You're welcome.")

    (after_delivery,) = [
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, ToolUse) and each.call_id == saved.call_id
    ]
    assert after_delivery == given


def test_a_legacy_hidden_background_picture_can_be_read_again(
    fake_model: FakeModel,
    session_id: str,
    page_read: str,
    say: Callable[..., None],
) -> None:
    sheet = ToolCall.objects.get(tool="read_page").pictures[0]["key"]

    def finished_note(text: str) -> SystemNote:
        key = file_store.save(f"{text}.jpg", file_store.read(sheet))
        return SystemNote.objects.create(
            session_id=session_id,
            kind=SystemNote.Kind.PAGE_VIDEOS,
            text=text,
            pictures=[{"label": text, "key": key}],
        )

    old = finished_note("First watch completed")
    fake_model.respond("produce", turn(says="I saw the first watch."))
    say("What did the watch find?")

    fresh = [finished_note("Second watch completed"), finished_note("Third watch completed")]
    old.pictures_hidden = True
    old.save(update_fields=["pictures_hidden"])
    fake_model.respond("produce", turn(says="The other watches finished, too."))
    say("How are the other videos?")

    note_id = f"system_note_{old.pk}"
    fake_model.respond(
        "produce",
        turn(calls=[("read_earlier_call", {"call_id": note_id})]),
        turn(says="I can see the first watch again."),
    )
    say("Show the first watch again.")

    before_recovery = given_to_the_producer(producer_turns() - 1)
    previous, *recent = [
        each for each in without_fact_notes(before_recovery) if each.get("passive")
    ]
    assert old.text in previous["text"]
    assert note_id in previous["text"]
    assert "pictures" not in previous
    assert [each["pictures"] for each in recent] == [note.pictures for note in fresh]
    (recovery,) = [
        each
        for each in given_to_the_producer(producer_turns())
        if each.get("tool") == "read_earlier_call"
    ]
    assert recovery["pictures"] == old.pictures
