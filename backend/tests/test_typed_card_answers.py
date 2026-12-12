"""The owner's typed words answer the Ideas card (#1355): in the card's own-idea box or in the
chat, they may choose the card's ideas, change one of them, or answer its questions. The
Producer is scripted and the model faked."""

import re
from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import meanwhile, turn
from jobs.models import Job, PlanCard, ProducedItem

from .conftest import (
    READABLE,
    ScriptedProducer,
    chat,
    given_to_the_producer,
    recorded,
    results_of,
    shots_for,
)
from .test_plan_card import (
    CARD,
    IDEAS,
    OWNER_IDEA,
    _answer,
    _card_shown,
    _messages,
    _the_card,
    _write_plan,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

ALL_THREE = (
    "do all 3. but for the second one, propose a different action because hugging is so over. "
    "it should still be warm but realistic."
)
CHANGED_SHOTS = [
    {**shot, "shows": f"She sets the mug in the cup holder, take {number}."}
    for number, shot in enumerate(shots_for(20), start=1)
]
CHANGED = {
    **IDEAS[1],
    "title": "Drops into the holder",
    "opens": "She sets the mug in her car's cup holder and drives off.",
    "shots": CHANGED_SHOTS,
}


def _take(**given: Any) -> tuple[str, dict[str, Any]]:
    return (
        "take_owners_idea",
        {"idea": None, "idea_number": None, "option_named": "", **given},
    )


def _ads(session_id: str) -> list[Job]:
    return list(Job.objects.filter(session_id=session_id).order_by("number"))


def _titles(session_id: str) -> list[str]:
    return [ad.chosen_plan["idea"]["title"] for ad in _ads(session_id) if ad.chosen_plan]


def _made_lines(api: APIClient, session_id: str) -> list[str]:
    return [text for role, text in chat(api, session_id) if role == "agent" and "I'll make" in text]


def _answered_in_own_words(
    producer: ScriptedProducer,
    link: str,
    api: APIClient,
    session_id: str,
    words: str,
    *take: Any,
    card: dict[str, Any] | None = None,
    choices: dict[str, int] | None = None,
) -> Job:
    """Show the card, then the owner answers it in the own-idea box and the Producer takes."""
    _card_shown(producer, link, card=card)
    draft = Job.objects.get(session_id=session_id)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond(
        "produce", *[turn(calls=[call]) for call in take], turn(says="Planning them now.")
    )
    answered = _answer(api, session_id, card_id, choices=choices or {}, idea=words)
    assert answered.status_code == 201, answered.json()
    return draft


def test_own_words_on_the_card_can_start_all_three_ideas_reusing_the_first_ad(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    draft = _answered_in_own_words(
        producer, product_page_url, api, session_id, "do all 3", _take(idea_numbers=[1, 2, 3])
    )

    ads = _ads(session_id)
    assert [ad.number for ad in ads] == [1, 2, 3]
    assert ads[0].pk == draft.pk
    assert _titles(session_id) == [idea["title"] for idea in IDEAS]
    lines = _made_lines(api, session_id)
    assert [line.split(":")[0] for line in lines] == ["Ad 1", "Ad 2", "Ad 3"]
    assert PlanCard.objects.filter(session_id=session_id).count() == 1
    assert all(f"Ad {n}: I kept" in results_of("take_owners_idea")[0] for n in (1, 2, 3))


def test_own_words_can_change_one_of_the_chosen_ideas(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _answered_in_own_words(
        producer,
        product_page_url,
        api,
        session_id,
        ALL_THREE,
        _take(idea_numbers=[1, 2, 3], changed_ideas=[{**CHANGED, "replaces": 2}]),
    )

    assert _titles(session_id) == [IDEAS[0]["title"], "Drops into the holder", IDEAS[2]["title"]]
    second = _ads(session_id)[1]
    assert second.chosen_plan is not None
    assert [shot["shows"] for shot in second.chosen_plan["idea"]["shots"]] == [
        shot["shows"] for shot in CHANGED_SHOTS
    ]
    assert second.target_seconds == 20
    assert _ads(session_id)[2].chosen_plan["idea"]["shots"] == IDEAS[2]["shots"]  # type: ignore[index]
    lines = _made_lines(api, session_id)
    assert lines[1] == (
        "Ad 2: I'll make “Drops into the holder”, about 20 seconds.\n"
        "She sets the mug in her car's cup holder and drives off."
    )
    go_note = results_of("take_owners_idea")[0].splitlines()[1]
    assert go_note.startswith("Ad 2: I kept “Drops into the holder”")
    assert "She sets the mug in the cup holder, take 1." in go_note
    assert PlanCard.objects.filter(session_id=session_id).count() == 1


def test_the_same_words_typed_in_the_chat_with_the_card_open_make_the_same_ads(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)

    producer.told(
        ALL_THREE,
        _take(idea_numbers=[1, 2, 3], changed_ideas=[{**CHANGED, "replaces": 2}]),
        "Planning them now.",
    )

    assert _titles(session_id) == [IDEAS[0]["title"], "Drops into the holder", IDEAS[2]["title"]]
    assert _made_lines(api, session_id)[1].startswith("Ad 2: I'll make “Drops into the holder”")
    assert PlanCard.objects.filter(session_id=session_id).count() == 1


def test_own_words_naming_one_idea_make_one_ad_from_it(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    draft = _answered_in_own_words(
        producer, product_page_url, api, session_id, "the second one", _take(idea_number=2)
    )

    assert [ad.pk for ad in _ads(session_id)] == [draft.pk]
    assert _titles(session_id) == [IDEAS[1]["title"]]
    assert "owner_idea" not in (Job.objects.get(pk=draft.pk).chosen_plan or {})


def test_answers_changed_on_the_card_stand_and_answers_in_the_words_are_taken(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    yes_no = {"choices": ["Yes", "No"], "pick": 2, "product_options": None}
    card = {
        **CARD,
        "questions": [{"asks": "Show a hand?", **yes_no}, {"asks": "Add our logo?", **yes_no}],
    }
    # The Producer numbers the questions as it wrote them: 1 "Show a hand?", 2 "Add our logo?",
    # and names the card's own length step "length".
    # Like the card, the answer sends every question but the length step: the owner changed
    # the hand to Yes and left the logo at its pick.
    _answered_in_own_words(
        producer,
        product_page_url,
        api,
        session_id,
        "the first one, 30 seconds, no hand, and add our logo",
        _take(
            idea_number=1,
            question_answers=[
                {"question": "length", "choice": 3},
                {"question": 1, "choice": 2},
                {"question": 2, "choice": 1},
            ],
        ),
        card=card,
        choices={"question_1": 0, "question_2": 1},
    )

    [ad] = _ads(session_id)
    assert ad.chosen_plan is not None
    assert ad.chosen_plan["question_1"] == "Yes"
    assert ad.chosen_plan["question_2"] == "Yes"
    assert ad.target_seconds == 30
    assert "question 1 was already answered on the card" in results_of("take_owners_idea")[0]
    assert "question 2" not in results_of("take_owners_idea")[0]


def test_a_plain_take_after_a_new_idea_in_the_box_keeps_their_idea(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    words = "Someone drinking it on the morning train"
    draft = _answered_in_own_words(producer, product_page_url, api, session_id, words, _take())

    assert results_of("take_owners_idea")[0].startswith("Refused:")
    assert [ad.pk for ad in _ads(session_id)] == [draft.pk]
    kept = Job.objects.get(pk=draft.pk).chosen_plan
    assert kept is not None and kept["owner_idea"] == words and kept["idea"] is None


def test_harmless_slips_in_changed_ideas_are_fixed_and_named(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    first_change = {**CHANGED, "title": "An earlier change"}
    _answered_in_own_words(
        producer,
        product_page_url,
        api,
        session_id,
        "make the second one, but more realistic",
        _take(
            idea_number=2,
            changed_ideas=[
                {**first_change, "replaces": 2},
                {**CHANGED, "replaces": 2},
                {**IDEAS[2], "title": "Ten years, changed", "replaces": 3},
            ],
        ),
    )

    assert _titles(session_id) == ["Drops into the holder", "Ten years, changed"]
    told = results_of("take_owners_idea")[0]
    assert told.startswith("Code changed:")
    assert "idea 2 was changed twice" in told
    assert "changed idea 3 was not in idea_numbers" in told
    assert any(
        "changed twice" in text for _, text in recorded(api, session_id, kind="plan_card_adjusted")
    )


def test_more_ads_start_from_an_answered_card_while_ads_are_being_made(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond("produce", turn(says="Starting both."))
    assert _answer(api, session_id, card_id, ideas=[0, 1], choices={}).status_code == 201
    first = _ads(session_id)[0]
    first.produced.create(kind=ProducedItem.Kind.MUSIC, file="music.mp3", version=1)
    before = str(given_to_the_producer(3))

    producer.told("also make idea 3", _take(idea_numbers=[3]), "Starting ad 3.")

    assert _titles(session_id) == [idea["title"] for idea in IDEAS]
    assert _made_lines(api, session_id)[-1].startswith(f"Ad 3: I'll make “{IDEAS[2]['title']}”")
    assert _the_card(api, session_id)["answer"]["plan"] == [0, 1]
    pattern = r"\[The shop owner gave their go[^\]]*\]"
    assert re.findall(pattern, before) == re.findall(pattern, str(given_to_the_producer(5)))


def test_your_picks_in_the_first_message_starts_the_picks_with_the_card(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make an ad for {product_page_url}, your picks",
        ("read_page", {"link": product_page_url, "target_seconds": None, "why": "To start."}),
        turn(calls=[("show_plan_card", {**CARD, "why": "The page is read."}), _take()]),
        "Planning it now.",
    )

    assert _titles(session_id) == [IDEAS[0]["title"]]
    assert _the_card(api, session_id)["state"] == "answered"
    assert _made_lines(api, session_id) == [
        f"I'll make “{IDEAS[0]['title']}”, about 15 seconds.\n{IDEAS[0]['opens']}"
    ]


def test_a_take_waits_for_an_owner_reply_that_arrived_during_the_turn(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]

    def answered_while_thinking() -> None:
        assert _answer(api, session_id, card_id, ideas=[1], choices={}).status_code == 201

    producer.told(
        "go",
        meanwhile(answered_while_thinking, turn(calls=[_take(idea_numbers=[1, 2, 3])])),
        "I saw your answer.",
    )

    assert not results_of("take_owners_idea")[0].startswith("Ad ")
    assert _titles(session_id) == [IDEAS[1]["title"]]


def test_the_owners_answer_reads_the_same_to_the_producer_after_the_take(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _answered_in_own_words(
        producer, product_page_url, api, session_id, "do all 3", _take(idea_numbers=[1, 2, 3])
    )

    pattern = r"\[The shop owner gave their go[^\]]*\]"
    before = re.findall(pattern, str(given_to_the_producer(3)))
    after = re.findall(pattern, str(given_to_the_producer(4)))
    assert before and before == after
    assert "do all 3" in before[0]


def test_an_own_idea_ad_with_a_plan_keeps_it_and_more_ideas_start_fresh_ads(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _answered_in_own_words(
        producer,
        product_page_url,
        api,
        session_id,
        "Someone drinking it on the morning train",
        _take(idea=OWNER_IDEA),
        _write_plan(),
    )
    planned = _ads(session_id)[0].chosen_plan

    producer.told("also make ideas 2 and 3", _take(idea_numbers=[2, 3]), "Planning them.")

    assert [ad.number for ad in _ads(session_id)] == [1, 2, 3]
    assert _ads(session_id)[0].chosen_plan == planned
    assert _titles(session_id)[1:] == [IDEAS[1]["title"], IDEAS[2]["title"]]


def test_a_changed_idea_is_checked_like_a_card_idea(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    blank = {**CHANGED, "special_shot": " "}
    _answered_in_own_words(
        producer,
        product_page_url,
        api,
        session_id,
        ALL_THREE,
        _take(idea_numbers=[1, 2, 3], changed_ideas=[{**blank, "replaces": 2}]),
    )

    refused = results_of("take_owners_idea")[0]
    assert refused.startswith("Refused: the changed idea 2, 'Drops into the holder', has a blank")
    assert len(_ads(session_id)) == 1
    assert Job.objects.get(session_id=session_id).chosen_plan["idea"] is None  # type: ignore[index]
    assert any(
        "changed idea couldn't be kept" in text
        for _, text in recorded(api, session_id, kind="plan_card_invalid")
    )


def test_an_own_idea_then_another_idea_from_the_card_make_two_ads(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    words = "my morning-train idea, and also make idea 2"
    draft = _answered_in_own_words(
        producer,
        product_page_url,
        api,
        session_id,
        words,
        _take(idea=OWNER_IDEA),
        _take(idea_numbers=[2]),
    )

    ads = _ads(session_id)
    assert [ad.number for ad in ads] == [1, 2]
    assert ads[0].pk == draft.pk
    assert ads[0].chosen_plan is not None
    assert ads[0].chosen_plan["owner_idea"] == words
    assert _titles(session_id) == [OWNER_IDEA["title"], IDEAS[1]["title"]]


def test_words_typed_after_the_card_answer_win_over_its_taps(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = {
        **CARD,
        "questions": [
            {"asks": "Show a hand?", "choices": ["Yes", "No"], "pick": 2, "product_options": None}
        ],
    }
    _card_shown(producer, product_page_url, card=card)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond("produce", turn(says="Starting both."))
    answered = _answer(api, session_id, card_id, ideas=[0, 1], choices={"question_1": 0})
    assert answered.status_code == 201

    producer.told(
        "also make idea 3, but with no hand",
        _take(idea_numbers=[3], question_answers=[{"question": 1, "choice": 2}]),
        "Starting ad 3.",
    )

    ads = _ads(session_id)
    assert [ad.chosen_plan["question_1"] for ad in ads if ad.chosen_plan] == ["Yes", "Yes", "No"]
    assert "Code changed" not in results_of("take_owners_idea")[0]


def test_the_chat_shows_the_owners_answer_and_names_each_ad_from_the_card(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _answered_in_own_words(
        producer,
        product_page_url,
        api,
        session_id,
        ALL_THREE,
        _take(idea_numbers=[1, 2, 3], changed_ideas=[{**CHANGED, "replaces": 2}]),
    )

    titles = {"1": IDEAS[0]["title"], "2": "Drops into the holder", "3": IDEAS[2]["title"]}
    [answer] = [
        m for m in _messages(api, session_id) if m.get("plan_card_answer") and m["role"] == "user"
    ]
    assert answer["plan_card_answer"]["plan"] is None
    assert answer["plan_card_answer"]["idea"] == ALL_THREE
    assert answer["plan_card_answer"]["ad_titles"] == titles
    assert _the_card(api, session_id)["answer"]["ad_titles"] == titles
