"""A whole Producer chat keeps its earlier turns as it makes and delivers three ads."""

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import timedelta
from itertools import count, pairwise
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import picture_room, plan_card
from agents.models import PictureLeft, ProducerSummary
from chat.models import Session
from gateway import anthropic_adapter, gateway
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import Happened, Said, StepFinished, Summary, ToolUse, Turn
from jobs import notices
from jobs.models import Job, LibraryItem, PlanCard, ProducedItem, SceneStep

from .conftest import (
    REVIEW_FIRST_AD,
    ScriptedProducer,
    given_to_the_producer,
    producer_turns,
    results_of,
    scripted_turns,
)
from .test_dropped_ads import ad_1_planned, more_ads  # noqa: F401 (a fixture)
from .test_dropped_ads import draw as draw_for
from .test_ideas_ads import OWNERS_15, plan
from .test_note_photos import NOTES, filed, labelled, sending_notes  # noqa: F401 (a fixture)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_plan_card import _answer, _card_shown, _the_card, an_idea
from .test_producer_see import _library_picture, _see
from .test_producer_summary import _BLOCK, _check, _summary_reply
from .test_scene_pictures import PICTURE_PASSES
from .test_steering_rows import Watched, watched  # noqa: F401 (a fixture)
from .test_write_plan import MIXED_SCENES, free_scene_from

pytestmark = pytest.mark.django_db(transaction=True)


def test_ideas_card_replays_the_guidance_saved_before_the_five_ways() -> None:
    card_data = {
        "questions": [
            {"key": "plan", "choices": [an_idea("The first sip")], "pick": 0},
        ],
    }
    answer = {"plan": 0}
    old_guidance = f"{plan_card.BEFORE_PLAN}\n{plan_card.CLOSEST_PHOTO_SHOT}"
    saved = PlanCard(card=card_data, answer={**answer, "producer_plan_guidance": old_guidance})

    assert plan_card.for_producer(saved) == (
        f"{plan_card.for_producer(PlanCard(card=card_data, answer=answer))}\n\n{old_guidance}"
    )


