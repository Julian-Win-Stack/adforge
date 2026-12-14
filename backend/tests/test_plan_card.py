"""Ideas and go through the chat, with a scripted Producer and model services faked."""

from copy import deepcopy
from typing import Any, cast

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
from gateway.types import ModelRequest
from jobs import pace, product_options
from jobs.models import Job, PlanCard, ProducedItem
from jobs.notices import warnings_for_ad

from .conftest import (
    LABELLED,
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
        "story": f"{idea['title']} begins with the mug in use and ends on its finish.",
        "shots": shots_for(seconds),
        "reason_seen": f"A held mug makes the reason for {idea['title']} visible.",
        "special_shot": f"The close shot shows the mug's finish for {idea['title']}.",
        "length_reason": "That gives the moment time to play at real speed.",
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


def test_the_ideas_card_saves_the_length_step_before_the_agents_questions(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(
        producer,
        product_page_url,
        card={
            **CARD,
            "ideas": [
                at_length(idea, seconds) for idea, seconds in zip(IDEAS, [18, 22, 27], strict=True)
            ],
            "ideas_pick": 2,
            "questions": [
                {
                    "asks": "Use voice-over?",
                    "choices": ["Yes", "No"],
                    "pick": 2,
                    "product_options": None,
                }
            ],
        },
    )
    shown = _the_card(api, session_id)
    assert [question["key"] for question in shown["questions"]] == ["plan", "length", "question_1"]
    expected = {
        "key": "length",
        "asks": "How long should the ad be?",
        "choices": ["The length the idea needs", "15 seconds", "30 seconds"],
        "seconds": [None, 15, 30],
        "tradeoffs": [
            "",
            "More people watch to the end, and the price shows sooner. Best for one clear moment.",
            "The moment gets room to breathe. It takes longer to make, "
            "and more clips means more chances of a flaw.",
        ],
        "pick": 0,
    }
    assert shown["questions"][1] == expected
    saved = PlanCard.objects.get(pk=shown["id"]).card["questions"]
    assert saved[1] == expected
    # Each idea's length is its shots plus the end card's default, worked out by the app.
    assert [idea["seconds"] for idea in saved[0]["choices"]] == [18, 22, 27]
    assert [idea["shots"] for idea in saved[0]["choices"]] == [
        shots_for(seconds) for seconds in (18, 22, 27)
    ]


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
                        "opening": "Here are three directions for your mug.",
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
    idea_schema = offered.arguments.model_json_schema()["$defs"]["OneAgentIdea"]
    assert next(iter(idea_schema["properties"])) == "story"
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
                "length_reason": "That gives the moment time to play at real speed.",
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
        del idea["story"]
        del idea["key_moment"]
        del idea["who_in_it"]
        del idea["sells"]
    checkpoint.save(update_fields=["arguments"])
    the_producer_died(session_id)
    producer.fake_model.answer_unscripted("produce", lambda _: turn())

    restart_dead_producers()

    checkpoint.refresh_from_db()
    assert checkpoint.finished and checkpoint.answer == "made"
    saved = PlanCard.objects.get(tool_call=checkpoint)
    assert _the_card(api, session_id)["id"] == saved.pk
    assert all(
        not {"story", "key_moment", "who_in_it", "sells"} & idea.keys()
        for idea in saved.card["questions"][0]["choices"]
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


def test_a_reference_ideas_difference_is_kept_and_returned_with_that_idea(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    difference = "A cut from the presenter to the mug replaces the split screen."
    copy = _card_idea(
        {**an_idea("Follow your video", kind="Reference ad"), "different_from_video": difference}
    )
    _card_shown(
        producer,
        product_page_url,
        card={**CARD, "ideas": [IDEAS[0], copy, IDEAS[2]], "ideas_pick": 2},
    )

    shown = _the_card(api, session_id)["questions"][0]
    assert shown["pick"] == 1
    assert [choice["different_from_video"] for choice in shown["choices"]] == ["", difference, ""]
    saved = PlanCard.objects.get(session_id=session_id).card["questions"][0]
    assert saved["choices"][1]["different_from_video"] == difference


POINTS_OPENING = (
    "Good questions.\n"
    "- **Which mug:** The tall one. Its lid is the clearest difference.\n"
    "- **Which colour:** Green, the colour the page shows most.\n"
    "- **Several colours:** Yes, a last shot can line them up."
)


def test_the_producer_is_told_to_answer_each_owner_question_in_one_short_point(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, "opening": POINTS_OPENING})

    offering = next(
        request
        for request in producer.fake_model.turns_taken
        if any(tool.name == "show_plan_card" for tool in request.tools)
    )
    card_tool = next(tool for tool in offering.tools if tool.name == "show_plan_card")
    opening = card_tool.arguments.model_json_schema()["properties"]["opening"]
    assert opening["description"] == plan_card.OPENING_GUIDANCE
    shown = _the_card(api, session_id)
    assert shown["opening"] == POINTS_OPENING
    assert PlanCard.objects.get(session_id=session_id).card["opening"] == POINTS_OPENING


def _kinds(*names: str) -> list[str]:
    return [w["kind"] for w in warnings_for_ad(Job.objects.get()) if w.get("kind") in names]


def _write_plan(**changes: Any) -> tuple[str, dict[str, Any]]:
    from .test_write_plan import free_plan_from

    return "write_plan", free_plan_from(checked_plan(**changes))


def test_planning_tools_are_not_locked_by_an_unanswered_card(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    producer.told("What is happening?", _write_plan(), "The plan is ready.")

    assert results_of("write_plan")[0].startswith("Saved 3 scenes")
    assert _the_card(api, session_id)["state"] == "open"


def _assert_card_shown_without_changes(answer: str) -> None:
    # The tool can append advice after the card confirmation.
    assert answer.partition("\n\n")[0] == "The Ideas card is shown."
    assert "Code changed:" not in answer


def _first_idea(**changes: Any) -> list[dict[str, Any]]:
    return [{**IDEAS[0], **changes}, *IDEAS[1:]]


def test_the_card_shows_a_different_idea_count_and_advises_one_true_reason(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, "ideas": IDEAS[:2]})

    [shown] = results_of("show_plan_card")
    _assert_card_shown_without_changes(shown)
    assert len(_the_card(api, session_id)["questions"][0]["choices"]) == 2
    for tool in (plan_card.ShowPlanCard, plan_card.OneAgentShowPlanCard):
        description = tool.model_json_schema()["properties"]["ideas"]["description"]
        assert description == plan_card.IDEAS_GUIDANCE
        assert "one true reason to buy" in description and "different reason" not in description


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


@pytest.mark.parametrize(
    ("change", "fixes", "shot_changes"),
    [
        (
            {"opening": " ", "buy": "", "pick_why": " "},
            ["opening was blank", "buy was blank", "pick_why was blank"],
            {},
        ),
        (
            {"ideas": _first_idea(kind="", built_on="", opens="", why="")},
            ["idea 1 shows without its blank kind, built_on, opens, why"],
            {},
        ),
        (
            {
                "questions": [
                    {"asks": " ", "choices": ["Yes", "No"], "pick": 1, "product_options": None}
                ]
            },
            ["question 1 had no wording or no choices and was dropped"],
            {},
        ),
        (
            {
                "questions": [
                    {"asks": "Use music?", "choices": [], "pick": 1, "product_options": None}
                ]
            },
            ["question 1 had no wording or no choices and was dropped"],
            {},
        ),
        (
            {
                "questions": [
                    {
                        "asks": "Use music?",
                        "choices": ["Yes", " ", "No"],
                        "pick": 3,
                        "product_options": None,
                    }
                ]
            },
            ["question 1's blank choices were dropped"],
            {},
        ),
        (
            {
                "questions": [
                    {
                        "asks": "Use music?",
                        "choices": ["Yes", "No"],
                        "pick": 3,
                        "product_options": None,
                    }
                ]
            },
            ["question 1's pick was 3, so choice 1 is it"],
            {},
        ),
        (
            {"ideas": _first_idea(shots=[{**shots_for(15)[0], "shows": " "}, shots_for(15)[1]])},
            ["idea 1's shot 1 had no words and was dropped"],
            {"shows": shots_for(15)[1]["shows"]},
        ),
        (
            {
                "ideas": _first_idea(
                    shots=[{**shots_for(15)[0], "spoken_words": 20}, shots_for(15)[1]]
                )
            },
            ["idea 1's shot 1 was raised to 7.7 seconds for its 20 spoken words"],
            {"seconds": 7.7, "spoken_words": 20},
        ),
        (
            {
                "ideas": _first_idea(
                    spoken_lines=-1,
                    shots=[{**shots_for(15)[0], "spoken_words": -2}, shots_for(15)[1]],
                )
            },
            [
                "idea 1's shot 1 had -2 spoken words, read as 0",
                "idea 1 had -1 spoken lines, read as 0",
            ],
            {"spoken_words": 0},
        ),
    ],
    ids=[
        "blank card lines",
        "blank idea lines",
        "blank question",
        "zero choices",
        "blank choice",
        "question pick",
        "blank shot",
        "short speech",
        "negative word and line counts",
    ],
)
def test_the_card_accepts_harmless_slips_and_names_every_fix(
    change: dict[str, Any],
    fixes: list[str],
    shot_changes: dict[str, Any],
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, **change})

    [answer] = results_of("show_plan_card")
    assert answer.startswith("The Ideas card is shown. Code changed:")
    assert all(fix in answer for fix in fixes)
    assert len(recorded(api, session_id, kind="plan_card_adjusted")) == 1
    saved = PlanCard.objects.get(session_id=session_id).card
    assert _the_card(api, session_id)["state"] == "open"
    shot = saved["questions"][0]["choices"][0]["shots"][0]
    assert all(shot[key] == value for key, value in shot_changes.items())
    assert saved["questions"][0]["choices"][0]["spoken_lines"] == 0
    questions = [q for q in saved["questions"] if q["key"].startswith("question_")]
    if "question 1 had no wording or no choices" in answer:
        assert not questions
    if questions:
        assert questions[0]["choices"] == ["Yes", "No"]
        assert questions[0]["pick"] == (1 if "blank choices" in answer else 0)


@pytest.mark.parametrize(
    "ideas",
    [
        _first_idea(shots=shots_for(15)[:1]),
        _first_idea(shots=[shots_for(15)[0], {**shots_for(15)[1], "seconds": 1.9}]),
        _first_idea(shots=[shots_for(15)[0], {**shots_for(15)[1], "seconds": 16}]),
        [at_length(IDEAS[0], 12), *IDEAS[1:]],
        [*IDEAS[:2], at_length(IDEAS[2], 33)],
        _first_idea(length_reason=" "),
        _first_idea(who_is_on_screen=" "),
        _first_idea(feeling=" "),
    ],
    ids=[
        "one shot",
        "short shot",
        "long shot",
        "12 seconds",
        "33 seconds",
        "blank length reason",
        "blank people",
        "blank feeling",
    ],
)
def test_the_card_shows_choices_about_taste_without_a_notice(
    ideas: list[dict[str, Any]],
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, "ideas": ideas})

    [shown] = results_of("show_plan_card")
    _assert_card_shown_without_changes(shown)
    assert _the_card(api, session_id)["state"] == "open"
    assert not recorded(api, session_id, kind="plan_card_adjusted")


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


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"ideas": []}, "it has no ideas."),
        (
            {"ideas": _first_idea(shots=[{**shots_for(15)[0], "shows": " "}])},
            "needs at least one shot with what it shows",
        ),
    ],
    ids=["no ideas", "no usable shots"],
)
def test_a_card_that_cannot_show_is_still_refused(
    change: dict[str, Any],
    problem: str,
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(producer, product_page_url, "I'll fix the card.", card={**CARD, **change})

    [refused] = results_of("show_plan_card")
    assert problem in refused and "Fix it and call it again" in refused
    assert len(recorded(api, session_id, kind="plan_card_invalid")) == 1
    assert not any(message.get("plan_card") for message in _messages(api, session_id))


@pytest.mark.parametrize(
    ("box", "location", "problem"),
    [
        ("special", (), "the special box is blank."),
        ("buyers", (), "the buyers box is blank."),
        ("buy_reasons", (), "the buy_reasons box is blank."),
        ("special_shot", ("ideas", 0), "idea 1, 'Hot all morning', has a blank special_shot box."),
        ("reason_seen", ("ideas", 0), "idea 1, 'Hot all morning', has a blank reason_seen box."),
        ("story", ("ideas", 1), "idea 2, 'Fits the cup holder', has a blank story box."),
        (
            "product_where",
            ("ideas", 0, "shots", 0),
            "idea 1, 'Hot all morning', shot 1 has a blank product_where box.",
        ),
        (
            "differs_from_before",
            ("ideas", 0, "shots", 0),
            "idea 1, 'Hot all morning', shot 1 has a blank differs_from_before box.",
        ),
    ],
)
def test_a_card_names_each_blank_private_box(
    box: str,
    location: tuple[str | int, ...],
    problem: str,
    producer: ScriptedProducer,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    card = deepcopy(CARD)
    boxes: Any = card
    for field in location:
        boxes = boxes[field]
    boxes[box] = "  " if location else ""

    _card_shown(producer, product_page_url, "I'll fill that box.", card=card)

    [refused] = results_of("show_plan_card")
    assert refused.startswith(f"Refused: the card can't be shown: {problem}")
    assert recorded(api, session_id, kind="plan_card_invalid")
    assert not any(message.get("plan_card") for message in _messages(api, session_id))


def test_a_card_names_blank_special_shots_before_other_ideas_reasons_or_shots(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    card = deepcopy(CARD)
    card["ideas"][0]["reason_seen"] = " "
    card["ideas"][0]["shots"][0]["product_where"] = " "
    card["ideas"][1]["special_shot"] = " "

    _card_shown(producer, product_page_url, "I'll fill that box.", card=card)

    [refused] = results_of("show_plan_card")
    assert "idea 2, 'Fits the cup holder', has a blank special_shot box." in refused


def test_a_card_accepts_private_boxes_without_judging_their_words(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    card = deepcopy(CARD)
    card.update(special="x", buyers="x", buy_reasons="x")
    for idea in card["ideas"]:
        idea.update(story="x", special_shot="x", reason_seen="x")
        for shot in idea["shots"]:
            shot.update(product_where="x", differs_from_before="x")

    _card_shown(producer, product_page_url, card=card)

    saved = PlanCard.objects.get(pk=_the_card(api, session_id)["id"]).card
    assert [saved[box] for box in ("special", "buyers", "buy_reasons")] == ["x"] * 3
    for idea in saved["questions"][0]["choices"]:
        assert idea["story"] == idea["special_shot"] == idea["reason_seen"] == "x"
        assert all(
            shot["product_where"] == shot["differs_from_before"] == "x" for shot in idea["shots"]
        )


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
        "ideas": [_card_idea(idea) for idea in ideas],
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
    assert _answer(api, session_id, card_id, ideas=[0, 1, 2]).status_code == 409
    assert Job.objects.filter(session_id=session_id).count() == 3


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
    card = {
        **CARD,
        "ideas": [
            *IDEAS[:2],
            _card_idea(an_idea("Ten-year guarantee", seconds=30, kind="Comparison")),
        ],
    }
    _card_shown(producer, product_page_url, card=card)
    card_id = _the_card(api, session_id)["id"]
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
    assert _chosen()["idea"]["title"] == title
    assert _chosen()["idea"]["why"]
    assert job.target_seconds == planned_seconds
    assert job.scenes.count() == 3
    shown = _the_card(api, session_id)
    assert shown["state"] == "answered"
    # The producer reads the whole chosen plan with the owner's answer.
    told = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert f"built on: What makes {title} different." in told
    for idea in card["ideas"]:
        assert (idea["story"] in told) == (idea["title"] == title)
    assert f"{card_seconds} seconds" in told
    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 3 scenes")
    assert (plan_says in saved) if plan_says else ("The ad runs" not in saved)


def test_a_card_takes_one_answer(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, card_id, use_picks=True).status_code == 201

    again = _answer(api, session_id, card_id, choices={"plan": 1})

    assert again.status_code == 409
    assert _chosen()["idea"]["title"] == "Hot all morning"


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
    assert CARD["special"] in go
    assert f"{idea['special_shot']} Keep that shot in the plan." in go
    for shot in idea["shots"]:
        assert f"{shot['shows']} (product: {shot['product_where']})" in go
        assert shot["differs_from_before"] not in go
    assert CARD["buyers"] not in go and CARD["buy_reasons"] not in go
    assert all(each["reason_seen"] not in go for each in IDEAS)
    assert all(each["special_shot"] not in go for each in IDEAS if each is not idea)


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
    assert all(f"Ad {i}:" in results_of("take_owners_idea")[0] for i in (1, 2))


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


def test_a_question_while_the_card_is_open_gets_an_answer_and_the_card_stays(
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


def test_an_answer_with_neither_a_plan_nor_an_idea_is_refused(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]

    refused = _answer(api, session_id, card_id, choices={}, idea="   ")

    assert refused.status_code == 400
    assert Job.objects.get().chosen_plan is None


# A page selling two stones (#780): the picker names the options and labels each photo with
# the one it shows. I8 shows jade, I101 rose quartz, I102 both stones together.
def _with_options(options: list[str]) -> dict[str, Any]:
    pictures = [
        {**label("I8", 1, "side", "front", "The jade pendant from the front."), "option": "Jade"},
        {
            **label("I101", 2, "side", "back", "The rose quartz pendant from the back."),
            "option": "Rose quartz",
        },
        {**label("I102", 3, "side", "side", "Both pendants side by side."), "option": "all"},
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
) -> None:
    from jobs import library_items, library_sheets
    from jobs.work import end_card_photo

    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", {**_option_card(WHICH_STONE), "why": "Read."})]),
    )

    assert "The page sells these product options: Jade; Rose quartz." in results_of("read_page")[0]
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
    producer.fake_model.respond("produce", turn(says="On it."))

    answered = _answer(api, session_id, card["id"], choices={"question_1": 0, "plan": 0})

    assert answered.status_code == 201, answered.json()
    assert answered.json()["message"]["text"] == (
        "Which idea? “Hot all morning” (Product in use, 15 s)\nWhich stone? Jade"
    )
    job.refresh_from_db()
    assert _chosen()["product_option"] == "Jade"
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


@pytest.mark.parametrize(
    ("options", "labelled"),
    [(FOUR_STONES, False), (["Jade"], True)],
    ids=["no photo labelled", "a single option"],
)
def test_no_options_block_without_a_labelled_photo_or_a_second_option(
    options: list[str],
    labelled: bool,
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
) -> None:
    picked = _with_options(options)
    if not labelled:
        picked["pictures"] = [{**each, "option": "all"} for each in picked["pictures"]]
    if options == ["Jade"]:
        picked["pictures"] = [
            {**each, "option": "Jade" if each["option"] != "all" else "all"}
            for each in picked["pictures"]
        ]
    producer.fake_model.respond("check_page", READABLE)
    producer.fake_model.respond("pick_photos", picked)
    producer.told(
        f"Make an ad for {labelled_page}",
        ("read_page", {"link": labelled_page, "target_seconds": None, "why": "To start."}),
        turn(calls=[("show_plan_card", {**_option_card(None), "why": "Read."})]),
    )

    assert product_options.in_the_photos(Job.objects.get().product) == ""
    assert "product options in the photos" not in told_text(handoffs("produce")[1])


def test_the_card_and_typed_go_tell_the_kept_rules_in_the_relevant_boxes() -> None:
    for tool in (plan_card.ShowPlanCard, plan_card.OneAgentShowPlanCard):
        schema = tool.model_json_schema()
        assert (
            plan_card.OPTION_RULES
            in schema["$defs"]["Question"]["properties"]["product_options"]["description"]
        )
        assert plan_card.OPTION_RULES not in schema["properties"]["option_named"]["description"]
        assert schema["properties"]["ideas"]["description"] == plan_card.IDEAS_GUIDANCE
    idea = plan_card.OneAgentIdea.model_json_schema()
    assert (
        "clothes, colours, light and camera"
        in idea["$defs"]["Shot"]["properties"]["shows"]["description"]
    )
    assert "clothes" not in idea["properties"]["opens"]["description"]
    assert (
        f"within {pace.LENGTH_ALLOWANCE_SECONDS} seconds"
        in idea["properties"]["shots"]["description"]
    )
    typed = plan_card.TakeOwnersIdea.model_json_schema()
    assert "One answer per question." in typed["properties"]["question_answers"]["description"]


@pytest.mark.parametrize("singleton", [False, True])
def test_fixing_option_questions_keeps_the_first_and_drops_blank_choices_with_their_options(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811 (the fixture)
    singleton: bool,
) -> None:
    first = {
        "asks": "Which material?",
        "choices": ["Jade", " "] if singleton else ["Jade", " ", "Rose quartz"],
        "product_options": ["Jade", "Not a real option"]
        if singleton
        else ["Jade", "Not a real option", "Rose quartz"],
        "pick": 1 if singleton else 3,
    }
    second = {
        "asks": "Which framing?",
        "choices": ["Close", "Wide"],
        "product_options": ["Jade", "Rose quartz"],
        "pick": 2,
    }
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(
            calls=[
                ("show_plan_card", {**CARD, "questions": [first, second], "option_named": "all"})
            ]
        ),
    )

    [answer] = results_of("show_plan_card")
    assert "question 1's blank choices were dropped" in answer
    assert "only 'Which material?' sets it" in answer
    saved = PlanCard.objects.get(session_id=session_id).card
    option_questions = [q for q in saved["questions"] if "product_options" in q]
    framing = next(q for q in saved["questions"] if q["asks"] == second["asks"])
    assert framing["choices"] == second["choices"] and "product_options" not in framing
    if singleton:
        assert saved["option_named"] == "Jade" and not option_questions
        assert "question 1 had one choice, 'Jade', so it is decided, not asked" in answer
    else:
        assert saved["option_named"] == ""
        [material] = option_questions
        assert material["choices"] == material["product_options"] == ["Jade", "Rose quartz"]
        assert material["pick"] == 1
    assert _the_card(api, session_id)["state"] == "open"


def test_an_option_list_that_does_not_match_the_choices_is_dropped_and_the_card_shows(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811 (the fixture)
) -> None:
    question = {
        "asks": "Which stone?",
        "choices": ["Jade", " ", "Rose quartz"],
        "product_options": ["Jade", "Rose quartz"],
        "pick": 1,
    }
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(
            calls=[
                (
                    "show_plan_card",
                    {
                        **CARD,
                        "questions": [
                            {
                                "asks": " ",
                                "choices": ["Yes", "No"],
                                "pick": 1,
                                "product_options": None,
                            },
                            question,
                        ],
                    },
                )
            ]
        ),
    )

    [shown] = results_of("show_plan_card")
    assert "Code changed:" in shown and "The Ideas card is shown." in shown
    assert (
        "question 2 gave 2 product options for 3 choices, so its option list was dropped and "
        "it asks in plain choices that set no option"
    ) in shown
    assert not recorded(api, session_id, kind="plan_card_invalid")
    assert len(recorded(api, session_id, kind="plan_card_adjusted")) == 1
    saved = PlanCard.objects.get(session_id=session_id).card
    [stone] = [q for q in saved["questions"] if q["asks"] == "Which stone?"]
    assert stone["choices"] == ["Jade", "Rose quartz"] and "product_options" not in stone


def test_an_option_named_that_the_page_does_not_sell_is_dropped_and_the_card_shows(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811 (the fixture)
) -> None:
    from jobs import library_items

    written = 'Jade pendant 18"'
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", {**_option_card(None, written), "why": "Read."})]),
    )

    [shown] = results_of("show_plan_card")
    assert "The Ideas card is shown." in shown
    assert (
        f"option_named was {written!r}, which is not one of the page's product options "
        "(Jade; Rose quartz), so the card decides no option and every product photo stays usable"
    ) in shown
    assert not recorded(api, session_id, kind="plan_card_invalid")
    assert len(recorded(api, session_id, kind="plan_card_adjusted")) == 1
    card = _the_card(api, session_id)
    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, card["id"], use_picks=True).status_code == 201

    job = Job.objects.get()
    assert not _chosen().get("product_option")
    assert not job.product_option
    assert len(library_items.originals(job)) == 3


