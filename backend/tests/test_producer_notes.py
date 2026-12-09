"""Notes the Producer leaves on its forms reach later turns through the chat."""

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from agents import snapshot
from agents.loop import Agent
from agents.models import ToolCall
from agents.scene_agent.keep_clip import KeepClip
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall

from .conftest import READABLE, ScriptedProducer, handoffs, results_of
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_plan_card import CARD, _answer, _the_card
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, free_plan_from, plan


def test_a_scene_tool_without_why_has_no_later_note() -> None:
    agent = Agent(name="scene_agent", purpose="scene_agent", instructions="", tools=[KeepClip])
    [tool] = agent.tool_specs()
    assert {"why", "not_asked"}.isdisjoint(tool.arguments.model_json_schema()["properties"])


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_an_ideas_card_note_reaches_the_producers_film_turn_after_folding(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    note = "Keep the handle on the window side when showing the mug."
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", CARD | {"not_asked": note})]),
    )
    ToolCall.objects.filter(tool="show_plan_card").update(fold_line="Showed the Ideas card.")
    card = _the_card(api, producer.session_id)
    fake_model.respond("produce", turn(says="I will plan your choice."))
    assert _answer(api, producer.session_id, card["id"], use_picks=True).status_code == 201

    action = "Steam rises from the mug while the glaze catches the light."
    scene = MIXED_SCENES[2] | {"shows": action, "start_photo": None, "starts_from": "drawn"}
    draft = free_plan_from(plan(scenes=[scene], person=None, voice=None))
    producer.told("Plan that choice.", ("write_plan", draft | {"not_asked": "nothing"}))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told("Draw that shot.", draw(description=action), "Drawing the mug now.")
    producer.steps_run()

    # Every turn so far was given the status note, as before #1426.
    for call in ModelCall.objects.filter(purpose="produce"):
        call.handoff = {**call.handoff, "snapshot": "The ad as it stood."}
        call.save(update_fields=["handoff"])
    producer.told("Film that shot.", film(description=action), "Filming the mug now.")
    # The folded call shows one line, so its note is given once on the first turn without
    # the status note (#1426).
    film_turn = handoffs("produce")[-2]
    assert str(film_turn["conversation"]).count(f"- (show_plan_card) {note}") == 1
    assert "- (write_plan) nothing" not in str(film_turn["conversation"])
    assert results_of("film")[-1].startswith("Started")


@pytest.mark.django_db(transaction=True)
def test_a_summary_gives_only_the_latest_thirty_meaningful_notes_it_cut_away(
    session_id: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    now = timezone.now()
    calls = [
        ToolCall(
            session=session,
            agent="producer",
            tool="read_ad",
            call_id=f"saved_{number}",
            arguments={},
            finished_at=now,
            left_for_later=f"A detail from turn {number}.",
            fold_line="Read the ad.",
        )
        for number in range(1, 33)
    ]
    calls.extend(
        ToolCall(
            session=session,
            agent="producer",
            tool="read_ad",
            call_id=f"placeholder_{number}",
            arguments={},
            finished_at=now,
            left_for_later=placeholder,
            fold_line="Read the ad.",
        )
        for number, placeholder in enumerate(["Nothing.", "none", "N/A", ""] * 31)
    )
    ToolCall.objects.bulk_create(calls)
    summarized = {call.call_id for call in calls}

    after = snapshot.ads_after_summary(session, 10_000, summarized=summarized)
    assert [line for line in after.splitlines() if line.startswith("- (read_ad)")] == [
        f"- (read_ad) A detail from turn {number}." for number in range(3, 33)
    ]