def test_three_ads_keep_the_whole_conversation(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    anthropic_client: MagicMock,
) -> None:
    settings.ONE_AD_AT_A_TIME = True
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    first = Job.objects.get(session_id=session_id)
    details = {_library_picture(first, number) for number in range(1, 52)}
    numbers = list(
        LibraryItem.objects.filter(file__in=details)
        .order_by("number")
        .values_list("number", flat=True)
    )
    assert len(numbers) == 51
    note = "Keep the light soft, please."
    talking = {
        **MIXED_SCENES[0],
        "line": "I reach for this stoneware mug every single morning before I leave for work.",
    }
    calls: list[tuple[str, dict[str, Any]]] = []
    for ad, voice, mood, look in (
        (1, "Warm and clear", "Acoustic guitar", "Dark curls"),
        (2, "Low and bright", "Bright strings", "Round glasses"),
        (3, "Easy and upbeat", "Soft piano", "Short auburn hair"),
    ):
        calls.extend(
            [
                (
                    "write_plan",
                    plan(
                        ad=ad,
                        scenes=[talking],
                        voice=voice,
                        music_mood=mood,
                        person={"looks": look, "gender": "woman"},
                    ),
                ),
                ("create_person", {"ad": ad}),
                ("run_planning_checks", {"ad": ad}),
                ("create_music", {"ad": ad}),
                draw(ad=ad),
            ]
        )

    def look_at(numbers: list[int]) -> Turn:
        return turn(calls=[_see("library_item", number=number) for number in numbers])

    fake_model.respond(
        "produce",
        replace(
            turn(calls=calls),
            reasoning_items=(
                {"type": "thinking", "thinking": "Plan each approved idea.", "signature": "signed"},
            ),
        ),
        # The note stops that turn before its calls; the next turn reads it and asks again.
        meanwhile(lambda: say(note), look_at(numbers[:17])),
        look_at(numbers[:17]),
        look_at(numbers[17:34]),
        look_at(numbers[34:]),
        turn(says="I will keep the light soft in all three ads."),
    )
    answered = _answer(api, session_id, card_id, ideas=[0, 1, 2], choices=OWNERS_15)
    assert answered.status_code == 201, answered.json()
    assert fake_model.left("produce") == 0
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("transcribe_line", lambda _: {"text": talking["line"]})

    def next_step_for(ad: int) -> None:
        step = SceneStep.objects.get(pk__in=producer.steps.held, scene__job__number=ad)
        producer.steps.held.remove(step.pk)
        producer.steps.held.insert(0, step.pk)

    for ad in (1, 2, 3):
        next_step_for(ad)
        producer.woken(film(ad=ad), f"I’m filming ad {ad}.")
        next_step_for(ad)
        if ad == 3:
            fake_model.INPUT_TOKENS = 300_000
        producer.woken(
            keep(1, ad=ad),
            ("assemble_ad", {"ad": ad}),
            ("see", {**REVIEW_FIRST_AD[1], "ad": ad}),
            f"Here is ad {ad}.",
        )

    turns = [request for request in fake_model.turns_taken if request.purpose == "produce"]
    assert len(turns) >= 3
    compared = 0
    for earlier, later in pairwise(turns):
        history = earlier.handoff.conversation
        assert later.handoff.conversation[: len(history)] == history
        assert later.instructions == earlier.instructions
        assert later.tools == earlier.tools
        # What Claude is sent: the earlier request's messages with only more at the end, and
        # no status note after them (#1426). A next call with no thinking of its own is sent
        # beside the earlier turn's calls, so only a later request that starts its new part
        # otherwise is compared block by block.
        if not starts_a_tool_turn_without_thinking(later.handoff.conversation[len(history) :]):
            sent = as_sent(history)
            assert as_sent(later.handoff.conversation)[: len(sent)] == sent
            compared += 1
    assert compared >= 3
    assert all(not request.handoff.snapshot for request in turns)
    final = turns[-1].handoff.conversation
    seen = [picture.key for item in final for picture in item.pictures]
    assert details.issubset(seen)
    assert len(seen) == len(set(seen))
    assert any(isinstance(item, Said) and item.by == "user" and item.text == note for item in final)
    files = list(
        ProducedItem.objects.filter(job__session_id=session_id, kind=ProducedItem.Kind.FINISHED_AD)
        .order_by("job__number")
        .values_list("file", flat=True)
    )
    assert len(files) == 3
    delivered = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert all(
        any(
            file in attachment["url"]
            for message in delivered
            for attachment in message["attachments"]
        )
        for file in files
    )

    session = Session.objects.get(pk=session_id)
    block = {**_BLOCK, "content": f'The owner requested, "{note}"'}
    uploads = count()
    anthropic_client.files.upload.side_effect = lambda **_: SimpleNamespace(
        id=f"file_{next(uploads)}"
    )
    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply(block)
    original_now = timezone.now
    monkeypatch.setattr(timezone, "now", lambda: original_now() + timedelta(seconds=240))
    _check(session)
    create.assert_called_once()
    summary = ProducerSummary.objects.get(session=session)
    assert summary.block == block
    ((kind, pk),) = summary.cut_source.items()
    cut = next(i for i, each in enumerate(final) if each.source_id == f"{kind}:{pk}")
    first_after = len(fake_model.turns_taken)
    change = "Make only ad two a little shorter."
    producer.told(
        change,
        ("set_cut_windows", {"ad": 2, "windows": [{"scene": 1, "length": 3.25}]}),
        ("assemble_ad", {"ad": 2}),
        "Here is the shorter ad two.",
    )
    after = [
        request.handoff.conversation
        for request in fake_model.turns_taken[first_after:]
        if request.purpose == "produce"
    ]
    summary_item, *rest = after[0]
    assert isinstance(summary_item, Summary) and summary_item.block == block
    kept = final[cut:]
    assert rest[: len(kept)] == kept
    last_reply, recovery_note, owner_change, *told_again = rest[len(kept) :]
    # The changing facts whose telling the summary cut away are told again once (#1423).
    assert told_again and all(
        isinstance(each, StepFinished) and each.passive for each in told_again
    )
    assert isinstance(last_reply, Said) and last_reply.text == "Here is ad 3."
    assert isinstance(recovery_note, StepFinished)
    assert recovery_note.system_note_id == summary.recovery_note_id
    assert any(photo.label.startswith("Library picture") for photo in recovery_note.pictures)
    assert summary.tip_files == []
    assert isinstance(owner_change, Said) and owner_change.text == change
    for earlier_history, later_history in pairwise(after):
        assert later_history[: len(earlier_history)] == earlier_history
        if not starts_a_tool_turn_without_thinking(later_history[len(earlier_history) :]):
            sent = as_sent(earlier_history)
            assert as_sent(later_history)[: len(sent)] == sent
    counts = [
        Job.objects.get(session=session, number=ad)
        .produced.filter(kind=ProducedItem.Kind.FINISHED_AD)
        .count()
        for ad in (1, 2, 3)
    ]
    assert counts == [1, 2, 1]

    # Where pictures go inside the request (Bedrock), the oldest leave once in one step when
    # the request would carry too many, and the next request starts word for word the same
    # (spec #1745).
    monkeypatch.setattr(picture_room, "sends_pictures_inline", lambda: True)
    monkeypatch.setattr(gateway, "inline_size", lambda _: 1_000_000)
    in_view = {picture.key for item in after[-1] for picture in item.pictures}
    # One picture over: every picture that may leave does, and ad one's frames fit after.
    settings.PRODUCER_PICTURES_MOST_MB = len(in_view) - 1
    settings.PRODUCER_PICTURES_LEFT_MB = 1
    first_after = len(fake_model.turns_taken)
    producer.told(
        "Thanks, all good.",
        ("see", {**REVIEW_FIRST_AD[1], "ad": 1}),
        "I looked at ad one again.",
    )
    stepped, looked_again = [
        request.handoff.conversation
        for request in fake_model.turns_taken[first_after:]
        if request.purpose == "produce"
    ][:2]
    assert len({picture.key for item in stepped for picture in item.pictures}) < len(in_view)
    gone = PictureLeft.objects.filter(session=session).first()
    assert gone is not None
    assert any(
        gone.label in told_text_of(item) and gone.again in told_text_of(item) for item in stepped
    )
    assert not any(isinstance(item, ToolUse) and item.reasoning for item in stepped)
    sent = as_sent(stepped)
    assert as_sent(looked_again)[: len(sent)] == sent
    left = [w for w in notices.warnings_for(session) if w["kind"] == "pictures_left_for_room"]
    assert len(left) == 1
    assert looked_again[-1].pictures


