"""The owner changes named ideas on an open Ideas card; only those are rewritten (#1348)."""

from typing import Any

import pytest
from django.db.models.signals import post_save
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.tasks import restart_dead_producers
from chat.models import Message
from gateway.fake import turn
from jobs.models import Job, PlanCard, ProducedItem

from .conftest import ScriptedProducer, chat, given_to_the_producer
from .test_ideas_card_look import IDEAS, LOOK_CARD
from .test_plan_card import _answer, _card_shown, _messages
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

MOTHER = {
    **IDEAS[0],
    "title": "A mother gives it to her son",
    "opens": "A mother wraps the scarf around her son at the gate, and he waves from the bus.",
    "who_in_it": "Mother and son",
}
FROST_AT_NIGHT = {**IDEAS[1], "title": "A walker out at night", "sells": "warm after dark"}


def _cards(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    return [m["plan_card"] for m in _messages(api, session_id) if m.get("plan_card")]


def _change(api: APIClient, session_id: str, card: int, **sent: Any) -> Any:
    return api.post(f"/api/sessions/{session_id}/plan-cards/{card}/changes/", sent, format="json")


def _rewrites(*ideas: tuple[int, dict[str, Any]], **more: Any) -> Any:
    return turn(
        calls=[
            (
                "change_ideas",
                {
                    "ideas": [{**idea, "replaces": number} for number, idea in ideas],
                    "ideas_pick": None,
                    "pick_why": "",
                    "why": "The owner asked to change named ideas.",
                    **more,
                },
            )
        ]
    )


def test_a_note_on_one_idea_rewrites_only_that_idea_and_starts_nothing(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    for idea in old.card["questions"][0]["choices"]:
        for shot in idea["shots"]:
            del shot["starts_from_photo"]
            del shot["no_photo_because"]
    old.save(update_fields=["card"])
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    sent = _change(api, session_id, old.pk, notes={"1": "Make it at night."}, ideas=[0])

    assert sent.status_code == 201, sent.json()
    assert Message.objects.filter(session_id=session_id, role="user").latest("pk").sent_by
    assert ("user", "Change these ideas:\n“First frost”: Make it at night.") in chat(
        api, session_id
    )
    told = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert "“First frost”: Make it at night." in told
    old.refresh_from_db()
    new = PlanCard.objects.exclude(pk=old.pk).get()
    assert old.replaced_at is not None and old.answer is None
    old_ideas = old.card["questions"][0]["choices"]
    new_ideas = new.card["questions"][0]["choices"]
    assert new_ideas[0] == old_ideas[0] and new_ideas[2] == old_ideas[2]
    assert new_ideas[1]["title"] == "A walker out at night"
    assert all("starts_from_photo" in shot for shot in new_ideas[1]["shots"])
    assert "replaces" not in new_ideas[1]
    assert new.card["questions"][0]["pick"] == old.card["questions"][0]["pick"]
    assert new.card["pick_why"] == old.card["pick_why"]
    [replaced, shown] = _cards(api, session_id)
    assert replaced["state"] == "replaced" and shown["state"] == "open"
    assert [idea.get("changed", False) for idea in shown["questions"][0]["choices"]] == [
        False,
        True,
        False,
    ]
    # The rewritten idea comes back ticked beside the owner's ticks (#1410).
    assert shown["ticked"] == [0, 1]
    assert not Job.objects.filter(chosen_plan__isnull=False).exists()
    result = ToolCall.objects.get(tool="change_ideas").result
    assert "idea 2" in result


def test_notes_on_two_ideas_rewrite_both_and_may_move_the_pick(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    producer.fake_model.respond(
        "produce",
        _rewrites(
            (1, MOTHER),
            (2, FROST_AT_NIGHT),
            ideas_pick=2,
            pick_why="A night walk shows how warm it keeps you.",
        ),
    )

    sent = _change(
        api, session_id, old.pk, notes={"0": "A mother instead.", "1": "At night.", "2": " "}
    )

    assert sent.status_code == 201, sent.json()
    new = PlanCard.objects.exclude(pk=old.pk).get()
    new_ideas = new.card["questions"][0]["choices"]
    assert [idea["title"] for idea in new_ideas] == [
        "A mother gives it to her son",
        "A walker out at night",
        IDEAS[2]["title"],
    ]
    assert new_ideas[2] == old.card["questions"][0]["choices"][2]
    assert new.card["questions"][0]["pick"] == 1
    assert new.card["pick_why"] == "A night walk shows how warm it keeps you."
    assert new.card["changed"] == [0, 1]


def test_a_rewrite_for_an_idea_the_card_has_not_got_is_refused_and_can_be_fixed(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    producer.fake_model.respond("produce", _rewrites((4, MOTHER)), _rewrites((1, MOTHER)))

    assert _change(api, session_id, old.pk, notes={"0": "A mother."}).status_code == 201

    [refused, made] = ToolCall.objects.filter(tool="change_ideas").order_by("pk")
    assert "idea 4" in refused.result
    assert made.answer == "made"


@pytest.mark.parametrize("state", ["answered", "replaced"])
def test_notes_to_a_closed_card_are_refused_and_change_nothing(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str, state: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()
    if state == "answered":
        producer.fake_model.respond("produce", turn(says="On it."))
        assert _answer(api, session_id, card.pk, ideas=[0]).status_code == 201
    else:
        PlanCard.objects.filter(pk=card.pk).update(replaced_at="2026-12-07T00:00:00Z")
    before = [said for said in chat(api, session_id) if said[0] != "notice"]

    sent = _change(api, session_id, card.pk, notes={"0": "A mother."})

    assert sent.status_code == 409
    assert [said for said in chat(api, session_id) if said[0] != "notice"] == before
    assert PlanCard.objects.count() == 1


def test_a_blank_note_is_refused(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()

    sent = _change(api, session_id, card.pk, notes={"0": "  "})

    assert sent.status_code == 400


def test_notes_while_an_ad_is_being_made_rewrite_the_newer_card(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    """A card only starts new ads, so it takes changes while other ads are being made."""
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    producer.fake_model.respond("produce", turn(says="On it."))
    first = PlanCard.objects.get()
    assert _answer(api, session_id, first.pk, ideas=[0]).status_code == 201
    producer.told("Show me more ideas.", turn(calls=[("show_plan_card", LOOK_CARD)]))
    newer = PlanCard.objects.latest("pk")
    Job.objects.get(number=1).produced.create(
        kind=ProducedItem.Kind.MUSIC, file="music.mp3", version=1
    )
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    sent = _change(api, session_id, newer.pk, notes={"1": "Make it at night."})

    assert sent.status_code == 201, sent.json()
    newest = PlanCard.objects.latest("pk")
    assert newest.pk != newer.pk
    assert newest.card["questions"][0]["choices"][1]["title"] == "A walker out at night"


def test_a_pick_out_of_range_stays_and_a_blank_reason_for_a_new_pick_is_said(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT), ideas_pick=7))
    assert _change(api, session_id, old.pk, notes={"1": "At night."}).status_code == 201
    kept = PlanCard.objects.latest("pk")
    assert kept.card["questions"][0]["pick"] == old.card["questions"][0]["pick"]
    assert "the pick was 7, so the pick stays" in ToolCall.objects.get(tool="change_ideas").result

    producer.fake_model.respond("produce", _rewrites((3, MOTHER), ideas_pick=3, pick_why=" "))
    assert _change(api, session_id, kept.pk, notes={"2": "A mother."}).status_code == 201

    newest = PlanCard.objects.latest("pk")
    assert newest.card["questions"][0]["pick"] == 2
    assert newest.card["pick_why"] == " "
    result = ToolCall.objects.filter(tool="change_ideas").latest("pk").result
    assert "pick_why was blank" in result


def test_rewriting_the_picked_idea_takes_its_new_reason(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    pick = old.card["questions"][0]["pick"] + 1
    producer.fake_model.respond(
        "produce", _rewrites((pick, MOTHER), pick_why="A mother's gift is why most people buy it.")
    )

    assert _change(api, session_id, old.pk, notes={str(pick - 1): "A mother."}).status_code == 201

    new = PlanCard.objects.latest("pk")
    assert new.card["pick_why"] == "A mother's gift is why most people buy it."
    assert new.card["questions"][0]["pick"] == pick - 1


def test_a_worker_that_stops_after_the_new_card_finishes_the_call_without_another_card(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    with (
        pytest.raises(WorkerStopped),
        the_worker_stops(
            post_save, PlanCard, when=lambda card: card.pk != old.pk, after_commit=True
        ),
    ):
        _change(api, session_id, old.pk, notes={"1": "At night."})

    call = ToolCall.objects.get(tool="change_ideas")
    assert not call.finished
    the_producer_died(session_id)
    producer.fake_model.answer_unscripted("produce", lambda _: turn())

    restart_dead_producers()

    call.refresh_from_db()
    assert call.finished and call.answer == "made"
    assert PlanCard.objects.count() == 2
    assert "idea 2" in call.result