def test_an_unknown_option_named_beside_an_option_question_leaves_the_question_to_set_it(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811 (the fixture)
) -> None:
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(
            calls=[
                (
                    "show_plan_card",
                    {**_option_card(WHICH_STONE, 'Jade pendant 18"'), "why": "Read."},
                )
            ]
        ),
    )

    [shown] = results_of("show_plan_card")
    assert "only 'Which stone?' sets it; option_named was cleared" in shown
    assert "the card decides no option" not in shown
    assert not recorded(api, session_id, kind="plan_card_invalid")
    card = _the_card(api, session_id)
    producer.fake_model.respond("produce", turn(says="On it."))

    answered = _answer(api, session_id, card["id"], choices={"question_1": 0, "plan": 0})

    assert answered.status_code == 201, answered.json()
    assert product_options.chosen(Job.objects.get()) == "Jade"


def test_default_title_on_a_page_with_no_options_shows_the_card_in_one_call(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, "option_named": "Default Title"})

    [shown] = results_of("show_plan_card")
    assert "The Ideas card is shown." in shown
    assert (
        "option_named was 'Default Title', which is not one of the page's product options "
        "(the page sells no options), so the card decides no option and every product photo "
        "stays usable"
    ) in shown
    assert not recorded(api, session_id, kind="plan_card_invalid")
    assert len(recorded(api, session_id, kind="plan_card_adjusted")) == 1
    saved = PlanCard.objects.get(session_id=session_id).card
    assert saved["option_named"] == ""


