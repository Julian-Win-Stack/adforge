"""Ticks, change notes and the owner's own idea live together on the Ideas card (#1349)."""

import pytest
from rest_framework.test import APIClient

from gateway.fake import turn
from jobs.models import Job, PlanCard

from .conftest import ScriptedProducer, chat, given_to_the_producer, producer_turns, results_of
from .test_ideas_card_change import FROST_AT_NIGHT, _change, _rewrites
from .test_ideas_card_look import IDEAS, LOOK_CARD
from .test_plan_card import IDEAS as CARD_IDEAS
from .test_plan_card import _answer, _card_shown, _messages
from .test_typed_card_answers import ALL_THREE, CHANGED, _made_lines, _take, _titles

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

OWN = "Someone opens it on a train platform."


@pytest.mark.parametrize("ticked", [[0, 2], [1]])
def test_own_words_beside_ticks_start_one_ad_and_go_to_the_producer(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    ticked: list[int],
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(api, session_id, card.pk, ideas=ticked, idea=OWN, choices={"length": 1})

    assert sent.status_code == 201, sent.json()
    text = sent.json()["message"]["text"]
    for index in ticked:
        assert f"“{IDEAS[index]['title']}”" in text
    assert f"My own idea: {OWN}" in text.splitlines()
    # Like words alone, they start one ad the Producer's take reuses; the ticks are its to read.
    [job] = Job.objects.all()
    assert job.chosen_plan and job.chosen_plan["owner_idea"] == OWN
    assert job.chosen_plan["idea"] is None
    told = [
        part["text"] for part in given_to_the_producer(producer_turns()) if part.get("by") == "user"
    ][-1]
    assert f"own-idea box: “{OWN}”" in told and "take_owners_idea" in told
    for index in ticked:
        assert f"{index + 1} “{IDEAS[index]['title']}”" in told
    # Their words may change a ticked idea, so nothing is announced before the Producer reads.
    assert not [said for role, said in chat(api, session_id) if "I'll make" in said]


def test_an_own_idea_alone_still_makes_one_ad_from_the_owners_words(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(api, session_id, card.pk, choices={"length": 1}, idea=OWN)

    assert sent.status_code == 201, sent.json()
    [job] = Job.objects.all()
    assert job.chosen_plan and job.chosen_plan["owner_idea"] == OWN


def test_update_the_ideas_keeps_the_ticks_and_the_own_idea_text(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    sent = _change(api, session_id, old.pk, notes={"1": "At night."}, ideas=[0, 2], idea=OWN)

    assert sent.status_code == 201, sent.json()
    [*_, shown] = [m["plan_card"] for m in _messages(api, session_id) if m.get("plan_card")]
    assert shown["ticked"] == [0, 1, 2]  # the rewritten idea comes back ticked (#1410)
    assert shown["own_idea"] == OWN
    assert not Job.objects.filter(chosen_plan__isnull=False).exists()
    assert ("user", "Change these ideas:\n“First frost”: At night.") in chat(api, session_id)


def test_ticks_and_own_words_changing_one_make_one_ad_per_tick_with_the_change(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    draft = Job.objects.get(session_id=session_id)
    card = PlanCard.objects.get()
    changed = {
        **CHANGED,
        "replaces": 2,
        "shots": [
            {**CHANGED["shots"][0], "shows": " ", "starts_from_photo": "998"},
            {**CHANGED["shots"][0], "starts_from_photo": "999"},
            *CHANGED["shots"][1:],
        ],
    }
    producer.fake_model.respond(
        "produce",
        turn(calls=[_take(idea_numbers=[1, 2, 3], changed_ideas=[changed])]),
        turn(says="Planning them now."),
    )

    sent = _answer(api, session_id, card.pk, ideas=[0, 1, 2], idea=ALL_THREE, choices={})

    assert sent.status_code == 201, sent.json()
    ads = list(Job.objects.order_by("number"))
    assert [ad.number for ad in ads] == [1, 2, 3]
    assert ads[0].pk == draft.pk
    assert _titles(session_id) == [
        CARD_IDEAS[0]["title"],
        "Drops into the holder",
        CARD_IDEAS[2]["title"],
    ]
    assert [line.split(":")[0] for line in _made_lines(api, session_id)] == [
        "Ad 1",
        "Ad 2",
        "Ad 3",
    ]
    [told] = results_of("take_owners_idea")
    assert "Idea 2, shot 1: picture 999 is not a real picture of this product." in told
    assert "picture 998" not in told
