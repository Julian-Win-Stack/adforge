"""The try-on ad for clothes: told only when the page sells clothes, marked on the card,
planned at the go in place of a story (spec #2148)."""

from copy import deepcopy
from typing import Any

import pytest
from django.utils import timezone

from agents import plan_card, producer_tips, try_on
from agents.models import ToolCall
from gateway.models import ModelCall
from gateway.types import ToolUse
from jobs import page_text
from jobs.models import Job, PlanCard
from jobs.picture_rules import BEFORE_IDEAS, CLOTHES_BEFORE_IDEAS, split_picture_answer
from jobs.try_on_notes import TRY_ON_PICK_PICTURES_NOTE, TRY_ON_PLAN_NOTE

from .test_plan_card import CARD
from .test_plan_card_checks import _handed_over, _saved, _shown, ad  # noqa: F401

STORY = {"title": "The first frost", "kind": "Original"}
TRY_ON = {"title": "Try-on: the pocket", "kind": "Try-on", "story_shape": "try-on"}


def _page_read(job: Job, *, failed: bool = False, **answer: Any) -> None:
    ModelCall.objects.create(
        session=job.session,
        job=job,
        purpose=page_text.PURPOSE,
        handoff={},
        output=None if failed else {"distractions": [], "buyers_words": [], **answer},
        attempt=1,
        duration_ms=1,
        outcome=ModelCall.Outcome.FAILED if failed else ModelCall.Outcome.SUCCEEDED,
    )


def test_a_page_answer_without_the_clothes_box_means_no() -> None:
    old = page_text.FilterAnswer.model_validate({"distractions": [], "buyers_words": []})

    assert old.clothes_worn is False


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("pages", "clothes"),
    [
        ([], False),
        ([{}], False),
        ([{"clothes_worn": False}], False),
        ([{"clothes_worn": True}], True),
        ([{"clothes_worn": True}, {"clothes_worn": False}], False),
        ([{"clothes_worn": True}, {"failed": True}], False),
    ],
    ids=["no page", "an older answer", "not clothes", "clothes", "the latest page", "it failed"],
)
def test_only_a_chat_whose_latest_page_sells_clothes_gets_the_try_on_note(
    ad: Job,  # noqa: F811
    pages: list[dict[str, bool]],
    clothes: bool,
) -> None:
    for answer in pages:
        _page_read(ad, **answer)
    assert ad.session is not None

    assert try_on.sells_clothes(ad.session) is clothes
    assert producer_tips._before_ideas(ad.session) == (
        CLOTHES_BEFORE_IDEAS if clothes else BEFORE_IDEAS
    )


@pytest.mark.django_db
def test_a_summary_that_cut_the_page_away_gives_the_try_on_note_again(ad: Job) -> None:  # noqa: F811
    _page_read(ad, clothes_worn=True)
    session = ad.session
    assert session is not None
    page = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="read_page",
        call_id="read-page",
        arguments={},
        finished_at=timezone.now(),
        tip_files=list(producer_tips.PAGE),
        result=f"Read the page.\n\n{CLOTHES_BEFORE_IDEAS}",
    )

    _, _, cut_away = producer_tips.for_summary(session, [])
    kept = ToolUse(tool=page.tool, call_id=page.call_id, arguments={}, result=page.result)
    _, _, in_view = producer_tips.for_summary(session, [kept])

    assert (cut_away, in_view) == (CLOTHES_BEFORE_IDEAS, "")


def test_the_clothes_closing_is_split_from_the_page_answer() -> None:
    assert split_picture_answer(f"Page and advice.\n\n{CLOTHES_BEFORE_IDEAS}") == (
        "Page and advice.",
        CLOTHES_BEFORE_IDEAS,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("kind", "clothes", "marked"),
    [
        ("Try-on", True, True),
        ("try on", True, True),
        ("TRY-ON: the pocket", True, True),
        ("Try-on", False, False),
        ("Product hero", True, False),
    ],
)
def test_the_first_card_marks_a_try_on_idea_only_for_clothes(
    ad: Job,  # noqa: F811
    kind: str,
    clothes: bool,
    marked: bool,
) -> None:
    _page_read(ad, clothes_worn=clothes)
    card = deepcopy(CARD)
    card["ideas"][0].update(kind=kind, story_shape="product shots")

    _shown(ad, card)

    idea = _saved(ad)["questions"][0]["choices"][0]
    assert idea["story_shape"] == ("try-on" if marked else "product shots")


