"""Ideas and go through the chat, with a scripted Producer and model services faked."""

from typing import Any

import pytest
from django.db.models.signals import post_save, pre_save
from django.utils import timezone
from rest_framework.test import APIClient

from agents import cut, loop, plan_card
from agents.models import SystemNote, ToolCall
from agents.tasks import restart_dead_producers
from chat import messages
from chat.models import Message, Session
from gateway.fake import meanwhile, turn
from gateway.models import ModelCall
from gateway.types import ModelRequest
from jobs import listing_size, picture_rules, product_look, product_options
from jobs.library_items import PICTURE_SIDE
from jobs.models import Job, PlanCard, ProducedItem, Product
from jobs.notices import warnings_for_ad
from jobs.picture_rules import (
    LAST_RESORT_FACT,
    PEOPLE_BEFORE_PLAN,
    REAL_PICTURE_FACTS,
    REAL_PICTURE_ORDER,
)
from jobs.product_edges import LIST_FACT
from jobs.real_pictures import LIST_HEADING

from .conftest import (
    LABELLED,
    LOOK_WRITTEN,
    PLAN,
    READABLE,
    FakeFirecrawl,
    ScriptedProducer,
    chat,
    checked_plan,
    given_to_the_producer,
    handoffs,
    paid_for,
    plan_for_scenes,
    recorded,
    results_of,
    shampoo_picked,
    shots_for,
    told_text,
)
from .test_picker_labels import label, labelled_page  # noqa: F401 (a fixture)
from .test_producer_page_media import mark, marks_of
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


SHOWN_SHOTS = [{"shows": "A hand picks up the mug."}, {"shows": "Steam rises from the coffee."}]


PICK_TAIL = (
    f"{plan_card.CLOSEST_PHOTO_SHOT}\n{plan_card.PICK_PICTURES_NOTE}\n{plan_card.SHOOTING_NOTE}"
)

# The story boxes every idea writes.
STORY_BOXES = {
    "buyer_moment": "A commuter at the kitchen counter, keys in hand.",
    "belief": "From: any mug will do. To: this one keeps up with the morning.",
    "change": "First shot a cold mug; last shot it is still steaming.",
    "sentence": "When the commute runs long, the coffee is still hot, because of the mug.",
    "first_frame": "A hand grabs the mug off the counter.",
    "swap": "A plain mug would leave the coffee cold.",
}


def an_idea(title: str, *, seconds: int = 15, kind: str = "Product in use") -> dict[str, Any]:
    return {
        "kind": kind,
        "seconds": seconds,
        "title": title,
        "built_on": f"What makes {title} different.",
        "opens": f"Opens on {title}.",
        "why": "It answers whether the mug fits their routine.",
    }


def at_length(idea: dict[str, Any], seconds: int) -> dict[str, Any]:
    return {**idea, "shots": shots_for(seconds)}


def _card_idea(idea: dict[str, Any]) -> dict[str, Any]:
    """The Producer's idea: its length comes from its shots, not from a number it writes."""
    seconds = idea["seconds"]
    return {
        **{key: value for key, value in idea.items() if key != "seconds"},
        **STORY_BOXES,
        "story": f"{idea['title']} begins with the mug in use and ends on its finish.",
        "shots": shots_for(seconds),
        "reason_seen": f"A held mug makes the reason for {idea['title']} visible.",
        "special_shot": f"The close shot shows the mug's finish for {idea['title']}.",
        "longer_adds": "You would also see the mug still steaming at the office.",
        "who_is_on_screen": "No one.",
        "key_moment": "",
        "face_on_screen": "no_one",
        "spoken_lines": 0,
        "feeling": "It feels easy to choose what fits.",
        "who_in_it": "Product only",
        "sells": f"what makes {idea['title']} different",
    }


IDEAS = [
    _card_idea(an_idea("Hot all morning")),
    _card_idea(an_idea("Fits the cup holder", kind="Daily routine")),
    _card_idea(an_idea("Ten-year guarantee", kind="Comparison")),
]

CARD: dict[str, Any] = {
    "opening": "I read the page and looked at its photos. Here are three ideas.",
    "buy": "A considered buy for someone with a long commute.",
    "special": "A hand-thrown stoneware finish.",
    "buyers": "Coffee drinkers with long commutes.",
    "buy_reasons": "They want a mug that holds their usual drink.",
    "ideas": IDEAS,
    "ideas_pick": 1,
    "pick_why": "That is the advantage they can see.",
    "questions": [],
    "option_named": "",
}


POINTS_OPENING = (
    "Good questions.\n"
    "- **Which mug:** The tall one. Its lid is the clearest difference.\n"
    "- **Which colour:** Green, the colour the page shows most.\n"
    "- **Several colours:** Yes, a last shot can line them up."
)


def test_a_product_link_gets_three_ideas_and_all_questions_before_making(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    ideas = [
        {
            "kind": kind,
            "seconds": seconds,
            "title": title,
            "built_on": "An insulated mug with a fitted lid.",
            "opens": opening,
            "why": reason,
        }
        for kind, seconds, title, opening, reason in [
            ("Product demo", 30, "Hot all morning", "Steam rises.", "Shows the insulation."),
            (
                "Day in the life",
                15,
                "Fits the cup holder",
                "The mug drops into a holder.",
                "Shows the fit.",
            ),
            (
                "Gifting",
                15,
                "For a coffee lover",
                "A ribbon comes off.",
                "Makes it feel like a gift.",
            ),
        ]
    ]
    questions = [
        {"asks": question, "choices": ["Yes", "No"], "pick": 2, "product_options": None}
        for question in ["Mention the guarantee?", "Show a hand?", "Use voice-over?", "Add a logo?"]
    ]
    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(
            calls=[
                (
                    "show_plan_card",
                    {
                        **CARD,
                        "opening": POINTS_OPENING,
                        "buy": "A considered buy because it needs to fit their routine.",
                        "ideas": [_card_idea(idea) for idea in ideas],
                        "ideas_pick": 2,
                        "pick_why": "Fit is the main buying question.",
                        "questions": questions,
                        "option_named": "",
                    },
                )
            ]
        ),
    )

    card = _the_card(api, session_id)
    offered = next(
        tool for tool in producer.fake_model.turns_taken[-1].tools if tool.name == "show_plan_card"
    )
    offered_schema = offered.arguments.model_json_schema()
    assert offered_schema["properties"]["opening"]["description"] == plan_card.OPENING_GUIDANCE
    assert card["opening"] == POINTS_OPENING
    assert PlanCard.objects.get(pk=card["id"]).card["opening"] == POINTS_OPENING
    idea_schema = offered_schema["$defs"]["OneAgentIdea"]
    assert next(iter(idea_schema["properties"])) == "buyer_moment"
    assert "story" in idea_schema["required"]
    saved_choices = PlanCard.objects.get(pk=card["id"]).card["questions"][0]["choices"]
    assert [choice["story"] for choice in saved_choices] == [
        _card_idea(idea)["story"] for idea in ideas
    ]
    assert all(str(timezone.localdate()) in told_text(received) for received in handoffs("produce"))
    assert card["buy"] == "A considered buy because it needs to fit their routine."
    assert card["pick_why"] == "Fit is the main buying question."
    [shown_ideas, length, *shown_questions] = card["questions"]
    assert shown_ideas == {
        "key": "plan",
        "asks": "Which idea?",
        "pick": 1,
        "choices": [
            {
                **idea,
                "shots": SHOWN_SHOTS,
                "longer_adds": "You would also see the mug still steaming at the office.",
                "facts": ["Product only", "No talking", "2 shots"],
                "sells": f"what makes {idea['title']} different",
                "different_from_video": "",
            }
            for idea in ideas
        ],
    }
    assert [question["asks"] for question in shown_questions] == [q["asks"] for q in questions]
    assert length["pick"] == 0
    assert all(question["pick"] == 1 for question in shown_questions)
    assert not {"plan_ad", "plan_product_shots", "create_person", "create_music"}.intersection(
        paid_for()
    )


def _card_shown(producer: ScriptedProducer, link: str, *after: Any, card: Any = None) -> None:
    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make an ad for {link}",
        ("read_page", {"link": link, "target_seconds": None, "why": "To start."}),
        # The card ends the producer's turn.
        turn(calls=[("show_plan_card", {**(card or CARD), "why": "The page is read."})]),
        *after,
    )