def told_text_of(item: Happened) -> str:
    return item.result if isinstance(item, ToolUse) else getattr(item, "text", "")


def starts_a_tool_turn_without_thinking(added: Sequence[Happened]) -> bool:
    return bool(added) and isinstance(added[0], ToolUse) and not added[0].reasoning


def as_sent(conversation: Sequence[Happened]) -> list[tuple[str, dict[str, Any]]]:
    """Each block of the messages Claude is sent for `conversation`, with its role, in order,
    without the cache marks that move to the end of each request."""
    sources = {
        picture.key: {"type": "file", "file_id": f"file_{picture.key}"}
        for item in conversation
        for picture in item.pictures
    }
    messages, _ = anthropic_adapter._messages(conversation, sources)
    return [
        (message["role"], {key: value for key, value in block.items() if key != "cache_control"})
        for message in messages
        for block in message["content"]
    ]


PLAN_EDITS: dict[str, tuple[str, dict[str, Any]]] = {
    "remove": ("remove_scene", {"ad": 1, "scene": 1}),
    "add in the middle": (
        "add_scene",
        {"ad": 1, "at": 1, "scene_plan": free_scene_from(MIXED_SCENES[2])},
    ),
    "reorder": ("reorder_scenes", {"ad": 1, "order": [3, 1, 2]}),
}


@pytest.mark.usefixtures("producer_starts_page_read")
@pytest.mark.parametrize("edit", PLAN_EDITS)
def test_a_plan_edit_keeps_the_scene_results_already_given(
    ad_1_planned: None,  # noqa: F811 (the fixture)
    producer: ScriptedProducer,
    fake_model: FakeModel,
    session_id: str,
    edit: str,
) -> None:
    """Scenes renumbered after their results were given keep their old notes word for word:
    the Producer reads the new numbers from the edit's answer."""
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    more_ads(session_id, 1)
    producer.told(
        "Draw scenes 2 and 3 of ad 1.",
        draw_for(2, ad=1),
        draw_for(3, ad=1),
        "I'm making those pictures.",
    )
    producer.woken("The first picture is ready.")
    producer.woken("Both pictures are ready.")
    before = given_to_the_producer(producer_turns())
    finished = [item["text"] for item in before if item["kind"] == "step_finished"]
    assert any(text.startswith("Ad 1, scene 2: ") for text in finished), finished
    assert any(text.startswith("Ad 1, scene 3: ") for text in finished), finished

    tool, arguments = PLAN_EDITS[edit]
    producer.told("Change the plan of ad 1.", (tool, arguments), "Done.")
    assert results_of(tool)[-1].startswith("Changed the plan"), results_of(tool)[-1]
    after = given_to_the_producer(producer_turns())
    assert after[: len(before)] == before


def test_a_second_ad_keeps_the_label_of_a_photo_already_given(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,  # noqa: F811 (the fixture)
    labelled: None,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,
) -> None:
    """A photo sent with a scene's note in a one-ad chat keeps its label after a second ad
    starts: only files given after that name their ad."""
    fake_model.respond("produce", *scripted_turns(*filed(1), reply="Scene 2 uses your photo."))
    sending_notes(api, session_id, NOTES, [2])
    before = given_to_the_producer(producer_turns())
    label = "[Attached 1 picture: owner photo 1 (chat picture 2), sent with the Scene 2 note]"
    assert any(item.get("text", "").endswith(label) for item in before), before

    more_ads(session_id, 1)
    producer.told("How is it going?", "Ad 2 is waiting for its plan.")
    after = given_to_the_producer(producer_turns())
    assert after[: len(before)] == before
