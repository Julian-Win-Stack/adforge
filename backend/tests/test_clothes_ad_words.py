"""What the Producer is told about a picked clothes-ad idea: at the go, when the plan is saved and
before each film request (spec #2160). The words themselves are pinned in test_frozen_rules.py."""

from typing import Any

import pytest

from agents import one_agent_scenes, plan_card, plan_tools
from jobs import picture_rules
from jobs.clothes_ad_notes import (
    CLOTHES_AD_PICK_PICTURES_NOTE,
    CLOTHES_AD_PLAN_NOTE,
    DEC29_CLOTHES_AD_PLAN_NOTE,
)
from jobs.models import Job, Scene
from jobs.try_on_notes import TRY_ON_PICK_PICTURES_NOTE, TRY_ON_PLAN_NOTE

from .test_plan_card_checks import _handed_over

STORY = {"title": "The first frost", "kind": "Original", "story_shape": "a problem solved"}
TRY_ON = {"title": "Try-on: the pocket", "kind": "Try-on", "story_shape": "try-on"}
OLDER_CLOTHES = {"title": "On the bike", "kind": "Clothes ad", "story_shape": "clothes-ad"}
CLOTHES = {**OLDER_CLOTHES, "title": "Out the door", "longer_shots": True}

STORY_NOTES = f"{plan_card.PICK_PICTURES_NOTE}\n{plan_card.SHOOTING_NOTE}"
TRY_ON_NOTES = f"{TRY_ON_PICK_PICTURES_NOTE}\n{TRY_ON_PLAN_NOTE}"
CLOTHES_NOTES = f"{CLOTHES_AD_PICK_PICTURES_NOTE}\n{CLOTHES_AD_PLAN_NOTE}"
PEOPLE = picture_rules.PEOPLE_BEFORE_PLAN
OLDER_NOTES = f"{CLOTHES_AD_PICK_PICTURES_NOTE}\n{DEC29_CLOTHES_AD_PLAN_NOTE}"
CLOTHES_PEOPLE = picture_rules.CLOTHES_AD_PEOPLE_BEFORE_PLAN
ACTION = picture_rules.CLOTHES_AD_ACTION


def _idea(kind: dict[str, Any], **boxes: Any) -> dict[str, Any]:
    return {
        **kind,
        "seconds": 17,
        "built_on": "A pocket nobody else has.",
        "opens": "She walks out in the jacket.",
        "why_it_matters": "A hidden pocket.",
        "proof": "Her hand slides in.",
        "shots": [
            {
                "shows": "She walks.",
                "must_be_seen": "the pocket",
                "does_for_story": "Shows the fit.",
            }
        ],
        **boxes,
    }


def test_a_picked_clothes_ad_is_named_as_one_and_otherwise_reads_as_a_try_on() -> None:
    clothes = _handed_over(_idea(CLOTHES))
    # The try-on's own hand-over is covered in test_try_on.py.
    as_try_on = _handed_over(_idea({**CLOTHES, "story_shape": "try-on"}))

    assert f" {plan_card.A_CLOTHES_AD} " in clothes
    assert f" {plan_card.TRY_ON_SPECIAL}: A hidden pocket." in clothes
    assert f" {plan_card.TRY_ON_SHOWN}: Her hand slides in." in clothes
    assert clothes == as_try_on.replace(plan_card.A_TRY_ON, plan_card.A_CLOTHES_AD)


@pytest.mark.parametrize(
    ("words", "told"),
    [("'Product shots, no story'", False), ("product shots, thin story", True)],
)
def test_only_a_box_that_says_no_story_is_left_out(words: str, told: bool) -> None:
    handed = _handed_over(_idea(CLOTHES, proof=words))

    assert (f" {plan_card.TRY_ON_SHOWN}: " in handed) is told


