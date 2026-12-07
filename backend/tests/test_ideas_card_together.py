"""Ticks, change notes and the owner's own idea live together on the Ideas card (#1349)."""

import pytest
from rest_framework.test import APIClient

from gateway.fake import turn
from jobs.models import Job, PlanCard

from .conftest import ScriptedProducer, chat, given_to_the_producer, producer_turns
from .test_ideas_card_change import FROST_AT_NIGHT, _change, _rewrites
from .test_ideas_card_look import IDEAS, LOOK_CARD
from .test_plan_card import _answer, _card_shown, _messages

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

OWN = "Someone opens it on a train platform."


@pytest.mark.parametrize("ticked", [[0, 2], [1]])
def test_own_words_beside_ticks_go_to_the_producer_and_start_no_ad_of_their_own(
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
    # One ad per ticked idea; the words are the Producer's to read, not one more ad.
    jobs = list(Job.objects.order_by("number"))
    assert [job.chosen_plan and job.chosen_plan["idea"]["title"] for job in jobs] == [
        IDEAS[index]["title"] for index in ticked
    ]
    assert all("owner_idea" not in (job.chosen_plan or {}) for job in jobs)
    told = [
        part["text"] for part in given_to_the_producer(producer_turns()) if part.get("by") == "user"
    ][-1]
    assert f"own-idea box: “{OWN}”" in told and "take_owners_idea" in told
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
    assert shown["ticked"] == [0, 2]
    assert shown["own_idea"] == OWN
    assert not Job.objects.filter(chosen_plan__isnull=False).exists()
    assert ("user", "Change these ideas:\n“First frost”: At night.") in chat(api, session_id)
