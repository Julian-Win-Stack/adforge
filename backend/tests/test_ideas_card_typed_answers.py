"""A typed answer under any question on the Ideas card, in the owner's words (#1350)."""

import pytest
from rest_framework.test import APIClient

from agents.plan_card import NO_LENGTH_READ, NO_OPTION_READ, TYPED_ANSWERS
from chat.models import Message
from gateway.fake import turn
from jobs.models import Job, PlanCard

from .conftest import ScriptedProducer, chat, given_to_the_producer, producer_turns
from .test_ideas_card_change import FROST_AT_NIGHT, _change, _rewrites
from .test_ideas_card_look import IDEAS, LOOK_CARD
from .test_picker_labels import labelled_page  # noqa: F401 (a fixture)
from .test_plan_card import (
    WHICH_STONE,
    _answer,
    _card_shown,
    _messages,
    _option_card,
    _read_with_options,
    _the_card,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

TYPED_LENGTH = "Make it 20 seconds"


def _told(after: int) -> str:
    said: list[str] = [
        part["text"] for part in given_to_the_producer(after) if part.get("by") == "user"
    ]
    return said[-1]


def _made(api: APIClient, session_id: str) -> list[str]:
    return [said for role, said in chat(api, session_id) if role == "agent" and "I'll make" in said]


def test_a_typed_length_is_kept_in_the_owners_words_and_waits_for_the_producer(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(
        api, session_id, card.pk, ideas=[1], choices={}, answers={"length": TYPED_LENGTH}
    )

    assert sent.status_code == 201, sent.json()
    message = sent.json()["message"]
    first, typed = message["text"].split("\n")
    assert first.startswith(f"Ad 1: “{IDEAS[1]['title']}”")
    assert typed == f"How long should the ad be? {TYPED_LENGTH}"
    assert message["plan_card_answer"]["typed"] == {"length": TYPED_LENGTH}
    # Nothing is announced from the listed picks: the Producer reads the owner's words first.
    assert _made(api, session_id) == []
    told = _told(producer_turns())
    assert f"How long should the ad be? “{TYPED_LENGTH}”" in told
    assert TYPED_ANSWERS in told
    [job] = Job.objects.all()
    assert job.chosen_plan and job.chosen_plan["target_seconds"] == 20
    assert "length" not in (PlanCard.objects.get().answer or {})


def test_a_typed_length_code_cannot_read_is_left_to_the_producer(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(api, session_id, card.pk, ideas=[0], choices={}, answers={"length": "Short"})

    assert sent.status_code == 201, sent.json()
    told = _told(producer_turns())
    assert f"How long should the ad be? “Short” ({NO_LENGTH_READ})" in told
    assert _made(api, session_id) == []


def test_a_typed_answer_to_another_question_reaches_the_ad_in_the_owners_words(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    asked = {"asks": "Show a hand?", "choices": ["Yes", "No"], "pick": 1, "product_options": None}
    _card_shown(producer, product_page_url, card={**LOOK_CARD, "questions": [asked]})
    card = PlanCard.objects.get()
    key = next(q["key"] for q in card.card["questions"] if q["asks"] == "Show a hand?")
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(
        api, session_id, card.pk, ideas=[0], choices={"length": 1}, answers={key: "Only a wrist"}
    )

    assert sent.status_code == 201, sent.json()
    assert sent.json()["message"]["text"].endswith("Show a hand? Only a wrist")
    [job] = Job.objects.all()
    assert job.chosen_plan and "Show a hand? Only a wrist" in job.chosen_plan["answers"]
    assert "Show a hand? Yes" not in str(job.chosen_plan) and "Show a hand? No" not in str(
        job.chosen_plan
    )
    assert "Show a hand? “Only a wrist”" in _told(producer_turns())
    assert _made(api, session_id) == []


def test_every_answer_ticked_starts_at_once_as_before(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(
        api, session_id, card.pk, ideas=[0], choices={"length": 1}, answers={"length": "   "}
    )

    assert sent.status_code == 201, sent.json()
    assert "typed" not in sent.json()["message"]["plan_card_answer"]
    assert _made(api, session_id) == [
        f"Ad 1: I'll make “{IDEAS[0]['title']}”, about 15 seconds.\n{IDEAS[0]['opens']}"
    ]


def test_a_typed_option_no_photo_shows_is_told_to_the_owner_not_swapped_for_the_pick(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,
) -> None:
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz", "Onyx"],
        turn(calls=[("show_plan_card", _option_card(WHICH_STONE))]),
    )
    card = _the_card(api, session_id)
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(
        api, session_id, card["id"], ideas=[0], choices={}, answers={"question_1": "onyx"}
    )

    assert sent.status_code == 201, sent.json()
    assert any(
        role == "notice" and "photos shows Onyx" in said for role, said in chat(api, session_id)
    )
    job = Job.objects.get()
    assert (job.chosen_plan or {}).get("product_option") == "Onyx"
    assert _made(api, session_id) == []


def test_a_typed_option_the_page_does_not_sell_goes_to_the_producer_to_tell_the_owner(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,
) -> None:
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", _option_card(WHICH_STONE))]),
    )
    card = _the_card(api, session_id)
    producer.fake_model.respond("produce", turn(says="Purple isn't sold here."))

    sent = _answer(
        api, session_id, card["id"], ideas=[0], choices={}, answers={"question_1": "Purple"}
    )

    assert sent.status_code == 201, sent.json()
    job = Job.objects.get()
    assert not (job.chosen_plan or {}).get("product_option")
    told = _told(producer_turns())
    assert "Which stone? “Purple”" in told
    assert f"Which stone? “Purple” ({NO_OPTION_READ})" in told
    assert _made(api, session_id) == []


def test_update_the_ideas_keeps_the_typed_answers_on_the_new_card(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    sent = _change(
        api, session_id, old.pk, notes={"1": "At night."}, ideas=[0], answers={"length": "20 s"}
    )

    assert sent.status_code == 201, sent.json()
    [*_, shown] = [m["plan_card"] for m in _messages(api, session_id) if m.get("plan_card")]
    assert shown["typed"] == {"length": "20 s"}
    assert not Job.objects.filter(chosen_plan__isnull=False).exists()
    assert Message.objects.filter(text__startswith="Change these ideas:").count() == 1


def test_a_typed_length_that_names_a_listed_choice_is_that_choice_in_the_owners_words(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(api, session_id, card.pk, ideas=[0], choices={}, answers={"length": "30 s"})

    assert sent.status_code == 201, sent.json()
    answer = PlanCard.objects.get().answer or {}
    asked = next(q for q in card.card["questions"] if q["key"] == "length")
    assert answer["length"] == asked["seconds"].index(30)
    assert answer["typed"] == {"length": "30 s"}
    [job] = Job.objects.all()
    assert job.target_seconds == 30
    assert "How long should the ad be? “30 s” (read as" in _told(producer_turns())


def test_a_typed_option_that_names_a_photographed_one_is_used(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,
) -> None:
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", _option_card(WHICH_STONE))]),
    )
    card = _the_card(api, session_id)
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(
        api, session_id, card["id"], ideas=[0], choices={}, answers={"question_1": "jade"}
    )

    assert sent.status_code == 201, sent.json()
    assert (Job.objects.get().chosen_plan or {}).get("product_option") == "Jade"
    assert "Which stone? “jade” (read as Jade)" in _told(producer_turns())
    assert _made(api, session_id) == []


def test_a_typed_length_reaches_the_producer_even_when_the_option_has_no_photo(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,
) -> None:
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz", "Onyx"],
        turn(calls=[("show_plan_card", _option_card(WHICH_STONE))]),
    )
    card = _the_card(api, session_id)
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(
        api,
        session_id,
        card["id"],
        ideas=[0],
        choices={},
        answers={"question_1": "Onyx", "length": "Short"},
    )

    assert sent.status_code == 201, sent.json()
    assert "How long should the ad be? “Short”" in _told(producer_turns())


@pytest.mark.parametrize(
    ("answers", "refused"),
    [({"plan": "the third"}, "plan"), ({"colour": "red"}, "colour")],
)
def test_a_typed_answer_to_no_question_after_the_ideas_is_refused(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    answers: dict[str, str],
    refused: str,
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()

    sent = _answer(api, session_id, card.pk, ideas=[0], choices={}, answers=answers)

    assert sent.status_code == 400
    assert refused in str(sent.json())
    assert PlanCard.objects.get().answer is None


def test_change_notes_keep_only_answers_to_the_cards_questions(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    producer.fake_model.respond("produce", _rewrites((2, FROST_AT_NIGHT)))

    sent = _change(
        api,
        session_id,
        old.pk,
        notes={"1": "At night."},
        ideas=[0],
        answers={"length": " 20 s ", "plan": "x", "colour": "red"},
    )

    assert sent.status_code == 201, sent.json()
    [*_, shown] = [m["plan_card"] for m in _messages(api, session_id) if m.get("plan_card")]
    assert shown["typed"] == {"length": "20 s"}


def test_an_older_plan_card_takes_no_typed_answers(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()
    card.card.pop("buy")
    card.save(update_fields=["card"])

    sent = _answer(api, session_id, card.pk, choices={"plan": 0}, answers={"length": "20 s"})

    assert sent.status_code == 400
    assert "typed answers" in str(sent.json())
    assert PlanCard.objects.get().answer is None


def test_an_own_idea_alone_keeps_the_typed_answers(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    card = PlanCard.objects.get()
    producer.fake_model.respond("produce", turn(says="On it."))

    sent = _answer(
        api, session_id, card.pk, choices={}, idea="A mug on a train", answers={"length": "Short"}
    )

    assert sent.status_code == 201, sent.json()
    assert sent.json()["message"]["plan_card_answer"]["typed"] == {"length": "Short"}
    [job] = Job.objects.all()
    assert job.chosen_plan and job.chosen_plan["owner_idea"] == "A mug on a train"
    assert "How long should the ad be? Short" in job.chosen_plan["answers"]