REWRITE = {**CARD["ideas"][1], "kind": "Try-on", "replaces": 2}


@pytest.mark.django_db
@pytest.mark.parametrize("answer", [None, {"plan": 0}], ids=["open card", "answered card"])
def test_a_changed_idea_is_marked_as_a_try_on(
    ad: Job,  # noqa: F811
    answer: dict[str, int] | None,
) -> None:
    _page_read(ad, clothes_worn=True)
    _shown(ad, deepcopy(CARD))
    card = PlanCard.objects.get()
    if answer is not None:
        card.answer, card.answered_at = answer, timezone.now()
        card.save(update_fields=["answer", "answered_at"])
    arguments = {"ideas": [REWRITE], "ideas_pick": None, "pick_why": ""}
    assert ad.session is not None
    call = ToolCall.objects.create(
        session=ad.session,
        agent="producer",
        tool="change_ideas",
        call_id="change",
        arguments=arguments,
    )

    plan_card.ChangeIdeas.model_validate(arguments).run(call)

    choices = PlanCard.objects.exclude(pk=card.pk).get().card["questions"][0]["choices"]
    assert [idea.get("story_shape") for idea in choices if idea["kind"] == "Try-on"] == ["try-on"]


@pytest.mark.django_db
def test_an_idea_changed_as_the_owner_takes_it_is_marked_as_a_try_on(ad: Job) -> None:  # noqa: F811
    _page_read(ad, clothes_worn=True)
    _shown(ad, deepcopy(CARD))
    take = plan_card.TakeOwnersIdea.model_validate(
        {"idea": None, "idea_number": 2, "option_named": "", "changed_ideas": [REWRITE]}
    )

    kept, _ = take._changed_ideas(PlanCard.objects.get(), [], job=ad)

    assert kept["1"]["story_shape"] == "try-on"


def _idea(**boxes: Any) -> dict[str, Any]:
    return {
        **TRY_ON,
        "seconds": 17,
        "built_on": "A pocket nobody else has.",
        "opens": "She turns in the jacket.",
        "shots": [
            {
                "shows": "She turns.",
                "must_be_seen": "the pocket",
                "does_for_story": "Shows the fit.",
            }
        ],
        **boxes,
    }


def test_a_picked_try_on_hands_over_its_special_things_and_no_story_notes() -> None:
    told = _handed_over(_idea(why_it_matters="A hidden pocket.", proof="Her hand slides in."))

    assert f" {plan_card.A_TRY_ON} " in told
    assert f" {plan_card.TRY_ON_SPECIAL}: A hidden pocket." in told
    assert f" {plan_card.TRY_ON_SHOWN}: Her hand slides in." in told
    for note in (
        plan_card.SHOOTING_NOTE_SHORT,
        plan_card.STORY_SCENES_NOTE,
        plan_card.STORY_SHOTS_NOTE,
        plan_card.OLD_STORY_SHOTS_NOTE,
    ):
        assert note not in told


def test_a_try_on_box_that_says_no_story_is_not_handed_over() -> None:
    told = _handed_over(_idea(why_it_matters="A hidden pocket.", proof="'Product shots, no story'"))

    assert "A hidden pocket." in told
    assert "no story" not in told.casefold()


def test_a_picked_try_on_is_planned_with_its_notes_and_other_ideas_with_theirs() -> None:
    story_notes = f"{plan_card.PICK_PICTURES_NOTE}\n{plan_card.SHOOTING_NOTE}"
    try_on_notes = f"{TRY_ON_PICK_PICTURES_NOTE}\n{TRY_ON_PLAN_NOTE}"

    story = plan_card._plan_guidance(None, [STORY])
    alone = plan_card._plan_guidance(None, [TRY_ON])
    mixed = plan_card._plan_guidance(None, [STORY, TRY_ON])

    assert story_notes in story and try_on_notes not in story
    assert f"\n{try_on_notes}" in alone
    assert plan_card.PICK_PICTURES_NOTE not in alone and plan_card.SHOOTING_NOTE not in alone
    assert f"{story_notes}\nFor “Try-on: the pocket”. {try_on_notes}" in mixed