def _messages(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = api.get(f"/api/sessions/{session_id}/messages/").json()
    return got


def _the_card(api: APIClient, session_id: str) -> dict[str, Any]:
    [card] = [m["plan_card"] for m in _messages(api, session_id) if m.get("plan_card")]
    shown: dict[str, Any] = card
    return shown


def test_a_worker_resumes_an_unfinished_ideas_call_from_before_story_and_key_moment(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    with pytest.raises(WorkerStopped), the_worker_stops(pre_save, PlanCard, when=lambda _: True):
        _card_shown(producer, product_page_url)

    checkpoint = ToolCall.objects.get(tool="show_plan_card")
    assert not checkpoint.finished and not PlanCard.objects.filter(tool_call=checkpoint).exists()
    for idea in checkpoint.arguments["ideas"]:
        for box in STORY_BOXES:
            del idea[box]
        del idea["story"]
        del idea["key_moment"]
        del idea["who_in_it"]
        del idea["sells"]
        for shot in idea["shots"]:
            del shot["starts_from_photo"]
            del shot["no_photo_because"]
    checkpoint.form_version = 0
    checkpoint.save(update_fields=["arguments", "form_version"])
    the_producer_died(session_id)
    producer.fake_model.answer_unscripted("produce", lambda _: turn())

    restart_dead_producers()

    checkpoint.refresh_from_db()
    assert checkpoint.finished and checkpoint.answer == "made"
    saved = PlanCard.objects.get(tool_call=checkpoint)
    assert _the_card(api, session_id)["id"] == saved.pk
    assert all(
        not {*STORY_BOXES, "story", "key_moment", "who_in_it", "sells"} & idea.keys()
        for idea in saved.card["questions"][0]["choices"]
    )
    assert all(
        not {"starts_from_photo", "no_photo_because"} & shot.keys()
        for idea in saved.card["questions"][0]["choices"]
        for shot in idea["shots"]
    )
    [shown_ideas, *_] = _the_card(api, session_id)["questions"]
    for shown, idea in zip(shown_ideas["choices"], IDEAS, strict=True):
        assert shown["facts"] == ["No talking", "2 shots"]
        assert shown["sells"] == idea["built_on"]
    producer.fake_model.respond("produce", turn(says="I'll plan the chosen idea."))
    assert _answer(api, session_id, saved.pk, use_picks=True).status_code == 201


def test_a_worker_resumes_a_card_saved_before_new_private_idea_boxes_were_required(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    with (
        pytest.raises(WorkerStopped),
        the_worker_stops(
            post_save,
            Message,
            when=lambda message: message.plan_card_id is not None,
            after_commit=True,
        ),
    ):
        _card_shown(producer, product_page_url)

    checkpoint = ToolCall.objects.get(tool="show_plan_card")
    saved = PlanCard.objects.get(tool_call=checkpoint)
    assert not checkpoint.finished and _the_card(api, session_id)["id"] == saved.pk
    for idea in checkpoint.arguments["ideas"]:
        del idea["spoken_lines"]
        del idea["story"]
    checkpoint.result = ""
    checkpoint.save(update_fields=["arguments", "result"])
    saved.card.pop("whole_ad")
    for idea in saved.card["questions"][0]["choices"]:
        del idea["spoken_lines"]
        del idea["story"]
    saved.save(update_fields=["card"])

    the_producer_died(session_id)
    producer.fake_model.answer_unscripted("produce", lambda _: turn())
    restart_dead_producers()

    checkpoint.refresh_from_db()
    assert checkpoint.finished and checkpoint.answer == "made"
    assert checkpoint.result.startswith("The Ideas card is shown.")
    assert _the_card(api, session_id)["id"] == saved.pk
    assert PlanCard.objects.filter(session_id=session_id).count() == 1


def test_a_restarted_card_call_keeps_the_fix_answer_without_showing_the_card_again(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    with (
        pytest.raises(WorkerStopped),
        the_worker_stops(
            post_save,
            Message,
            when=lambda message: message.plan_card_id is not None,
            after_commit=True,
        ),
    ):
        _card_shown(producer, product_page_url, card={**CARD, "ideas_pick": 5})

    the_producer_died(session_id)
    producer.fake_model.answer_unscripted("produce", lambda _: turn())
    restart_dead_producers()

    [answer] = results_of("show_plan_card")
    assert answer.startswith("The Ideas card is shown. Code changed:")
    assert "the ideas' pick was 5, so idea 1 is the pick" in answer
    assert len(recorded(api, session_id, kind="plan_card_adjusted")) == 1
    assert _the_card(api, session_id)["questions"][0]["pick"] == 0


def _kinds(*names: str) -> list[str]:
    return [w["kind"] for w in warnings_for_ad(Job.objects.get()) if w.get("kind") in names]


def _write_plan(**changes: Any) -> tuple[str, dict[str, Any]]:
    from .test_write_plan import free_plan_from

    return "write_plan", free_plan_from(checked_plan(**changes))


def test_a_question_or_planning_while_the_card_is_open_leaves_it_open(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.told(
        "What's the difference between the first two?",
        "The first is about heat, the second about fitting the cup holder.",
    )

    assert chat(api, session_id)[-1] == (
        "agent",
        "The first is about heat, the second about fitting the cup holder.",
    )
    assert _the_card(api, session_id)["state"] == "open"
    assert Job.objects.get().model_calls.filter(purpose="plan_ad").count() == 0

    producer.told("What is happening?", _write_plan(), "The plan is ready.")

    assert results_of("write_plan")[0].startswith("Saved 3 scenes")
    assert _the_card(api, session_id)["state"] == "open"


def _assert_card_shown_without_changes(answer: str) -> None:
    # The tool can append advice after the card confirmation.
    assert answer.partition("\n\n")[0] == "The Ideas card is shown."
    assert "Code changed:" not in answer


def _first_idea(**changes: Any) -> list[dict[str, Any]]:
    return [{**IDEAS[0], **changes}, *IDEAS[1:]]


def test_the_card_names_the_three_fixes_and_shows_the_fixed_idea(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(
        producer,
        product_page_url,
        card={
            **CARD,
            "ideas": _first_idea(title=" "),
            "ideas_pick": 5,
            "questions": [
                {"asks": "Which colour?", "choices": ["Red"], "pick": 1, "product_options": None}
            ],
        },
    )

    [answer] = results_of("show_plan_card")
    assert answer.startswith("The Ideas card is shown. Code changed:")
    assert "idea 1 shows without its blank title" in answer
    assert "the ideas' pick was 5, so idea 1 is the pick" in answer
    assert "question 1 had one choice, 'Red', so it is decided, not asked" in answer
    shown = _the_card(api, session_id)["questions"]
    assert shown[0]["choices"][0]["title"] == "Idea 1"
    assert shown[0]["pick"] == 0
    assert all(question["asks"] != "Which colour?" for question in shown)
    assert len(recorded(api, session_id, kind="plan_card_adjusted")) == 1
    assert "Code changed" not in str(_messages(api, session_id))


def test_the_card_refuses_a_negative_shot_and_the_owner_can_approve_a_short_positive_shot(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    shot = {**shots_for(15)[0], "shows": "Steam rises from the mug.", "seconds": -8}
    revised = {**CARD, "ideas": _first_idea(shots=[{**shot, "seconds": 0.25}])}
    _card_shown(
        producer,
        product_page_url,
        turn(calls=[("show_plan_card", revised)]),
        card={**CARD, "ideas": _first_idea(shots=[shot])},
    )

    refused, shown = results_of("show_plan_card")
    assert refused.startswith("Refused:") and "ideas.0.shots.0.seconds" in refused
    _assert_card_shown_without_changes(shown)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, card_id, ideas=[0]).status_code == 201
    assert _chosen()["idea"]["shots"][0]["seconds"] == 0.25
    duration = Job.objects.get(session_id=session_id).target_seconds
    assert duration is not None and duration > 0


def _chosen() -> dict[str, Any]:
    chosen = Job.objects.get().chosen_plan
    assert chosen is not None
    kept: dict[str, Any] = chosen
    return kept


def _answer(api: APIClient, session_id: str, card: int, **sent: Any) -> Any:
    return api.post(f"/api/sessions/{session_id}/plan-cards/{card}/answer/", sent, format="json")


def test_do_all_three_creates_a_separate_numbered_ad_per_idea(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    ideas = [
        an_idea("The morning commute", seconds=15),
        an_idea("The first sip", seconds=30),
        an_idea("A gift for a friend"),
    ]
    card = {
        **CARD,
        "ideas": [
            _card_idea(ideas[0]),
            _card_idea(ideas[1]),
            {
                **_card_idea(ideas[2]),
                "face_on_screen": "people_without_face",
                "who_is_on_screen": "A hand wraps the mug.",
            },
        ],
        "questions": [
            {"asks": "Show a hand?", "choices": ["Yes", "No"], "pick": 2, "product_options": None}
        ],
    }
    _card_shown(producer, product_page_url, card=card)
    draft = Job.objects.get(session_id=session_id)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond("produce", turn(says="I'll make all three."))

    answered = _answer(
        api, session_id, card_id, ideas=[0, 1, 2], choices={"length": 2, "question_1": 0}
    )

    assert answered.status_code == 201, answered.json()
    saved = list(Job.objects.filter(session_id=session_id).order_by("number"))
    assert [ad.number for ad in saved] == [1, 2, 3]
    assert saved[0].pk == draft.pk
    assert {ad.product_id for ad in saved} == {draft.product_id}
    assert [ad.target_seconds for ad in saved] == [30, 30, 30]
    assert [ad.chosen_plan["idea"]["title"] for ad in saved if ad.chosen_plan] == [
        idea["title"] for idea in ideas
    ]
    assert all(ad.chosen_plan and ad.chosen_plan["question_1"] == "Yes" for ad in saved)
    assert _the_card(api, session_id)["answer"]["plan"] == [0, 1, 2]
    given = str(given_to_the_producer(3))
    for number, idea in enumerate(ideas, start=1):
        assert f"Ad {number}: “{idea['title']}”" in given
    told = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert told.endswith(f"{PICK_TAIL}\n{PEOPLE_BEFORE_PLAN}")
    # A card takes one answer: a second one changes nothing.
    assert _answer(api, session_id, card_id, ideas=[0, 1, 2]).status_code == 409
    assert _answer(api, session_id, card_id, choices={"plan": 1}).status_code == 409
    assert Job.objects.filter(session_id=session_id).count() == 3
    kept = Job.objects.filter(session_id=session_id).order_by("number")
    assert [ad.chosen_plan["idea"]["title"] for ad in kept if ad.chosen_plan] == [
        idea["title"] for idea in ideas
    ]


@pytest.mark.parametrize("picks", [[2], [2, 0]])
def test_an_ideas_list_keeps_only_the_picked_ideas_in_card_order(
    picks: list[int],
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    invalid_answers: tuple[dict[str, object], ...] = (
        {"ideas": []},
        {"ideas": [0, 0]},
        {"ideas": [3]},
        {"ideas": [1], "use_picks": True},
        {"choices": {}, "idea": "   "},
    )
    for invalid in invalid_answers:
        assert _answer(api, session_id, card_id, **invalid).status_code == 400
        assert _the_card(api, session_id)["state"] == "open"
        assert Job.objects.filter(session_id=session_id, chosen_plan__isnull=True).count() == 1
    producer.fake_model.respond("produce", turn(says="On it."))

    assert _answer(api, session_id, card_id, ideas=picks).status_code == 201

    ads = list(Job.objects.filter(session_id=session_id).order_by("number"))
    assert [ad.number for ad in ads] == list(range(1, len(picks) + 1))
    assert [ad.chosen_plan["idea"]["title"] for ad in ads if ad.chosen_plan] == [
        IDEAS[index]["title"] for index in sorted(picks)
    ]


def test_a_later_own_idea_is_numbered_without_replacing_the_first_choice(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    assert (
        _answer(api, session_id, _the_card(api, session_id)["id"], use_picks=True).status_code
        == 201
    )
    producer.told("Show me another set of ideas.", turn(calls=[("show_plan_card", CARD)]))
    newer = [
        message["plan_card"] for message in _messages(api, session_id) if message.get("plan_card")
    ][-1]
    producer.fake_model.respond("produce", turn(says="I can make that as ad 2."))

    reply = _answer(api, session_id, newer["id"], choices={}, idea="Open on a train platform.")

    assert reply.status_code == 201, reply.json()
    assert reply.json()["session"]["name"] == f"Make an ad for {product_page_url} · Hot all morning"
    assert reply.json()["message"]["plan_card_answer"]["ads"] == [2]
    one, two = Job.objects.filter(session_id=session_id).order_by("number")
    assert one.chosen_plan and one.chosen_plan["idea"]["title"] == IDEAS[0]["title"]
    assert two.chosen_plan and two.chosen_plan["owner_idea"] == "Open on a train platform."


def test_a_card_shown_while_an_ad_is_being_made_stays_open_and_starts_its_ads(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    """Whether a card fits while ads are being made is the Producer's call: it is told that a
    card's go starts new ads and never changes an ad being made."""
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, _the_card(api, session_id)["id"], use_picks=True)
    first = Job.objects.get(session_id=session_id)
    first.produced.create(kind=ProducedItem.Kind.MUSIC, file="music.mp3", version=1)

    producer.told("Show me more ideas for a second ad.", turn(calls=[("show_plan_card", CARD)]))

    assert [card["state"] for card in _cards(api, session_id)] == ["answered", "open"]
    newest = _cards(api, session_id)[-1]["id"]
    producer.fake_model.respond("produce", turn(says="Starting ad 2."))
    assert _answer(api, session_id, newest, ideas=[2], choices={}).status_code == 201
    ads = Job.objects.filter(session_id=session_id).order_by("number")
    assert [ad.number for ad in ads] == [1, 2]
    assert ads[1].chosen_plan is not None
    assert ads[1].chosen_plan["idea"]["title"] == IDEAS[2]["title"]


@pytest.mark.parametrize("direction", [None, an_idea("First train", seconds=15)])
def test_typed_go_on_a_later_open_card_creates_another_ad(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    direction: dict[str, Any] | None,
) -> None:
    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    initial = _answer(api, session_id, _the_card(api, session_id)["id"], use_picks=True)
    assert initial.status_code == 201
    first = Job.objects.get(session_id=session_id)
    before = first.chosen_plan
    producer.told("Show more ideas.", turn(calls=[("show_plan_card", CARD)]))
    card_id = PlanCard.objects.filter(session_id=session_id).latest("pk").pk
    choice = {"idea": direction, "idea_number": None, "option_named": ""}
    words = "Open on a train platform." if direction else "Go"

    producer.told(
        words,
        ("take_owners_idea", {**choice, "ad": 1}),
        "I have the idea.",
    )

    first.refresh_from_db()
    assert first.chosen_plan == before
    second = Job.objects.get(session_id=session_id, number=2)
    assert second.product_id == first.product_id
    # The Ideas card saved the idea's length, worked out from its shots.
    assert second.chosen_plan and second.chosen_plan["idea"] == (
        direction or {**IDEAS[0], "seconds": 15}
    )
    if direction:
        assert second.chosen_plan["owner_idea"] == words
    [receipt] = [m for m in _messages(api, session_id) if m["answers_plan_card"] == card_id]
    assert receipt["plan_card_answer"]["ads"] == [2]
    accepted = second.tool_calls.get(tool="take_owners_idea", arguments__ad=1)
    assert accepted.answer == "made"
    assert accepted.result.startswith(
        "Code changed: Ad 1 already has work, so the card starts a fresh ad: ad 2."
    )


@pytest.mark.parametrize(
    ("sent", "title", "card_seconds", "says", "planned_seconds", "plan_says"),
    [
        (
            {"use_picks": True},
            "Hot all morning",
            15,
            "Use the agent's picks.\nWhich idea? “Hot all morning” (Product in use, 15 s)",
            18,
            "The ad runs 18 seconds, including the end card.",
        ),
        (
            {"choices": {"plan": 2, "length": 0}},
            "Ten-year guarantee",
            30,
            "Which idea? “Ten-year guarantee” (Comparison, 30 s)"
            "\nHow long should the ad be? The length the idea needs",
            18,
            "The ad runs 18 seconds, including the end card.",
        ),
        (
            {"choices": {"plan": 2, "length": 1}},
            "Ten-year guarantee",
            15,
            "Which idea? “Ten-year guarantee” (Comparison, 15 s)"
            "\nHow long should the ad be? 15 seconds",
            15,
            "",
        ),
    ],
    ids=["the agent's picks", "the length the idea needs", "the owner taps 15 seconds"],
)
def test_a_card_answer_plans_at_the_chosen_ideas_length(
    sent: dict[str, Any],
    title: str,
    card_seconds: int,
    says: str,
    planned_seconds: int,
    plan_says: str,
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    producer.fake_model.respond(product_look.PURPOSE, {**LOOK_WRITTEN, "longest_side_mm": 100})
    ideas = [*IDEAS[:2], _card_idea(an_idea("Ten-year guarantee", seconds=30, kind="Comparison"))]
    card = {
        **CARD,
        "ideas": [
            {
                **idea,
                "shots": [
                    {
                        **idea["shots"][0],
                        "starts_from_photo": "1",
                        "no_photo_because": "",
                        "line_on_screen": "“Still hot?” on a note",
                        "must_be_seen": "the mug, the clock",
                    },
                    *idea["shots"][1:],
                ],
            }
            for idea in ideas
        ],
    }
    _card_shown(producer, product_page_url, card=card)
    shown_card = _the_card(api, session_id)
    card_id = shown_card["id"]
    assert all(idea["shots"] == SHOWN_SHOTS for idea in shown_card["questions"][0]["choices"])
    # The plan's three 5-second scenes and the end card run 18 seconds.
    producer.fake_model.respond(
        "produce", turn(calls=[_write_plan()]), turn(says="Here's the plan.")
    )

    answered = _answer(api, session_id, card_id, **sent)

    assert answered.status_code == 201, answered.json()
    assert answered.json()["message"]["text"] == says
    assert (
        "agent",
        f"I'll make “{title}”, about {card_seconds} seconds.\nOpens on {title}.",
    ) in chat(api, session_id)
    job = Job.objects.get()
    assert job.product.longest_side_mm == 100
    assert not ModelCall.objects.filter(purpose=listing_size.PURPOSE).exists()
    assert _chosen()["idea"]["title"] == title
    assert _chosen()["idea"]["why"]
    assert job.target_seconds == planned_seconds
    assert job.scenes.count() == 3
    shown = _the_card(api, session_id)
    assert shown["state"] == "answered"
    # The producer reads the whole chosen plan with the owner's answer.
    told = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    pictures = plan_card.IDEA_PHOTOS.format(
        shots="shot 1: picture 1. shot 2: none (No picture shows rising steam)."
    )
    assert told.index(plan_card.BEFORE_PLAN) < told.index(pictures) < told.index(LIST_HEADING)
    assert told.endswith(PICK_TAIL)
    assert f"built on: What makes {title} different." in told
    for idea in card["ideas"]:
        assert (idea["story"] in told) == (idea["title"] == title)
    assert STORY_BOXES["sentence"] in told and STORY_BOXES["change"] in told
    assert "“Still hot?” on a note" in told and "the mug, the clock" in told
    assert told.count(plan_card.SHOOTING_NOTE_SHORT) == 1
    assert f"{card_seconds} seconds" in told
    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 3 scenes")
    assert (plan_says in saved) if plan_says else ("The ad runs" not in saved)


@pytest.mark.parametrize(
    ("words", "idea_number", "seconds", "length_answer", "planned"),
    [
        ("Go with the second idea.", 2, 30, None, 18),
        ("Make it 30", 1, 30, 2, 30),
        ("Make idea 2 and make it 30", 2, 30, 2, 30),
        ("Make it 45 seconds.", 1, 45, None, 45),
        ("Make it 20.", 1, 20, None, 20),
    ],
)
def test_a_typed_go_uses_the_ideas_length_unless_the_owner_changes_it(
    words: str,
    idea_number: int,
    seconds: int,
    length_answer: int | None,
    planned: int,
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(
        producer,
        product_page_url,
        card={**CARD, "ideas": [IDEAS[0], at_length(IDEAS[1], 30), IDEAS[2]]},
    )
    producer.told(
        words,
        ("take_owners_idea", {"idea": None, "idea_number": idea_number, "option_named": ""}),
        _write_plan(),
        "Planned.",
    )

    title = IDEAS[idea_number - 1]["title"]
    card = _the_card(api, session_id)
    assert card["state"] == "answered"
    assert card["answer"].get("length") == length_answer
    assert ("agent", f"I'll make “{title}”, about {seconds} seconds.\nOpens on {title}.") in chat(
        api, session_id
    )
    # A length the owner typed stays; otherwise the 18-second plan keeps its own length.
    job = Job.objects.get()
    assert job.target_seconds == planned
    assert job.chosen_plan is not None
    assert job.chosen_plan["length_by_owner"] is (planned != 18)
    idea = IDEAS[idea_number - 1]
    [go] = results_of("take_owners_idea")
    assert plan_card.BEFORE_PLAN in go
    assert go.endswith(PICK_TAIL)
    assert CARD["special"] in go
    assert f"{idea['special_shot']} Keep that shot in the plan." in go
    for shot in idea["shots"]:
        assert f"{shot['shows']} (product: {shot['product_where']})" in go
        assert shot["differs_from_before"] not in go
    assert CARD["buyers"] not in go and CARD["buy_reasons"] not in go
    assert all(each["reason_seen"] not in go for each in IDEAS)
    assert all(each["special_shot"] not in go for each in IDEAS if each is not idea)


@pytest.mark.parametrize(
    ("ideas", "people"),
    [
        ([{"face_on_screen": "face_in_view"}], True),
        ([{"face_on_screen": "people_without_face"}], True),
        ([{}], True),
        ([{"face_on_screen": "no_one"}], False),
        ([{"face_on_screen": "no_one"}, {"face_on_screen": "face_in_view"}], True),
        ([None], True),
    ],
    ids=["face", "no face", "unspecified", "product only", "mixed ads", "no saved idea"],
)
def test_plan_guidance_covers_people_when_a_chosen_idea_may_show_them(
    ideas: list[dict[str, Any] | None], people: bool
) -> None:
    parts = [
        plan_card.BEFORE_PLAN,
        REAL_PICTURE_ORDER,
        REAL_PICTURE_FACTS,
        LAST_RESORT_FACT,
        plan_card.CLOSEST_PHOTO_SHOT,
        plan_card.PICK_PICTURES_NOTE,
        plan_card.SHOOTING_NOTE,
    ]
    if people:
        parts.append(PEOPLE_BEFORE_PLAN)

    assert plan_card._plan_guidance(None, ideas).splitlines() == parts


def test_a_saved_card_replays_the_photo_guidance_it_already_sent() -> None:
    old_photo_guidance = (
        f"{picture_rules.ONE_PHOTO_FACT} So plan each product shot around one real picture's "
        "side: the shot's camera sees the product from a side a picture above shows (its Side), "
        "in the same state (worn, held, standing, lying), and that picture's number goes in the "
        "shot's photo_this_way. Pick the picture that shows the most of what the shot's camera "
        "will see. When no picture shows the side a shot needs, turning the camera or changing "
        "the action to a side a picture shows keeps the product right."
    )
    question = {
        "key": "plan",
        "asks": "Which idea?",
        "choices": [an_idea("The commute"), an_idea("The first sip")],
        "pick": 0,
    }
    card = PlanCard(
        card={**CARD, "questions": [question]},
        answer={"plan": 0, "producer_plan_guidance": old_photo_guidance},
    )

    assert plan_card.for_producer(card).partition("\n\n")[2] == old_photo_guidance


@pytest.mark.django_db()
@pytest.mark.parametrize("sides", ["", "A front view and the outside of the handle."])
def test_a_card_keeps_the_product_description_from_when_the_owner_answered(sides: str) -> None:
    session = Session.objects.create()
    product = Product.objects.create(
        session=session,
        page_html_key="page.html",
        product_look_parts=(
            product_look.NO_PARTS.model_copy(update={"sides": sides}).model_dump() if sides else {}
        ),
    )
    product.photos.create(position=1, file="front.png")
    plan_question = {
        "key": "plan",
        "asks": "Which idea?",
        "choices": [an_idea("The commute"), an_idea("The first sip")],
        "pick": 0,
    }
    card = PlanCard.objects.create(session=session, card={**CARD, "questions": [plan_question]})

    plan_card.answer(card, {"plan": 0})

    card.refresh_from_db()
    first = plan_card.for_producer(card)
    leading, _, guidance = first.partition("\n\n")
    expected = plan_card.BEFORE_PLAN
    if sides:
        expected += " " + plan_card.PRODUCT_PHOTO_SIDES.format(
            label="Sides the photos show", sides=sides
        )
    assert guidance.splitlines() == [
        expected,
        REAL_PICTURE_ORDER,
        REAL_PICTURE_FACTS,
        LAST_RESORT_FACT,
        plan_card.CLOSEST_PHOTO_SHOT,
        plan_card.PICK_PICTURES_NOTE,
        plan_card.SHOOTING_NOTE,
        PEOPLE_BEFORE_PLAN,
    ]
    assert plan_card.answer_shown(card) == {"plan": 0}

    new_sides = "A view from the back."
    product.product_look_parts = product_look.NO_PARTS.model_copy(
        update={"sides": new_sides}
    ).model_dump()
    product.save(update_fields=["product_look_parts"])
    assert plan_card.for_producer(card) == first
    assert plan_card.for_producer(PlanCard(card=card.card, answer={"plan": 0})) == leading

    tool = plan_card.TakeOwnersIdea(idea=None, idea_number=2, option_named="")
    latest = session.messages.last()
    assert latest is not None
    call = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool=tool.name,
        call_id="keep-second-idea",
        arguments=tool.model_dump(),
        read_up_to=latest.seq,
    )
    result = tool.run(call)

    assert new_sides in result
    assert result.endswith(f"{PICK_TAIL}\n{PEOPLE_BEFORE_PLAN}")
    card.refresh_from_db()
    assert plan_card.for_producer(card) == first


@pytest.mark.parametrize(
    ("words", "length", "targets"),
    [
        ("Make the first two ideas.", None, [15, 30]),
        ("Make the first two ideas and make it 30.", 2, [30, 30]),
    ],
)
def test_a_typed_go_can_keep_more_than_one_ideas_ideal_duration(
    words: str,
    length: int | None,
    targets: list[int],
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(
        producer,
        product_page_url,
        card={**CARD, "ideas": [IDEAS[0], at_length(IDEAS[1], 30), IDEAS[2]]},
    )
    producer.told(
        words,
        (
            "take_owners_idea",
            {"idea": None, "idea_number": None, "idea_numbers": [1, 2], "option_named": ""},
        ),
        "Planning them now.",
    )

    saved = _the_card(api, session_id)["answer"]
    assert saved["plan"] == [0, 1]
    assert saved["ads"] == [1, 2]
    assert saved.get("length") == length
    assert (
        list(
            Job.objects.filter(session_id=session_id)
            .order_by("number")
            .values_list("target_seconds", flat=True)
        )
        == targets
    )
    for number, seconds in enumerate(targets, start=1):
        title = IDEAS[number - 1]["title"]
        said = f"Ad {number}: I'll make “{title}”, about {seconds} seconds.\nOpens on {title}."
        assert ("agent", said) in chat(api, session_id)
    [taken] = results_of("take_owners_idea")
    assert all(f"Ad {i}:" in taken for i in (1, 2))
    # Only the 15-second idea grew, so only it carries what 30 seconds adds.
    assert taken.count(plan_card.LONGER_NOTE) == (1 if length is not None else 0)


@pytest.mark.parametrize(
    ("words", "answers", "picked"),
    [("go", [], 1), ("Go, and add our logo", [{"question": 1, "choice": 1}], 0)],
)
def test_a_typed_go_keeps_question_picks_or_the_owners_overrides(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    words: str,
    answers: list[dict[str, int]],
    picked: int,
) -> None:
    question = {
        "asks": "Add a logo?",
        "choices": ["Yes", "No"],
        "pick": 2,
        "product_options": None,
    }
    _card_shown(producer, product_page_url, card={**CARD, "questions": [question]})
    producer.told(
        words,
        (
            "take_owners_idea",
            {"idea": None, "idea_number": None, "option_named": "", "question_answers": answers},
        ),
        _write_plan(),
        "Planned.",
    )

    card = _the_card(api, session_id)
    assert card["state"] == "answered"
    assert card["answer"] == {"plan": 0, "question_1": picked}
    answer_text = ("Yes", "No")[picked]
    assert _chosen()["question_1"] == answer_text
    assert api.get(f"/api/sessions/{session_id}/").json()["name"] == (
        f"Make an ad for {product_page_url} · Hot all morning"
    )
    chat_rows = _messages(api, session_id)
    [ack] = [row for row in chat_rows if row["answers_plan_card"] == card["id"]]
    assert ack["role"] == "agent"
    polled = api.get(f"/api/sessions/{session_id}/messages/", {"after": ack["seq"] - 1}).json()[0]
    assert polled["plan_card_answer"] == card["answer"]
    assert [(role, words) for role, words in chat(api, session_id) if role == "user"] == [
        ("user", f"Make an ad for {product_page_url}"),
        ("user", words),
    ]
    assert Job.objects.get().scenes.count() == 3
    assert any(
        f"Add a logo? {answer_text}" in str(told["conversation"]) for told in handoffs("produce")
    )
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()


@pytest.mark.parametrize("named_ad", [None, 2])
def test_the_typed_go_uses_the_named_ad_or_lowest_empty_ad(
    producer: ScriptedProducer, product_page_url: str, session_id: str, named_ad: int | None
) -> None:
    _card_shown(producer, product_page_url)
    session = Session.objects.get(pk=session_id)
    first = session.jobs.get(number=1)
    second = Job.start(session)

    producer.told(
        "Make the second idea.",
        ("take_owners_idea", {"idea": None, "idea_number": 2, "option_named": "", "ad": named_ad}),
        "The ad has its idea.",
    )

    [kept] = results_of("take_owners_idea")
    assert "I kept" in kept
    if named_ad is None:
        assert kept.startswith("Code changed: Several fresh ads were empty, so ad 1 was used.")
    first.refresh_from_db()
    second.refresh_from_db()
    used, unused = (second, first) if named_ad else (first, second)
    assert not unused.chosen_plan
    assert used.chosen_plan and used.chosen_plan["idea"]["title"] == "Fits the cup holder"


@pytest.mark.parametrize("existing_draft", [False, True])
def test_a_named_ad_with_work_keeps_its_plan_and_the_go_names_the_fresh_ad(
    producer: ScriptedProducer, product_page_url: str, session_id: str, existing_draft: bool
) -> None:
    _card_shown(producer, product_page_url)
    session = Session.objects.get(pk=session_id)
    first = session.jobs.get(number=1)
    first.chosen_plan = {"idea": IDEAS[0]}
    first.save(update_fields=["chosen_plan"])
    if existing_draft:
        Job.start(session)

    producer.told(
        "Make the second idea.",
        ("take_owners_idea", {"idea": None, "idea_number": 2, "option_named": "", "ad": 1}),
        "The ad has its idea.",
    )

    [kept] = results_of("take_owners_idea")
    assert kept.startswith(
        "Code changed: Ad 1 already has work, so the card starts a fresh ad: ad 2."
    )
    first.refresh_from_db()
    second = session.jobs.get(number=2)
    assert first.chosen_plan == {"idea": IDEAS[0]}
    assert second.chosen_plan and second.chosen_plan["idea"]["title"] == "Fits the cup holder"


@pytest.mark.parametrize(("numbers", "expected"), [([3, 3, 1], [2, 0]), ([], 0)])
def test_a_typed_go_drops_repeated_ideas_or_uses_the_pick_for_an_empty_list(
    producer: ScriptedProducer,
    product_page_url: str,
    session_id: str,
    numbers: list[int],
    expected: list[int] | int,
) -> None:
    _card_shown(producer, product_page_url)
    producer.told(
        "Make the ideas I picked.",
        (
            "take_owners_idea",
            {"idea": None, "idea_number": None, "idea_numbers": numbers, "option_named": ""},
        ),
        "On it.",
    )

    [kept] = results_of("take_owners_idea")
    assert "I kept" in kept
    saved = PlanCard.objects.get(session_id=session_id)
    assert saved.answer and saved.answer["plan"] == expected
    if numbers:
        assert kept.startswith("Code changed: idea 3 was named twice, so it is made once.")
        assert saved.session.jobs.count() == 2


def test_a_typed_idea_can_keep_the_owners_whole_long_message(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url)
    words = "Make an ad with this story: " + " ".join(["The mug stays warm on the train."] * 70)
    producer.told(
        words,
        ("take_owners_idea", {"idea": OWNER_IDEA, "idea_number": None, "option_named": ""}),
        "On it.",
    )

    assert len(words) > 2000
    assert _chosen()["owner_idea"] == words


def test_a_typed_go_still_refuses_two_answers_to_the_same_question(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    _card_shown(
        producer,
        product_page_url,
        card={
            **CARD,
            "questions": [
                {"asks": "Music?", "choices": ["Yes", "No"], "pick": 1, "product_options": None}
            ],
        },
    )
    producer.told(
        "Yes and no.",
        (
            "take_owners_idea",
            {
                "idea": None,
                "idea_number": None,
                "option_named": "",
                "question_answers": [{"question": 1, "choice": 1}, {"question": 1, "choice": 2}],
            },
        ),
        "Which answer?",
    )
    assert "question 1 was answered twice." in results_of("take_owners_idea")[0]


def test_replacing_a_card_waits_for_an_answer_that_arrived_during_the_model_turn(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]

    def answered_while_thinking() -> None:
        assert _answer(api, session_id, card_id, use_picks=True).status_code == 201

    producer.told(
        "Could you change the third idea?",
        meanwhile(answered_while_thinking, turn(calls=[("show_plan_card", CARD)])),
        "I saw your answer.",
    )

    # The answer stops the turn before its card is shown; the next turn reads the answer.
    assert results_of("show_plan_card")[-1] == cut.OWNER_WROTE_NOT_RUN
    assert _the_card(api, session_id)["state"] == "answered"


def test_replacing_a_card_waits_for_an_answer_that_lands_as_the_call_starts(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]

    def answered_while_thinking() -> None:
        assert _answer(api, session_id, card_id, use_picks=True).status_code == 201

    # The answer lands just after the loop looked for one before the call.
    monkeypatch.setattr(loop, "_owner_wrote_since", lambda *_: False)
    producer.told(
        "Could you change the third idea?",
        meanwhile(answered_while_thinking, turn(calls=[("show_plan_card", CARD)])),
        "I saw your answer.",
    )

    assert "answered" in results_of("show_plan_card")[-1]
    assert _the_card(api, session_id)["state"] == "answered"


def test_the_accepted_idea_comes_from_the_owner_message_the_producer_saw(
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _card_shown(producer, product_page_url)
    # The later message lands just after the loop looked for one before the call.
    monkeypatch.setattr(loop, "_owner_wrote_since", lambda *_: False)
    direction = an_idea("Commute", kind="Daily routine")

    def later_message() -> None:
        messages.add(Session.objects.get(pk=session_id), role=Message.Role.USER, text="Thanks")

    producer.told(
        "Go with a scene on a train platform.",
        meanwhile(
            later_message,
            turn(
                calls=[
                    (
                        "take_owners_idea",
                        {"idea": direction, "idea_number": None, "option_named": ""},
                    )
                ]
            ),
        ),
        "Got it.",
    )

    assert _the_card(api, session_id)["answer"]["idea"] == "Go with a scene on a train platform."


def _cards(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    return [m["plan_card"] for m in _messages(api, session_id) if m.get("plan_card")]


def test_a_changed_plan_replaces_the_card_and_only_the_newest_takes_an_answer(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    longer = {**CARD, "ideas": [at_length(idea, 30) for idea in IDEAS]}
    producer.told(
        "Make them 30 seconds",
        turn(calls=[("show_plan_card", {**longer, "why": "They want 30 seconds."})]),
    )

    old, new = _cards(api, session_id)
    assert old["state"] == "replaced"
    assert new["state"] == "open"
    assert [plan["seconds"] for plan in new["questions"][0]["choices"]] == [30, 30, 30]

    stale = _answer(api, session_id, old["id"], use_picks=True)

    assert stale.status_code == 409
    assert chat(api, session_id)[-1] == (
        "notice",
        "That card was replaced. Please answer the newest one.",
    )
    assert _kinds("plan_card_replaced") == ["plan_card_replaced"]
    assert Job.objects.get().chosen_plan is None

    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, new["id"], use_picks=True).status_code == 201
    assert Job.objects.get().target_seconds == 30


OWNER_IDEA = an_idea("Morning commute", seconds=25, kind="Slice of life")


def test_an_idea_typed_on_the_card_is_used_for_the_ad(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond(
        "produce",
        turn(
            calls=[
                ("take_owners_idea", {"idea": OWNER_IDEA, "idea_number": None, "option_named": ""})
            ]
        ),
        turn(calls=[_write_plan()]),
        turn(says="Here's the plan."),
    )

    answered = _answer(
        api,
        session_id,
        card_id,
        choices={"length": 2},
        idea="Someone drinking it on the morning train",
    )

    assert answered.status_code == 201, answered.json()
    assert answered.json()["message"]["text"] == (
        "Which idea? My own idea: Someone drinking it on the morning train"
        "\nHow long should the ad be? 30 seconds"
    )
    assert _chosen()["owner_idea"] == "Someone drinking it on the morning train"
    assert _chosen()["idea"] == {**OWNER_IDEA, "seconds": 30}
    assert api.get(f"/api/sessions/{session_id}/").json()["name"] == (
        f"Make an ad for {product_page_url} · Morning commute"
    )
    assert Job.objects.get().target_seconds == 30
    assert ("agent", "I'll make “Morning commute”, about 30 seconds.") in chat(api, session_id)
    assert Job.objects.get().scenes.count() == 3
    assert "Someone drinking it on the morning train" in str(given_to_the_producer(3))
    [taken] = results_of("take_owners_idea")
    assert (
        taken.index(plan_card.BEFORE_PLAN)
        < taken.index(LIST_HEADING)
        < taken.index(REAL_PICTURE_ORDER)
        < taken.index(plan_card.CLOSEST_PHOTO_SHOT)
    )


def test_an_idea_that_cant_be_made_gets_a_reason_and_a_new_card(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond(
        "produce",
        turn(
            says="I can't make a step-by-step demo yet, so here are 3 plans that can.",
            calls=[("show_plan_card", {**CARD, "why": "The demo can't be made."})],
        ),
    )

    _answer(api, session_id, card_id, choices={}, idea="Show someone using it step by step")

    old, new = _cards(api, session_id)
    assert old["state"] == "answered"
    assert new["state"] == "open"
    assert _chosen()["owner_idea"] == "Show someone using it step by step"
    assert not Job.objects.get().model_calls.filter(purpose="plan_ad").exists()


# A page selling two stones (#780): the picker names the options and labels each photo with
# the one it shows. I8 shows jade, I101 rose quartz, I102 both stones together.
def _with_options(options: list[str]) -> dict[str, Any]:
    pictures = [
        {**label("I8", 1, "side", "front", "The jade pendant from the front."), "option": "Jade"},
        {
            **label("I101", 2, "side", "back", "The rose quartz pendant from the back."),
            "option": "Rose quartz",
        },
        {**label("I102", 3, "side", "none", "Both pendants side by side."), "option": "all"},
    ]
    return {
        **shampoo_picked({"gallery_images": [8, 101, 102], "options": options}),
        "pictures": pictures,
    }


def _option_card(
    option: dict[str, Any] | None, named: str = "", *, one_agent: bool = True
) -> dict[str, Any]:
    card = {**CARD, "questions": [option] if option else [], "option_named": named}
    if not one_agent:
        card["ideas"] = [
            {
                key: value
                for key, value in idea.items()
                if key not in {"who_is_on_screen", "spoken_lines", "feeling"}
            }
            for idea in card["ideas"]
        ]
    return card


WHICH_STONE = {
    "asks": "Which stone?",
    "choices": ["Jade", "Rose quartz", "Both stones"],
    "product_options": ["Jade", "Rose quartz", "all"],
    "pick": 1,
}


def _read_with_options(
    producer: ScriptedProducer, link: str, options: list[str], *calls: Any
) -> None:
    producer.fake_model.respond("check_page", READABLE)
    producer.fake_model.respond("pick_photos", _with_options(options))
    producer.told(
        f"Make an ad for {link}",
        ("read_page", {"link": link, "target_seconds": None, "why": "To start."}),
        *calls,
    )


def _numbers(items: list[Any]) -> list[str]:
    return [item.label for item in items]


@pytest.mark.parametrize(
    "options",
    [
        ['16" Snake Chain', '18" Snake Chain', '20" Snake Chain'],
        ['Double "quote"', "Single 'quote' ✨", r"Back\slash/Forward"],
    ],
    ids=["inch marks", "punctuation and emoji"],
)
def test_page_options_with_punctuation_keep_their_names_in_photos_and_the_plan_card(
    options: list[str],
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    firecrawl: FakeFirecrawl,
    api: APIClient,
    session_id: str,
) -> None:
    marks = marks_of(firecrawl)
    thumbnails = {100 + number: number for number in range(1, len(options) + 1)}
    for photo in marks["imgs"]:
        if photo["n"] in thumbnails:
            photo.update(shown=True, w=55, h=55)
    mark(firecrawl, marks)
    gallery = [8, *thumbnails]
    producer.fake_model.respond("check_page", READABLE)
    producer.fake_model.respond(
        "pick_photos",
        {
            **shampoo_picked({"gallery_images": gallery}),
            "options": options,
            "colours": ['"Amber"'],
            "pictures": [
                {
                    **label(
                        f"I{photo}",
                        index + 1,
                        "side",
                        "front",
                        f"Photo {photo}.",
                        colour='"amber"',
                    ),
                    "option": options[index - 1] if index else "all",
                }
                for index, photo in enumerate(gallery)
            ],
        },
    )

    def labelled(request: ModelRequest[Any]) -> dict[str, Any]:
        name = request.handoff.model_dump()["photo"].rsplit("/", 1)[-1].split(".")[0]
        # Every kept photo is labelled from its own file (#1689): the front photo I8 too.
        photo = int(name) if name.isdigit() else 8
        return {
            **LABELLED,
            "label": f"Labelled photo {photo}.",
            "colour": 1,
            "option": thumbnails.get(photo, 0),
        }

    producer.fake_model.answer_unscripted("label_photo", labelled)
    which = {
        "asks": "Which option?",
        "choices": [*options, "All versions"],
        "product_options": [*options, "all"],
        "pick": 1,
    }
    producer.told(
        f"Make an ad for {labelled_page}",
        ("read_page", {"link": labelled_page, "target_seconds": None, "why": "To start."}),
        turn(calls=[("show_plan_card", {**_option_card(which), "why": "Read."})]),
    )

    requests = producer.fake_model.asked
    labelling = [request for request in requests if request.purpose == "label_photo"]
    assert len(labelling) == len(options) + 1
    for request in labelling:
        schema = request.output.model_json_schema()["properties"]
        assert schema["option"]["enum"] == [*range(1, len(options) + 1), 0]
        assert schema["colour"]["enum"] == [1, 0]
        assert all(option in request.instructions for option in options)

    (picking,) = [request for request in requests if request.purpose == "pick_photos"]
    option_field = picking.output.model_json_schema()["$defs"]["PickedPicture"]["properties"][
        "option"
    ]
    assert option_field["type"] == "string" and "enum" not in option_field

    job = Job.objects.get()
    assert list(job.product.photos.order_by("position").values_list("option", "colour")) == [
        (option, '"amber"') for option in ["", *options]
    ]
    assert list(
        job.product.library.order_by("number").values_list("label", "option", "colour")
    ) == [
        ("Labelled photo 8.", "", '"amber"'),
        *(
            (f"Labelled photo {photo}.", option, '"amber"')
            for photo, option in zip(thumbnails, options, strict=True)
        ),
    ]
    assert _the_card(api, session_id)["questions"][2]["choices"] == [*options, "All versions"]


def test_a_page_with_two_options_asks_which_and_the_ad_is_offered_only_that_options_photos(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.db import connection
    from kombu.exceptions import OperationalError

    from jobs import library_items, library_sheets, notices, photo_people, product_edges, tasks
    from jobs.work import end_card_photo

    # The owner's click holds the ad's lock until it returns: no edge check may wait on a
    # model inside it (a real click took 5 minutes and deadlocked twice).
    checked_in_a_transaction: list[bool] = []
    from gateway.gateway import call_model as asking

    def ask(**given: Any) -> Any:
        # The check's own short transaction is the only one open.
        checked_in_a_transaction.append(len(connection.atomic_blocks) > 1)
        return asking(**given)

    monkeypatch.setattr(product_edges, "call_model", ask)
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", {**_option_card(WHICH_STONE), "why": "Read."})]),
    )

    ideas_page = ToolCall.objects.get(tool="read_page").result
    assert "The page sells these product options: Jade; Rose quartz." in ideas_page
    jade_line = next(line for line in ideas_page.splitlines() if "The jade pendant" in line)
    both_line = next(line for line in ideas_page.splitlines() if "Both pendants" in line)
    front_side = PICTURE_SIDE.format(side="front")
    assert front_side in jade_line
    assert "Kind side, alone yes. Colour amber." in both_line
    assert "side none" not in both_line.lower()
    job = Job.objects.get()
    assert job.product.product_options == ["Jade", "Rose quartz"]
    # Each photo records the option it shows; one of both stones shows no single one.
    assert sorted(job.product.library.values_list("label", "option")) == [
        ("Both pendants side by side.", ""),
        ("The jade pendant from the front.", "Jade"),
        ("The rose quartz pendant from the back.", "Rose quartz"),
    ]
    card = _the_card(api, session_id)
    asked = card["questions"][2]
    assert asked["key"] == "question_1"
    assert asked["choices"] == ["Jade", "Rose quartz", "Both stones"]
    assert asked["pick"] == 0
    # Showing the card starts the checks, so the owner's click finds them done.
    assert checked_in_a_transaction and not any(checked_in_a_transaction)
    checked_before_the_click = len(checked_in_a_transaction)
    producer.fake_model.respond("produce", turn(says="On it."))
    # Simulate a card that opened before person labels and a broker down at answer time.
    job.product.library.update(person="")
    people_calls = job.model_calls.filter(purpose=photo_people.PURPOSE)
    count_before = people_calls.count()
    queued: list[str] = []

    def queue(*, args: tuple[str], retry: bool) -> None:
        assert not retry
        assert not connection.in_atomic_block
        queued.extend(args)
        raise OperationalError("broker down")

    monkeypatch.setattr(tasks.prepare_real_pictures, "apply_async", queue)

    answered = _answer(api, session_id, card["id"], choices={"question_1": 0, "plan": 0})

    assert answered.status_code == 201, answered.json()
    assert queued == [str(job.pk)]
    assert people_calls.count() == count_before
    assert recorded(api, session_id, kind=notices.REAL_PICTURES_NOT_PREPARED.name)
    assert len(checked_in_a_transaction) == checked_before_the_click
    assert answered.json()["message"]["text"] == (
        "Which idea? “Hot all morning” (Product in use, 15 s)\nWhich stone? Jade"
    )
    job.refresh_from_db()
    assert _chosen()["product_option"] == "Jade"
    *before_answer, after_answer = handoffs("produce")
    assert all(LIST_HEADING not in told_text(handoff) for handoff in before_answer)
    before_plan, separator, guidance = told_text(after_answer).partition(LIST_HEADING)
    assert separator and plan_card.BEFORE_PLAN in before_plan
    listing, separator, after_list = guidance.partition(REAL_PICTURE_ORDER)
    assert separator
    assert listing.endswith(f"{LIST_FACT}\n{picture_rules.ONE_PHOTO_PLAN_FACT}\n")
    assert after_list.startswith(
        f"\n{REAL_PICTURE_FACTS}\n{LAST_RESORT_FACT}\n{plan_card.CLOSEST_PHOTO_SHOT}"
    )
    assert f"The jade pendant from the front. {front_side}" in listing
    assert "Both pendants side by side." in listing
    assert "rose quartz" not in listing
    # The planner's and scene agents' list, the senders' originals, the side picker's photos
    # and the end card: only jade and both stones, never rose quartz.
    offered = ["The jade pendant from the front.", "Both pendants side by side."]
    assert _numbers(library_items.originals(job)) == offered
    assert "rose quartz" not in library_items.library_text(job)
    assert "rose quartz" not in str(library_sheets.sheets_of(job))
    end_photo = end_card_photo(job)
    assert end_photo is not None and end_photo.option in ("", "Jade")


FOUR_STONES = ["Jade", "Rose quartz", "Onyx", "Opal"]


def test_before_the_card_the_producer_is_told_which_options_the_photos_show(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
) -> None:
    _read_with_options(
        producer,
        labelled_page,
        FOUR_STONES,
        turn(calls=[("show_plan_card", {**_option_card(WHICH_STONE), "why": "Read."})]),
    )

    before_the_card = told_text(handoffs("produce")[1])
    job = Job.objects.get()
    told = product_options.in_the_photos(job.product)
    assert told in before_the_card
    shown, missing = told.split("No photo shows")
    assert "Jade (library 1)" in shown and "Rose quartz (library 2)" in shown
    assert "Onyx" not in shown and "Opal" not in shown
    assert missing == " Onyx or Opal."
    # A label kept only on the product photo still counts, without a library number.
    job.product.library.filter(option="Rose quartz").update(option="")
    shown = product_options.in_the_photos(job.product).split("No photo shows")[0]
    assert "Rose quartz" in shown and "Rose quartz (library" not in shown
    # When the photos show every option, nothing is said to be missing.
    job.product.product_options = ["Jade", "Rose quartz"]
    job.product.save(update_fields=["product_options"])
    assert "No photo shows" not in product_options.in_the_photos(job.product)
    # The library list says which option each picture shows; a picture of no single one, nothing.
    page = ToolCall.objects.get(tool="read_page").result
    (jade,) = [line for line in page.splitlines() if line.startswith("1. The jade pendant")]
    assert "Option: Jade." in jade
    (both,) = [line for line in page.splitlines() if line.startswith("3. Both pendants")]
    assert "Option" not in both


def test_all_of_the_options_narrows_nothing(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811
) -> None:
    from jobs import library_items

    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(
            calls=[
                (
                    "show_plan_card",
                    {**_option_card(WHICH_STONE, one_agent=True), "why": "Read."},
                )
            ]
        ),
    )
    card = _the_card(api, session_id)
    producer.fake_model.respond("produce", turn(says="On it."))

    _answer(api, session_id, card["id"], choices={"question_1": 2, "plan": 0})

    job = Job.objects.get()
    assert _chosen()["product_option"] == "all"
    assert len(library_items.originals(job)) == 3


@pytest.mark.parametrize("named", ["", "Rose quartz"])
def test_a_page_with_multiple_options_needs_no_fixed_option_question(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811
    named: str,
) -> None:
    from jobs import library_items

    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", _option_card(None, named))]),
    )
    card = _the_card(api, session_id)
    assert [q["key"] for q in card["questions"]] == ["plan", "length"]
    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, card["id"], use_picks=True).status_code == 201
    job = Job.objects.get()
    assert not job.product_option
    assert "The jade pendant from the front." in _numbers(library_items.originals(job))
    if named:
        assert job.chosen_plan is not None and job.chosen_plan["product_option"] == named

    producer.told(
        "Save the plan.",
        _write_plan(product_colour=None),
        "Here is the plan.",
    )

    assert results_of("write_plan")[-1].startswith("Saved 3 scenes")
    job.refresh_from_db()
    assert job.product_option == named
    photos = _numbers(library_items.originals(job))
    assert "The rose quartz pendant from the back." in photos
    assert ("The jade pendant from the front." in photos) == (not named)


def test_adapting_the_owners_idea_preserves_the_option_they_answered_on_the_card(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811
) -> None:
    from jobs import library_items

    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", _option_card(WHICH_STONE))]),
    )
    card = _the_card(api, session_id)
    producer.fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "take_owners_idea",
                    {"idea": OWNER_IDEA, "idea_number": None, "option_named": "Rose quartz"},
                )
            ]
        ),
        turn(says="On it."),
    )

    assert (
        _answer(
            api,
            session_id,
            card["id"],
            choices={"question_1": 0},
            idea="A gift for the morning commute",
        ).status_code
        == 201
    )
    assert _chosen()["product_option"] == "Jade"
    assert "The rose quartz pendant from the back." not in _numbers(
        library_items.originals(Job.objects.get())
    )


def test_a_typed_option_no_photo_shows_is_told_and_a_new_card_shown_with_nothing_made(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811 (the fixture)
) -> None:
    card = _option_card(WHICH_STONE, one_agent=True)
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz", "Onyx"],
        turn(calls=[("show_plan_card", card)]),
    )
    producer.told(
        "Go with the first idea in Onyx.",
        ("take_owners_idea", {"idea": None, "idea_number": 1, "option_named": "Onyx"}),
        turn(calls=[("show_plan_card", card)]),
    )

    [result] = results_of("take_owners_idea")
    assert "No product photo shows Onyx" in result
    assert any(
        role == "notice" and "photos shows Onyx" in said for role, said in chat(api, session_id)
    )
    job = Job.objects.get()
    assert job.model_calls.filter(purpose="plan_ad").count() == 0
    assert not job.scenes.exists()
    cards = [m["plan_card"] for m in _messages(api, session_id) if m.get("plan_card")]
    assert [c["state"] for c in cards] == ["answered", "open"]


@pytest.mark.parametrize("typed", [False, True])
def test_a_rejected_option_leaves_a_draft_for_the_next_card(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811
    typed: bool,
) -> None:
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz", "Onyx"],
        turn(calls=[("show_plan_card", _option_card(WHICH_STONE))]),
    )
    producer.fake_model.respond("produce", turn(says="On it."))
    initial = _answer(api, session_id, _the_card(api, session_id)["id"], use_picks=True)
    assert initial.status_code == 201
    first = Job.objects.get(session_id=session_id)
    before = first.chosen_plan
    producer.told(
        "Show another set of ideas.", turn(calls=[("show_plan_card", _option_card(WHICH_STONE))])
    )
    # An open card saved before the photo check may already offer an unsupported option.
    old_card = PlanCard.objects.filter(session_id=session_id).latest("pk")
    old_card.card["questions"][2]["choices"][2] = "Onyx"
    old_card.card["questions"][2]["product_options"][2] = "Onyx"
    old_card.save(update_fields=["card"])
    producer.fake_model.respond(
        "produce", turn(calls=[("show_plan_card", _option_card(WHICH_STONE))])
    )
    rejected = _answer(api, session_id, old_card.pk, choices={"plan": 1, "question_1": 2})
    assert rejected.status_code == 201
    draft = Job.objects.get(session_id=session_id, number=2)

    card_id = PlanCard.objects.filter(session_id=session_id).latest("pk").pk
    if typed:
        producer.told(
            "Go with the second idea and rose quartz.",
            (
                "take_owners_idea",
                {
                    "idea": None,
                    "idea_number": 2,
                    "option_named": "",
                    "question_answers": [{"question": 1, "choice": 2}],
                },
            ),
        )
    else:
        retried = _answer(api, session_id, card_id, choices={"plan": 1, "question_1": 1})
        assert retried.status_code == 201

    receipts = [m for m in _messages(api, session_id) if m["answers_plan_card"] == card_id]
    assert [receipt["role"] for receipt in receipts] == (["agent"] if typed else ["user", "agent"])
    assert all(receipt["plan_card_answer"]["ads"] == [2] for receipt in receipts)
    assert Job.objects.filter(session_id=session_id).count() == 2
    first.refresh_from_db()
    draft.refresh_from_db()
    assert first.chosen_plan == before
    assert draft.chosen_plan and draft.chosen_plan["product_option"] == "Rose quartz"


def test_a_product_whose_photos_show_no_single_option_is_never_held_for_one(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,
) -> None:
    from jobs import library_items

    # Sizes that look alike: the picker labels every photo as all of them.
    sizes = _with_options(["Small", "Large"])
    sizes["pictures"] = [{**picture, "option": "all"} for picture in sizes["pictures"]]
    producer.fake_model.respond("check_page", READABLE)
    producer.fake_model.respond("pick_photos", sizes)
    which = {
        "asks": "Which size?",
        "choices": ["Small", "Large"],
        "product_options": ["Small", "Large"],
        "pick": 1,
    }
    producer.told(
        f"Make an ad for {labelled_page}",
        ("read_page", {"link": labelled_page, "target_seconds": None, "why": "To start."}),
        turn(calls=[("show_plan_card", {**_option_card(which, one_agent=True), "why": "Read."})]),
    )
    card = _the_card(api, session_id)
    producer.fake_model.respond("produce", turn(says="On it."))

    _answer(api, session_id, card["id"], choices={"question_1": 0, "plan": 0})

    assert _chosen()["idea"]["title"] == "Hot all morning"
    assert "option_without_photos" not in _chosen()
    assert len(library_items.originals(Job.objects.get())) == 3


def test_a_historical_plan_card_can_still_be_read_and_answered(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    row = PlanCard.objects.get(session_id=session_id)
    row.card = {
        "opening": "Original plan card",
        "questions": [
            {
                "key": "plan",
                "asks": "Which plan?",
                "choices": [
                    {
                        "style": "product_shots",
                        "seconds": 15,
                        "title": "Mug details",
                        "built_on": "The glazing.",
                        "opens": "Starts on the handle.",
                        "doubt": "What does it look like close up?",
                    }
                ],
                "pick": 0,
            }
        ],
    }
    row.save(update_fields=["card"])
    assert row.tool_call is not None
    row.tool_call.delete()

    card = _the_card(api, session_id)
    assert card["opening"] == "Original plan card"
    assert card["questions"][0]["choices"][0]["style"] == "Product shots"
    assert "doubt" not in card["questions"][0]["choices"][0]
    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, card["id"], use_picks=True).status_code == 201
    assert _chosen()["idea"]["title"] == "Mug details"
    assert _chosen()["idea"]["style"] == "product_shots"


def _plan_of(seconds_each: float, **changes: Any) -> tuple[str, dict[str, Any]]:
    """The usual three-scene plan with every scene `seconds_each` long."""
    from .test_write_plan import free_plan_from

    return "write_plan", free_plan_from(plan_for_scenes(PLAN, seconds=seconds_each, **changes))


def test_without_the_owners_length_each_plan_keeps_the_length_it_needs(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    # Three 7-second scenes and the end card: 24 seconds.
    # Repeating the idea's 15 seconds as the target is not the owner asking for a length.
    producer.fake_model.respond(
        "produce", turn(calls=[_plan_of(7, target_seconds=15)]), turn(says="Planned.")
    )
    assert _answer(api, session_id, card_id, use_picks=True).status_code == 201
    job = Job.objects.get()
    assert job.target_seconds == 24
    assert "The ad runs 24 seconds, including the end card." in results_of("write_plan")[0]

    # The 33-, 13- and 20-second replans save, even when the Producer repeats the
    # original idea's 15 seconds as its target.
    producer.told(
        "Change the plan.",
        _plan_of(10),
        _plan_of(3.2),
        _plan_of(5.5, target_seconds=15),
        "Replanned.",
    )

    over, under, kept = results_of("write_plan")[1:]
    assert "The ad runs 33 seconds" in over
    assert "33 seconds, over 30" in over.split("These findings are advice")[1]
    assert "The ad runs 13 seconds" in under
    assert "13 seconds, under 15" in under.split("These findings are advice")[1]
    assert "The ad runs 20 seconds" in kept
    job.refresh_from_db()
    assert job.target_seconds == 20
    assert job.chosen_plan is not None
    assert job.chosen_plan["length_by_owner"] is False

    # A scene edit keeps the ad at its own length: 5.5 + 9 + 5.5 seconds and the end card.
    from .test_write_plan import free_scene_from

    longer = free_scene_from(plan_for_scenes(PLAN, seconds=5.5)["scenes"][1]) | {"seconds": 9}
    producer.told("Hold scene 2 longer.", ("edit_scene", {"scene": 2, "scene_plan": longer}), "Ok.")
    job.refresh_from_db()
    assert job.target_seconds == 23
    assert "over the" not in results_of("edit_scene")[-1]

    # A length the owner asks for later stays fixed through the next replan.
    producer.told("Make it 25 seconds.", _plan_of(7, target_seconds=25), "Done.")
    producer.told("Change scene 2.", _plan_of(5), "Done.")
    job.refresh_from_db()
    assert job.target_seconds == 25
    assert job.chosen_plan is not None
    assert job.chosen_plan["length_by_owner"] is True
    assert "The ad runs" not in results_of("write_plan")[-1]


def test_the_owners_first_length_fixes_every_ideas_length(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    def shown(ideas: list[dict[str, Any]]) -> Any:
        return turn(
            calls=[("show_plan_card", {**CARD, "ideas": ideas, "why": "The page is read."})]
        )

    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make a 20-second ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": 20, "why": "To start."}),
        shown([at_length(IDEAS[0], 24), *IDEAS[1:]]),
        shown([at_length(idea, 21) for idea in IDEAS]),
    )

    [refused] = results_of("show_plan_card")[:1]
    assert "24 seconds" in refused
    assert "asked for 20" in refused
    assert len(recorded(api, session_id, kind="plan_card_invalid")) == 1
    card = _the_card(api, session_id)
    assert [question["key"] for question in card["questions"]] == ["plan"]
    assert [idea["seconds"] for idea in card["questions"][0]["choices"]] == [20, 20, 20]
    producer.fake_model.respond("produce", turn(calls=[_plan_of(7)]), turn(says="Planned."))
    assert _answer(api, session_id, card["id"], use_picks=True).status_code == 201
    job = Job.objects.get()
    assert job.target_seconds == 20
    assert job.chosen_plan is not None
    assert job.chosen_plan["length_by_owner"] is True


def test_ideas_sent_with_the_length_they_need_each_keep_their_own_length(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(
        producer,
        product_page_url,
        card={**CARD, "ideas": [IDEAS[0], at_length(IDEAS[1], 27), IDEAS[2]]},
    )
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond("produce", turn(says="On it."))

    answered = _answer(api, session_id, card_id, ideas=[0, 1], choices={"length": 0})

    assert answered.status_code == 201, answered.json()
    said = answered.json()["message"]["text"]
    assert "“Hot all morning” (Product in use, 15 s)" in said
    assert "“Fits the cup holder” (Daily routine, 27 s)" in said
    ads = Job.objects.filter(session_id=session_id).order_by("number")
    assert [ad.target_seconds for ad in ads] == [15, 27]


def test_a_card_saved_with_the_15_or_30_step_shows_and_answers_as_before(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card = PlanCard.objects.get()
    legacy = card.card
    legacy["questions"][1] = {
        "key": "length",
        "asks": "How long should the ad be?",
        "choices": ["15 seconds", "30 seconds"],
        "seconds": [15, 30],
        "tradeoffs": ["Shorter.", "Longer."],
        "pick": 0,
    }
    card.card = legacy
    card.save(update_fields=["card"])
    assert _the_card(api, session_id)["questions"][1]["seconds"] == [15, 30]
    producer.fake_model.respond("produce", turn(says="On it."))

    answered = _answer(api, session_id, card.pk, choices={"plan": 0, "length": 1})

    assert answered.status_code == 201, answered.json()
    assert answered.json()["message"]["text"].endswith("How long should the ad be? 30 seconds")
    job = Job.objects.get()
    assert job.target_seconds == 30
    assert job.chosen_plan is not None
    assert "length_by_owner" not in job.chosen_plan
