"""The one-agent Ideas card carries people and feeling into the chosen plan."""

from copy import deepcopy
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.plan_card import PICK_PICTURES_NOTE, SHOOTING_NOTE
from agents.plan_tools import CLOTHES_AD_ADVICE
from gateway.fake import turn
from jobs.clothes_ad import CLOTHES_AD, LONGER_SHOTS
from jobs.clothes_ad_notes import CLOTHES_AD_PICK_PICTURES_NOTE, CLOTHES_AD_PLAN_NOTE
from jobs.models import Job, PlanCard
from jobs.picture_rules import CLOTHES_BEFORE_IDEAS
from jobs.plan_checks import DISTANCE_BLANK, END_PICTURE_BLANK

from .conftest import (
    KEEP_PAGE_TEXT,
    ScriptedProducer,
    given_to_the_producer,
    handoffs,
    results_of,
    shots_for,
)
from .test_plan_card import CARD, STORY_BOXES, _answer, _card_shown, _the_card
from .test_plan_idea_and_purpose import a_plan
from .test_replan import LEFT_EMPTY

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

PEOPLE = "A friend opens a gift while the giver watches, with no spoken lines."
FEELING = "It feels good when someone remembers a little thing about you."


def _directions() -> list[dict[str, Any]]:
    return [
        {
            "kind": kind,
            "shots": shots_for(15),
            "title": title,
            "built_on": reason,
            **STORY_BOXES,
            "story": f"{opens} The product stays in view until the end.",
            "reason_seen": f"The action makes the reason for {title} easy to see.",
            "special_shot": f"The recipient turns the mug to show its finish in {title}.",
            "opens": opens,
            "why": "It gives the buyer a way to imagine the product in use.",
            "length_reason": "The idea shows one change.",
            "who_is_on_screen": people,
            "key_moment": f"The product settles into place in {title}.",
            "face_on_screen": "no_one" if people.startswith("No one") else "face_in_view",
            "spoken_lines": lines,
            "who_in_it": "A person",
            "sells": "what it does",
            "feeling": feeling,
        }
        for kind, title, reason, opens, people, lines, feeling in (
            (
                "Gifting",
                "Thought of you",
                "A personal gift",
                "One friend makes room at the table.",
                PEOPLE,
                0,
                FEELING,
            ),
            (
                "Product detail",
                "The finishing touch",
                "The distinctive finish",
                "Light finds the edge.",
                "No one. No spoken lines.",
                0,
                "Curiosity",
            ),
            (
                "Day in the life",
                "Getting ready",
                "Easy to use daily",
                "Two people are getting ready.",
                "One person helps another put it on and says one short line.",
                1,
                "Getting ready together feels like an easy part of the day.",
            ),
        )
    ]