@pytest.mark.parametrize(("picked", "narrowed"), [(0, "Jade"), (1, "")], ids=["page", "not"])
def test_a_choice_whose_option_the_page_does_not_sell_narrows_nothing(
    picked: int,
    narrowed: str,
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811 (the fixture)
) -> None:
    from jobs import library_items

    question = {
        "asks": "Which stone?",
        "choices": ["Jade", "Rose quartz 18 inch"],
        "product_options": ["Jade", "Rose quartz 18 inch"],
        "pick": 1,
    }
    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz"],
        turn(calls=[("show_plan_card", {**_option_card(question), "why": "Read."})]),
    )

    [shown] = results_of("show_plan_card")
    assert "The Ideas card is shown." in shown
    assert (
        "question 1's product option names 'Rose quartz 18 inch' are not the page's product "
        "options (Jade; Rose quartz), so a choice with such a name uses 'all' and every product "
        "photo stays usable for it"
    ) in shown
    assert not recorded(api, session_id, kind="plan_card_invalid")
    card = _the_card(api, session_id)
    assert card["questions"][2]["choices"] == ["Jade", "Rose quartz 18 inch"]
    producer.fake_model.respond("produce", turn(says="On it."))

    answered = _answer(api, session_id, card["id"], choices={"question_1": picked, "plan": 0})

    assert answered.status_code == 201, answered.json()
    job = Job.objects.get()
    assert product_options.chosen(job) == narrowed
    originals = _numbers(library_items.originals(job))
    assert ("The rose quartz pendant from the back." in originals) == (not narrowed)
    assert len(originals) == (2 if narrowed else 3)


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


