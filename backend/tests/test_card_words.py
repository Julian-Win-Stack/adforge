"""While the Producer writes the chat's first Ideas card, the page is given the words of it the
owner may read, as they are written (spec #1567, ticket #1570). Through the chat from the first
message (just the product link), outside services faked: the fake model hands the card call
over in parts as a streaming model does."""

import json
from collections.abc import Callable
from typing import Any

import jiter
import pytest
from rest_framework.test import APIClient

from agents import card_words
from agents.plan_card import OneAgentIdea, Shot
from chat.models import Session
from gateway.fake import FakeModel, turn, written_in_parts
from gateway.types import ModelRequest, Turn
from jobs import notices
from jobs.models import PlanCard

from .conftest import READABLE, recorded, signed_in_client
from .test_plan_card import CARD, IDEAS, _the_card

pytestmark = pytest.mark.django_db(transaction=True)

FIRST_REPLY = "This is an insulated mug. Three ideas are on the way."
SHOWN_BOXES = ("title", "kind", "opens", "sells", "shots", "facts")


@pytest.fixture(autouse=True)
def every_word_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    """Parts arrive faster than a second apart here: save each one."""
    monkeypatch.setattr(card_words, "SAVE_EVERY_SECONDS", 0)


def card_seen(session_id: str) -> dict[str, Any] | None:
    """The card's words as the page is given them: the ideas wait's `card`, None once the
    endpoint has nothing to tell."""
    asked = signed_in_client().get(f"/api/sessions/{session_id}/ideas-wait/")
    if asked.status_code == 204:
        return None
    assert asked.status_code == 200
    words: dict[str, Any] | None = asked.json()["card"]
    return words


def as_written(card: dict[str, Any]) -> str:
    """The card call's input as Claude writes it: each idea's and shot's boxes in the order
    the tool's form asks for them."""

    def in_order(boxes: dict[str, Any], form: type[OneAgentIdea] | type[Shot]) -> dict[str, Any]:
        return {name: boxes[name] for name in form.model_fields if name in boxes}

    ideas = [
        in_order({**idea, "shots": [in_order(s, Shot) for s in idea["shots"]]}, OneAgentIdea)
        for idea in card["ideas"]
    ]
    return json.dumps({**card, "ideas": ideas})


def up_to(written: str, end: str, *, nth: int = 1) -> dict[str, Any]:
    """The input so far once Claude has written up to the `nth` `end`."""
    at = -1
    for _ in range(nth):
        at = written.index(end, at + 1)
    so_far: dict[str, Any] = jiter.from_json(
        written[: at + len(end)].encode(), partial_mode="trailing-strings"
    )
    return so_far


def first_card_written(
    fake_model: FakeModel,
    parts: list[dict[str, Any]],
    seen: list[dict[str, Any] | None],
    session_id: str,
    card: dict[str, Any] = CARD,
) -> None:
    def reading(_: ModelRequest[Any]) -> dict[str, str]:
        seen.append(card_seen(session_id))
        return READABLE

    fake_model.answer_unscripted("check_page", reading)
    fake_model.respond("write_first_reply", {"text": FIRST_REPLY})
    fake_model.respond(
        "produce",
        written_in_parts(
            "show_plan_card",
            parts,
            then=turn(calls=[("show_plan_card", card)]),
            after_each=lambda: seen.append(card_seen(session_id)),
        ),
    )


def test_the_first_card_fills_in_as_it_is_written_and_goes_once_it_is_saved(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
) -> None:
    written = as_written(CARD)
    seen: list[dict[str, Any] | None] = []
    first_card_written(
        fake_model,
        [
            up_to(written, '"opening": "I read the page'),
            up_to(written, '"title": "Hot all mo'),
            up_to(written, '"story": "Fits the'),
            up_to(written, '"ideas_pick": 1'),
        ],
        seen,
        session_id,
    )

    say(f"Make an ad for {product_page_url}")

    finished = _the_card(api, session_id)["questions"][0]["choices"]
    shown = [{box: idea[box] for box in SHOWN_BOXES} for idea in finished]
    assert seen == [
        None,
        {"opening": "I read the page", "ideas": [], "ideas_done": False},
        {
            "opening": CARD["opening"],
            "ideas": [{"kind": "Product in use", "title": "Hot all mo"}],
            "ideas_done": False,
        },
        # The first idea is finished once the next one starts, with only hidden boxes so far.
        {"opening": CARD["opening"], "ideas": [shown[0], {}], "ideas_done": False},
        {"opening": CARD["opening"], "ideas": shown, "ideas_done": True},
        {"opening": CARD["opening"], "ideas": shown, "ideas_done": True},
    ]
    # Only the page's boxes: never the length or a hidden box.
    assert "seconds" not in json.dumps(seen)
    assert PlanCard.objects.filter(session_id=session_id).count() == 1
    assert card_seen(session_id) is None
    assert Session.objects.get(pk=session_id).ideas_card_words is None


MARK = "HIDDEN-BOX-MARK"


