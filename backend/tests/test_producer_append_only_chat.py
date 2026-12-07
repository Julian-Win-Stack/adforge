"""A whole Producer chat keeps its earlier turns as it makes and delivers three ads."""

from collections.abc import Callable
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

from agents.models import ProducerSummary
from chat.models import Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import Said, StepFinished, Summary, Turn
from jobs.models import Job, LibraryItem, ProducedItem, SceneStep

from .conftest import REVIEW_FIRST_AD, ScriptedProducer
from .test_ideas_ads import OWNERS_15, plan
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_plan_card import _answer, _card_shown, _the_card
from .test_producer_see import _library_picture, _see
from .test_producer_summary import _BLOCK, _check, _summary_reply
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES

pytestmark = pytest.mark.django_db(transaction=True)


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
    for earlier, later in pairwise(turns):
        history = earlier.handoff.conversation
        assert later.handoff.conversation[: len(history)] == history
        assert later.instructions == earlier.instructions
        assert later.tools == earlier.tools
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
    last_reply, recovery_note, owner_change = rest[len(kept) :]
    assert isinstance(last_reply, Said) and last_reply.text == "Here is ad 3."
    assert isinstance(recovery_note, StepFinished)
    assert recovery_note.system_note_id == summary.recovery_note_id
    assert any(photo.label.startswith("Library picture") for photo in recovery_note.pictures)
    assert summary.tip_files == []
    assert isinstance(owner_change, Said) and owner_change.text == change
    for earlier_history, later_history in pairwise(after):
        assert later_history[: len(earlier_history)] == earlier_history
    counts = [
        Job.objects.get(session=session, number=ad)
        .produced.filter(kind=ProducedItem.Kind.FINISHED_AD)
        .count()
        for ad in (1, 2, 3)
    ]
    assert counts == [1, 2, 1]