@pytest.mark.parametrize(
    ("ideas", "notes"),
    [
        ([], [STORY_NOTES, PEOPLE]),
        ([STORY], [STORY_NOTES, PEOPLE]),
        ([TRY_ON], [TRY_ON_NOTES, PEOPLE]),
        ([STORY, TRY_ON], [STORY_NOTES, f"For “Try-on: the pocket”. {TRY_ON_NOTES}", PEOPLE]),
        ([CLOTHES], [CLOTHES_NOTES, CLOTHES_PEOPLE]),
        ([{**CLOTHES, "face_on_screen": "no_one"}], [CLOTHES_NOTES]),
        ([OLDER_CLOTHES], [OLDER_NOTES, CLOTHES_PEOPLE]),
        (
            [OLDER_CLOTHES, CLOTHES],
            [
                f"For “On the bike”. {OLDER_NOTES}",
                f"For “Out the door”. {CLOTHES_NOTES}",
                CLOTHES_PEOPLE,
            ],
        ),
        (
            [CLOTHES, {**CLOTHES, "title": "On the stairs"}],
            [f"For “Out the door”, “On the stairs”. {CLOTHES_NOTES}", CLOTHES_PEOPLE],
        ),
        (
            [CLOTHES, STORY],
            [
                STORY_NOTES,
                f"For “Out the door”. {CLOTHES_NOTES}",
                f"For “Out the door”. {ACTION}",
                PEOPLE,
            ],
        ),
        (
            [{**idea, "face_on_screen": "no_one"} for idea in (CLOTHES, STORY)],
            [STORY_NOTES, f"For “Out the door”. {CLOTHES_NOTES}"],
        ),
        (
            [CLOTHES, None],
            [
                STORY_NOTES,
                f"For “Out the door”. {CLOTHES_NOTES}",
                f"For “Out the door”. {ACTION}",
                PEOPLE,
            ],
        ),
        (
            [TRY_ON, CLOTHES],
            [
                f"For “Try-on: the pocket”. {TRY_ON_NOTES}",
                f"For “Out the door”. {CLOTHES_NOTES}",
                f"For “Out the door”. {ACTION}",
                PEOPLE,
            ],
        ),
    ],
    ids=[
        "the owner's words",
        "a story",
        "a try-on",
        "a story and a try-on",
        "a clothes ad",
        "a clothes ad with no one on screen",
        "a clothes ad saved before its shots got longer",
        "a clothes ad saved before its shots got longer and one saved since",
        "two clothes ads",
        "a clothes ad and a story",
        "a clothes ad and a story with no one on screen",
        "a clothes ad and the owner's own idea",
        "a try-on and a clothes ad",
    ],
)
def test_each_picked_idea_is_planned_with_its_own_notes(
    ideas: list[dict[str, Any] | None], notes: list[str]
) -> None:
    before = f"{plan_card.CLOSEST_PHOTO_SHOT}\n"

    _, found, own = plan_card._plan_guidance(None, ideas).partition(before)

    assert found and own == "\n".join(notes)


@pytest.mark.parametrize(
    ("plan", "tip"),
    [
        ({"idea": CLOTHES}, plan_tools.CLOTHES_AD_ADVICE),
        ({"idea": TRY_ON}, plan_tools.TRY_ON_ADVICE),
        ({"idea": STORY}, ""),
        ({"idea": None}, ""),
        (None, ""),
    ],
    ids=["the clothes ad", "a try-on", "a story", "the owner's words", "no plan"],
)
def test_a_saved_plan_gets_the_tip_of_its_own_kind(plan: dict[str, Any] | None, tip: str) -> None:
    assert plan_tools._worn_clothes_advice(Job(chosen_plan=plan)) == tip


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fields", "clothes_closing", "older_closing", "closing"),
    [
        (
            {"saved_person_in_shot": True},
            picture_rules.CLOTHES_AD_PEOPLE_FILM_FACT,
            picture_rules.DEC29_CLOTHES_AD_PEOPLE_FILM_FACT,
            picture_rules.PEOPLE_FILM_FACT,
        ),
        (
            {"saved_person_in_shot": True, "product_motion": "not shown"},
            picture_rules.CLOTHES_AD_PEOPLE_BEFORE_FILM,
            picture_rules.DEC29_CLOTHES_AD_PEOPLE_BEFORE_FILM,
            picture_rules.PEOPLE_BEFORE_FILM,
        ),
        ({}, *[picture_rules.BEFORE_FILM_FACT] * 3),
    ],
    ids=["product and person", "person", "product"],
)
def test_a_clothes_ads_person_shot_closes_with_its_own_film_words(
    fields: dict[str, Any], clothes_closing: str, older_closing: str, closing: str
) -> None:
    for idea, expected in (
        (CLOTHES, clothes_closing),
        (OLDER_CLOTHES, older_closing),
        (TRY_ON, closing),
        (STORY, closing),
    ):
        job = Job(chosen_plan={"idea": idea})
        scene = Scene(job=job, number=1, kind=Scene.Kind.BROLL, **fields)

        answer = one_agent_scenes.with_before_film_fact(scene, "Picture ready.")

        assert answer == f"Picture ready.\n\n{expected}"