@pytest.mark.parametrize("named", [False, True], ids=["question choice", "decided option"])
def test_the_ideas_card_checks_which_versions_are_in_the_photos(
    producer: ScriptedProducer,
    labelled_page: str,  # noqa: F811 (the fixture)
    api: APIClient,
    session_id: str,  # noqa: F811 (the fixture)
    named: bool,
) -> None:
    choices = {
        "asks": "Which version should we feature?",
        "choices": ["Set of two in jade", "One in rose quartz"],
        "product_options": ["Set of two", "Rose quartz"],
        "pick": 1,
    }
    wrong = (
        _option_card(None, "Set of two", one_agent=True)
        if named
        else _option_card(choices, one_agent=True)
    )
    corrected = (
        _option_card(None, "jade", one_agent=True)
        if named
        else _option_card({**choices, "product_options": ["jade", "Rose quartz"]}, one_agent=True)
    )

    def check_refusal() -> None:
        [refusal] = results_of("show_plan_card")
        assert refusal.startswith("Refused:")
        assert all(option in refusal for option in ("Set of two", "Jade", "Rose quartz"))
        assert "pack" in refusal and "choice" in refusal
        assert len(recorded(api, session_id, kind="plan_card_invalid")) == 1
        assert not PlanCard.objects.filter(session_id=session_id).exists()
        assert not _cards(api, session_id)

    _read_with_options(
        producer,
        labelled_page,
        ["Jade", "Rose quartz", "Set of two"],
        ("show_plan_card", wrong),
        meanwhile(check_refusal, turn(calls=[("show_plan_card", corrected)])),
    )

    assert results_of("show_plan_card")[-1].startswith("The Ideas card is shown")
    stored = PlanCard.objects.get(session_id=session_id).card
    if named:
        assert stored["option_named"].casefold() == "jade"
    else:
        assert _the_card(api, session_id)["questions"][2]["choices"] == choices["choices"]
        assert stored["questions"][2]["product_options"][0].casefold() == "jade"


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


def test_a_first_shot_of_a_second_and_a_half_opens_the_idea(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    opener = [
        {
            **shots_for(15)[0],
            "shows": "A quick flash of steam.",
            "product_where": "Below the steam.",
            "seconds": 1.5,
        },
        *shots_for(15),
    ]
    _card_shown(
        producer,
        product_page_url,
        card={**CARD, "ideas": [{**IDEAS[0], "shots": opener}, *IDEAS[1:]]},
    )

    assert _the_card(api, session_id)["questions"][0]["choices"][0]["seconds"] == 17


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


def test_a_plan_with_a_scene_of_unknown_length_has_no_own_length() -> None:
    from agents.plan_tools import _plan_seconds

    timed = _SceneSeconds(5), _SceneSeconds(6.6)
    assert _plan_seconds(cast(Any, timed)) == 15  # 11.6 + 3.4 end card
    assert _plan_seconds(cast(Any, (*timed, _SceneSeconds(None)))) is None
    assert _plan_seconds(()) is None


class _SceneSeconds:
    def __init__(self, seconds: float | None) -> None:
        self.seconds = seconds