def test_the_private_idea_details_follow_the_owners_pick_into_the_saved_plan(
    api: APIClient, session_id: str, producer: ScriptedProducer, product_page_url: str
) -> None:
    # The page sells clothes and the owner picks the clothes ad.
    ideas = _directions()
    ideas[0]["kind"] = "Clothes ad"
    producer.fake_model.respond("filter_page_text", {**KEEP_PAGE_TEXT, "clothes_worn": True})
    _card_shown(producer, product_page_url, card={**CARD, "ideas": ideas})
    page = ToolCall.objects.get(tool="read_page")
    assert page.result.endswith(f"\n\n{CLOTHES_BEFORE_IDEAS}")

    offered = next(
        tool for tool in producer.fake_model.turns_taken[-1].tools if tool.name == "show_plan_card"
    )
    idea_schema = offered.arguments.model_json_schema()["$defs"]["OneAgentIdea"]
    assert "key_moment" in idea_schema["required"]

    card = _the_card(api, session_id)
    saved_card = PlanCard.objects.get(session_id=session_id)
    for box in ("want", "special", "buyers", "buy_reasons"):
        assert saved_card.card[box] == CARD[box] and box not in card
    assert saved_card.card["questions"][0]["choices"] == [
        {**ideas[0], "seconds": 15, "story_shape": CLOTHES_AD, LONGER_SHOTS: True},
        *({**idea, "seconds": 15} for idea in ideas[1:]),
    ]
    assert card["questions"][0]["choices"] == [
        {
            **{
                key: value
                for key, value in idea.items()
                if key
                not in {
                    *STORY_BOXES,
                    "story",
                    "who_is_on_screen",
                    "face_on_screen",
                    "key_moment",
                    "spoken_lines",
                    "shots",
                    "special_shot",
                    "reason_seen",
                    "feeling",
                    "who_in_it",
                }
            },
            "facts": [
                idea["who_in_it"],
                "No talking"
                if not idea["spoken_lines"]
                else f"{idea['spoken_lines']} spoken line"
                + ("s" if idea["spoken_lines"] > 1 else ""),
                "2 shots",
            ],
            "shots": [{"shows": shot["shows"]} for shot in idea["shots"]],
            "different_from_video": "",
            "seconds": 15,
        }
        for idea in ideas
    ]
    full_card = deepcopy(saved_card.card)
    for box in ("want", "special", "buyers", "buy_reasons"):
        saved_card.card.pop(box)
    for old_idea in saved_card.card["questions"][0]["choices"]:
        old_idea.pop("story")
        old_idea.pop("key_moment")
        old_idea.pop("special_shot")
        old_idea.pop("reason_seen")
        for shot in old_idea["shots"]:
            shot.pop("product_where")
            shot.pop("differs_from_before")
    saved_card.save(update_fields=["card"])
    assert _the_card(api, session_id) == card
    saved_card.card = full_card
    saved_card.save(update_fields=["card"])

    sentence = "A friend opens a remembered gift without speaking and feels known by its giver."
    plan = {**a_plan(), "idea": sentence, "key_moment_face": "presenter"}
    # Every shot of a clothes ad says both boxes, and a kept shot can say another answer.
    said = [
        {**scene, "distance": distance, "ends_on_end_picture": "no"}
        for scene, distance in zip(plan["scenes"], ("wide", "close", "wide"), strict=True)
    ]
    kept = [LEFT_EMPTY | {"same_as": number} for number in (1, 2, 3)]
    kept[0] |= {"distance": "detail", "ends_on_end_picture": "yes"}
    # One that now shows something else doesn't take over what was said about the earlier shot.
    changed = LEFT_EMPTY | {"same_as": 1, "shows": "The giver walks to the window."}
    producer.fake_model.respond(
        "produce",
        turn(calls=[("write_plan", plan)]),
        turn(calls=[("write_plan", {**plan, "scenes": said})]),
        turn(calls=[("write_plan", {**plan, "scenes": kept})]),
        turn(calls=[("write_plan", {**plan, "scenes": [changed, *kept[1:]]})]),
        turn(says="Ready."),
    )

    answer = _answer(api, session_id, card["id"], choices={"plan": 0})

    assert answer.status_code == 201, answer.json()
    job = Job.objects.get(session_id=session_id)
    assert job.chosen_plan and job.chosen_plan["idea"] == {
        **ideas[0],
        "seconds": 15,
        "story_shape": CLOTHES_AD,
        LONGER_SHOTS: True,
    }
    assert job.idea == sentence and job.scenes.count() == 3
    assert job.key_moment_action == ideas[0]["key_moment"]
    # Its own plan call, with the sentence, stays in its conversation.
    assert any(
        (item.get("arguments") or {}).get("idea") == sentence
        for item in handoffs("produce")[-1]["conversation"]
    )
    accepted = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert PEOPLE in accepted and FEELING in accepted
    assert ideas[0]["key_moment"] in accepted
    assert all(idea["key_moment"] not in accepted for idea in ideas[1:])
    assert ideas[1]["feeling"] not in accepted
    assert CARD["special"] in accepted
    assert f"{ideas[0]['special_shot']} Keep that shot in the plan." in accepted
    for shot in ideas[0]["shots"]:
        assert f"{shot['shows']} (product: {shot['product_where']})" in accepted
        assert shot["differs_from_before"] not in accepted
    assert CARD["buyers"] not in accepted and CARD["buy_reasons"] not in accepted
    assert all(idea["reason_seen"] not in accepted for idea in ideas)
    assert all(idea["special_shot"] not in accepted for idea in ideas[1:])
    assert f"{CLOTHES_AD_PICK_PICTURES_NOTE}\n{CLOTHES_AD_PLAN_NOTE}" in accepted
    assert PICK_PICTURES_NOTE not in accepted and SHOOTING_NOTE not in accepted
    blank, saved, revised, unsaid = results_of("write_plan")
    assert blank.startswith("Refused: the plan has problems:")
    # The fixture's two shots of the product alone already say their distance.
    assert DISTANCE_BLANK.format(number=1) in blank
    for number in (1, 2, 3):
        assert END_PICTURE_BLANK.format(number=number) in blank
    assert CLOTHES_AD_ADVICE in saved
    assert "Scene 1 kept earlier scene 1 and its versions." in revised
    assert unsaid.startswith("Refused:") and END_PICTURE_BLANK.format(number=1) in unsaid
    assert list(job.scenes.values_list("distance", "ends_on_end_picture")) == [
        ("detail", "yes"),
        ("close", "no"),
        ("wide", "no"),
    ]


def test_a_saved_card_without_the_new_details_still_accepts_a_pick(
    api: APIClient, session_id: str, producer: ScriptedProducer, product_page_url: str
) -> None:
    plain_ideas = [
        {
            **{
                key: value
                for key, value in idea.items()
                if key
                not in {
                    "story",
                    "who_is_on_screen",
                    "spoken_lines",
                    "feeling",
                    "length_reason",
                    "key_moment",
                    "special_shot",
                    "reason_seen",
                    "shots",
                }
            },
            "seconds": 15,
            "shots": [
                {
                    key: value
                    for key, value in shot.items()
                    if key not in {"product_where", "differs_from_before"}
                }
                for shot in idea["shots"]
            ],
        }
        for idea in _directions()
    ]
    _card_shown(producer, product_page_url, card={**CARD, "ideas": _directions()})
    saved = PlanCard.objects.get(session_id=session_id)
    for box in ("want", "special", "buyers", "buy_reasons"):
        saved.card.pop(box)
    saved.card["questions"][0]["choices"] = plain_ideas
    saved.card["questions"] = saved.card["questions"][:1]
    saved.save(update_fields=["card"])
    card = _the_card(api, session_id)
    assert [question["key"] for question in card["questions"]] == ["plan"]

    producer.fake_model.respond("produce", turn(says="I have the choice."))
    answer = _answer(api, session_id, card["id"], choices={"plan": 1})

    assert answer.status_code == 201, answer.json()
    job = Job.objects.get(session_id=session_id)
    assert job.chosen_plan and job.chosen_plan["idea"] == plain_ideas[1]
    accepted = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert plain_ideas[1]["title"] in accepted
    assert "What is special about this item:" not in accepted
    assert "Keep that shot in the plan." not in accepted
    assert "(product:" not in accepted