def _marked_idea(idea: dict[str, Any], number: int) -> dict[str, Any]:
    return {
        **idea,
        **{
            box: f"{MARK} {box} {number}"
            for box in (
                "story",
                "built_on",
                "feeling",
                "reason_seen",
                "special_shot",
                "why",
                "who_is_on_screen",
                "key_moment",
            )
        },
        "shots": [
            {
                **shot,
                "product_where": f"{MARK} product_where",
                "differs_from_before": f"{MARK} differs_from_before",
                "spoken_words": 7919,
            }
            for shot in idea["shots"]
        ],
    }


MARKED_CARD: dict[str, Any] = {
    **CARD,
    **{
        box: f"{MARK} {box}"
        for box in ("buy", "want", "special", "buyers", "buy_reasons", "pick_why")
    },
    "ideas": [_marked_idea(idea, number) for number, idea in enumerate(IDEAS, 1)],
    "questions": [
        {
            "asks": f"{MARK} asks",
            "choices": [f"{MARK} choice 1", f"{MARK} choice 2"],
            "pick": 1,
            "product_options": None,
        }
    ],
}


def test_no_hidden_box_of_the_card_call_ever_reaches_the_page(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], session_id: str
) -> None:
    written = as_written(MARKED_CARD)
    # The input as it stands every few characters, cut anywhere, words and all.
    parts = [
        jiter.from_json(written[:end].encode(), partial_mode="trailing-strings")
        for end in range(1, len(written), 23)
    ]
    seen: list[dict[str, Any] | None] = []
    first_card_written(fake_model, parts, seen, session_id, card=MARKED_CARD)

    say(f"Make an ad for {product_page_url}")

    assert len(seen) == len(parts) + 2
    assert PlanCard.objects.filter(session_id=session_id).exists()
    told = json.dumps(seen)
    assert MARK not in told and "7919" not in told
    # The owner's boxes did reach it.
    assert "Ten-year guarantee" in told


def test_words_that_cannot_be_saved_leave_the_card_unharmed(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    session_id: str,
    api: APIClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("the database said no")

    monkeypatch.setattr(card_words, "_save", broken)
    written = as_written(CARD)
    seen: list[dict[str, Any] | None] = []
    first_card_written(
        fake_model,
        [up_to(written, '"opening": "I read'), up_to(written, '"title": "Hot')],
        seen,
        session_id,
    )

    say(f"Make an ad for {product_page_url}")

    assert seen == [None, None, None, None]
    assert _the_card(api, session_id)["questions"][0]["choices"][0]["title"] == "Hot all morning"
    [(level, text)] = recorded(api, session_id, kind=notices.CARD_WORDS_NOT_SAVED.name)
    assert "the database said no" in text


def test_a_turn_that_ends_without_the_card_leaves_no_words(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], session_id: str
) -> None:
    written = as_written(CARD)
    seen: list[dict[str, Any] | None] = []
    fake_model.answer_unscripted("check_page", lambda _: READABLE)
    fake_model.respond("write_first_reply", {"text": FIRST_REPLY})
    fake_model.respond(
        "produce",
        written_in_parts(
            "show_plan_card",
            [up_to(written, '"title": "Hot')],
            then=turn(says="Something stopped me. Shall I try again?"),
            after_each=lambda: seen.append(card_seen(session_id)),
        ),
    )

    say(f"Make an ad for {product_page_url}")

    assert seen[0] is not None and seen[0]["ideas"] == [{"kind": "Product in use", "title": "Hot"}]
    assert not PlanCard.objects.filter(session_id=session_id).exists()
    assert card_seen(session_id) is None


def test_a_card_after_the_first_saves_no_words(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], session_id: str
) -> None:
    seen: list[dict[str, Any] | None] = []
    first_card_written(fake_model, [], seen, session_id)
    say(f"Make an ad for {product_page_url}")
    written = as_written(CARD)
    seen.clear()
    fake_model.respond(
        "produce",
        written_in_parts(
            "show_plan_card",
            [up_to(written, '"opening": "I read'), up_to(written, '"title": "Hot')],
            then=turn(calls=[("show_plan_card", CARD)]),
            after_each=lambda: seen.append(card_seen(session_id)),
        ),
        turn(says="Here are new ideas."),
    )

    say("Make them all happier")

    assert PlanCard.objects.filter(session_id=session_id).count() == 2
    assert seen == [None, None, None]


def test_a_refused_cards_words_stay_until_the_next_card_writes_its_own(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], session_id: str
) -> None:
    refused = {**CARD, "ideas": [{**IDEAS[0], "story": ""}, *IDEAS[1:]]}
    seen: list[dict[str, Any] | None] = []

    def second_card() -> Turn:
        seen.append(card_seen(session_id))
        return turn(calls=[("show_plan_card", CARD)])

    fake_model.answer_unscripted("check_page", lambda _: READABLE)
    fake_model.respond("write_first_reply", {"text": FIRST_REPLY})
    fake_model.respond(
        "produce",
        written_in_parts("show_plan_card", [], then=turn(calls=[("show_plan_card", refused)])),
        second_card,
    )

    say(f"Make an ad for {product_page_url}")

    # While the agent writes again, the page still shows the refused card's words.
    [between] = seen
    assert between is not None and between["ideas_done"]
    assert [idea["title"] for idea in between["ideas"]] == [idea["title"] for idea in IDEAS]
    assert PlanCard.objects.filter(session_id=session_id).count() == 1
    assert card_seen(session_id) is None
