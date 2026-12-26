"""What the Ideas card fixes, accepts or refuses in the Producer's card, called directly.

The chat walk of a card (page read, the Producer's turns, the owner's answer) is in
test_plan_card.py. Here each case runs the card tool on an ad whose page is read, without the
chat around it, the way the Producer's loop runs it."""

from copy import deepcopy
from typing import Any, cast

import pytest

from agents import plan_card
from agents.loop import REFUSED, Refused
from agents.models import ToolCall
from chat.models import Message, Session
from jobs import pace, product_options
from jobs.models import Job, PlanCard, Product
from jobs.notices import warnings_for

from .conftest import shop_owner, shots_for
from .test_plan_card import (
    CARD,
    IDEAS,
    WHICH_STONE,
    _card_idea,
    _first_idea,
    _option_card,
    an_idea,
    at_length,
)

pytestmark = pytest.mark.django_db

STONES = ["Jade", "Rose quartz"]


@pytest.fixture
def ad() -> Job:
    """A draft ad whose product page is read, with one product photo and no options."""
    session = Session.objects.create(owner=shop_owner())
    Product.objects.create(
        session=session, product_url="https://shop.test/mug", page_html_key="pages/mug.html"
    )
    job = Job.start(session)
    job.product.photos.create(position=1, file="photos/mug.png")
    return job


def _sells(job: Job, options: list[str], *, photographed: dict[str, int] | None = None) -> None:
    """The page sells `options`; each photographed option ('all' for a picture of no single
    one) has a library picture of it, kept as the picker's labels are."""
    job.product.product_options = options
    job.product.save(update_fields=["product_options"])
    for option, number in (photographed or {}).items():
        job.product.library.create(
            number=number,
            file=f"library/{number}.png",
            source={"came_from": "page_photo", "photo": 1},
            option=product_options.kept_as(option, options),
        )


def _chat(job: Job) -> Session:
    assert job.session is not None
    return job.session


def _shown(job: Job, card: dict[str, Any]) -> str:
    """What the card tool answers the Producer, as its loop hands it back."""
    call = ToolCall.objects.create(
        session=_chat(job),
        job=job,
        agent="producer",
        tool="show_plan_card",
        call_id=f"call_{ToolCall.objects.count()}",
        arguments=card,
    )
    try:
        return str(plan_card.OneAgentShowPlanCard.model_validate(card).run(call))
    except Refused as refused:
        return f"{REFUSED} {refused} Nothing was done."


def _kinds(job: Job, kind: str) -> list[dict[str, str]]:
    return [warning for warning in warnings_for(_chat(job)) if warning["kind"] == kind]


def _saved(job: Job) -> dict[str, Any]:
    card: dict[str, Any] = PlanCard.objects.get(session=job.session).card
    return card


def _owner_view(job: Job) -> dict[str, Any]:
    """The card as the owner's chat shows it."""
    [card] = [
        message.plan_card
        for message in Message.objects.filter(session=job.session, plan_card__isnull=False)
    ]
    assert card is not None
    view: dict[str, Any] = plan_card.shown(card)
    return view


def _no_card_shown(job: Job) -> bool:
    return not Message.objects.filter(session=job.session, plan_card__isnull=False).exists()


def _assert_shown_without_changes(answer: str) -> None:
    assert answer.partition("\n\n")[0] == "The Ideas card is shown."
    assert "Code changed:" not in answer


def test_the_ideas_card_saves_the_length_step_before_the_agents_questions(ad: Job) -> None:
    _shown(
        ad,
        {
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
                },
            ],
        },
    )

    shown = _owner_view(ad)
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
    saved = _saved(ad)["questions"]
    assert saved[1] == expected
    # Each idea's length is its shots plus the end card's default, worked out by the app.
    assert [idea["seconds"] for idea in saved[0]["choices"]] == [18, 22, 27]
    assert [idea["shots"] for idea in saved[0]["choices"]] == [
        shots_for(seconds) for seconds in (18, 22, 27)
    ]


def test_a_first_shot_of_a_second_and_a_half_opens_the_idea(ad: Job) -> None:
    opener = [
        {
            **shots_for(15)[0],
            "shows": "A quick flash of steam.",
            "product_where": "Below the steam.",
            "seconds": 1.5,
        },
        *shots_for(15),
    ]
    _shown(ad, {**CARD, "ideas": [{**IDEAS[0], "shots": opener}, *IDEAS[1:]]})

    assert _owner_view(ad)["questions"][0]["choices"][0]["seconds"] == 17


def test_a_reference_ideas_difference_is_kept_and_returned_with_that_idea(ad: Job) -> None:
    difference = "A cut from the presenter to the mug replaces the split screen."
    copy = _card_idea(
        {**an_idea("Follow your video", kind="Reference ad"), "different_from_video": difference}
    )
    _shown(ad, {**CARD, "ideas": [IDEAS[0], copy, IDEAS[2]], "ideas_pick": 2})

    shown = _owner_view(ad)["questions"][0]
    assert shown["pick"] == 1
    assert [choice["different_from_video"] for choice in shown["choices"]] == ["", difference, ""]
    assert _saved(ad)["questions"][0]["choices"][1]["different_from_video"] == difference


def test_the_card_shows_a_different_idea_count_and_carries_the_ideas_guidance(ad: Job) -> None:
    _assert_shown_without_changes(_shown(ad, {**CARD, "ideas": IDEAS[:2]}))

    assert len(_owner_view(ad)["questions"][0]["choices"]) == 2
    for tool in (plan_card.ShowPlanCard, plan_card.OneAgentShowPlanCard):
        description = tool.model_json_schema()["properties"]["ideas"]["description"]
        assert description == plan_card.IDEAS_GUIDANCE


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
    change: dict[str, Any], fixes: list[str], shot_changes: dict[str, Any], ad: Job
) -> None:
    answer = _shown(ad, {**CARD, **change})

    assert answer.startswith("The Ideas card is shown. Code changed:")
    assert all(fix in answer for fix in fixes)
    assert len(_kinds(ad, "plan_card_adjusted")) == 1
    assert _owner_view(ad)["state"] == "open"
    saved = _saved(ad)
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
    ideas: list[dict[str, Any]], ad: Job
) -> None:
    _assert_shown_without_changes(_shown(ad, {**CARD, "ideas": ideas}))

    assert _owner_view(ad)["state"] == "open"
    assert not _kinds(ad, "plan_card_adjusted")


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
    change: dict[str, Any], problem: str, ad: Job
) -> None:
    refused = _shown(ad, {**CARD, **change})

    assert problem in refused and "Fix it and call it again" in refused
    assert len(_kinds(ad, "plan_card_invalid")) == 1
    assert _no_card_shown(ad)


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
    box: str, location: tuple[str | int, ...], problem: str, ad: Job
) -> None:
    card = deepcopy(CARD)
    boxes: Any = card
    for field in location:
        boxes = boxes[field]
    boxes[box] = "  " if location else ""

    refused = _shown(ad, card)

    assert refused.startswith(f"Refused: the card can't be shown: {problem}")
    assert _kinds(ad, "plan_card_invalid")
    assert _no_card_shown(ad)


def test_a_card_shows_with_blank_photo_boxes(ad: Job) -> None:
    card = deepcopy(CARD)
    card["ideas"][0]["shots"][0].update(starts_from_photo=" ", no_photo_because=" ")

    assert "The Ideas card is shown." in _shown(ad, card)


# What the owner's page is given of each idea.
OWNER_SEES = {
    "built_on",
    "different_from_video",
    "facts",
    "kind",
    "length_reason",
    "opens",
    "seconds",
    "sells",
    "shots",
    "title",
    "why",
}


def test_a_card_shows_product_shot_ideas_and_keeps_the_new_boxes_from_the_owner(ad: Job) -> None:
    card = deepcopy(CARD)
    card["pick_weighing"] = "PRIVATE weighing"
    no_story = ("buyer_moment", "belief", "change", "sentence", "story")
    for idea in card["ideas"]:
        idea.update(dict.fromkeys(no_story, "product shots, no story"))
        idea.update(
            two_pictures_test="PRIVATE test",
            story_shape="built",
            why_it_matters="PRIVATE reason",
            proof="PRIVATE proof",
        )
        for shot in idea["shots"]:
            del shot["starts_from_photo"]
            del shot["no_photo_because"]
            shot.update(line_on_screen="PRIVATE line", must_be_seen="PRIVATE list")
            shot.update(does_for_story="PRIVATE purpose", done_because="PRIVATE action")

    assert "The Ideas card is shown." in _shown(ad, card)

    view = _owner_view(ad)
    assert "PRIVATE" not in str(view) and "no story" not in str(view)
    for idea in view["questions"][0]["choices"]:
        assert idea.keys() == OWNER_SEES
        assert idea["shots"] == [
            {"shows": "A hand picks up the mug."},
            {"shows": "Steam rises from the coffee."},
        ]
    [first, *_] = _saved(ad)["questions"][0]["choices"]
    assert first["buyer_moment"] == "product shots, no story"
    assert first["story_shape"] == "built"
    assert first["proof"] == "PRIVATE proof"
    assert first["shots"][0]["must_be_seen"] == "PRIVATE list"
    assert first["shots"][0]["does_for_story"] == "PRIVATE purpose"
    assert first["shots"][0]["done_because"] == "PRIVATE action"
    assert "starts_from_photo" not in first["shots"][0]


def test_a_card_names_an_ineligible_picture_and_shows_the_idea(ad: Job) -> None:
    card = deepcopy(CARD)
    card["ideas"][0]["shots"][0].update(starts_from_photo=999, no_photo_because="")

    told = _shown(ad, card)

    assert "The Ideas card is shown." in told
    assert "Idea 1, shot 1: picture 999 is not a real picture of this product." in told
    assert _saved(ad)["questions"][0]["choices"][0]["shots"][0]["starts_from_photo"] == "999"
    assert "starts_from_photo" not in _owner_view(ad)["questions"][0]["choices"][0]["shots"][0]


def test_a_real_picture_for_another_option_is_still_a_real_picture(ad: Job) -> None:
    _sells(ad, STONES, photographed={"Jade": 1, "Rose quartz": 2})
    ad.product.library.update(
        kind="side", side="front", alone="yes", colour="green", label="A mug."
    )
    ad.product_option = "Jade"
    ad.save(update_fields=["product_option"])
    card = deepcopy(CARD)
    card["ideas"][0]["shots"][0]["starts_from_photo"] = "2"

    told = _shown(ad, card)

    assert "The Ideas card is shown." in told
    assert "picture 2 is not a real picture" not in told


def test_a_card_names_blank_special_shots_before_other_ideas_reasons_or_shots(ad: Job) -> None:
    card = deepcopy(CARD)
    card["ideas"][0]["reason_seen"] = " "
    card["ideas"][0]["shots"][0]["product_where"] = " "
    card["ideas"][1]["special_shot"] = " "

    assert "idea 2, 'Fits the cup holder', has a blank special_shot box." in _shown(ad, card)


def test_a_card_accepts_private_boxes_without_judging_their_words(ad: Job) -> None:
    card = deepcopy(CARD)
    card.update(want="x", special="x", buyers="x", buy_reasons="x")
    for idea in card["ideas"]:
        idea.update(story="x", special_shot="x", reason_seen="x")
        for shot in idea["shots"]:
            shot.update(
                product_where="x",
                differs_from_before="x",
                starts_from_photo="x",
                no_photo_because="x",
            )

    _shown(ad, card)

    saved = _saved(ad)
    assert [saved[box] for box in ("want", "special", "buyers", "buy_reasons")] == ["x"] * 4
    assert "want" not in _owner_view(ad)
    for idea in saved["questions"][0]["choices"]:
        assert idea["story"] == idea["special_shot"] == idea["reason_seen"] == "x"
        assert all(
            shot["product_where"]
            == shot["differs_from_before"]
            == shot["starts_from_photo"]
            == shot["no_photo_because"]
            == "x"
            for shot in idea["shots"]
        )


def test_default_title_on_a_page_with_no_options_shows_the_card_in_one_call(ad: Job) -> None:
    shown = _shown(ad, {**CARD, "option_named": "Default Title"})

    assert "The Ideas card is shown." in shown
    assert (
        "option_named was 'Default Title', which is not one of the page's product options "
        "(the page sells no options), so the card decides no option and every product photo "
        "stays usable"
    ) in shown
    assert not _kinds(ad, "plan_card_invalid")
    assert len(_kinds(ad, "plan_card_adjusted")) == 1
    assert _saved(ad)["option_named"] == ""


def test_an_option_named_that_the_page_does_not_sell_is_dropped_and_the_card_shows(
    ad: Job,
) -> None:
    _sells(ad, STONES, photographed={"Jade": 1, "Rose quartz": 2})
    written = 'Jade pendant 18"'

    shown = _shown(ad, _option_card(None, written))

    assert "The Ideas card is shown." in shown
    assert (
        f"option_named was {written!r}, which is not one of the page's product options "
        "(Jade; Rose quartz), so the card decides no option and every product photo stays usable"
    ) in shown
    assert not _kinds(ad, "plan_card_invalid")
    assert len(_kinds(ad, "plan_card_adjusted")) == 1
    # A card that decides no option narrows no photo when answered (test_plan_card.py,
    # test_a_page_with_multiple_options_needs_no_fixed_option_question).
    assert _saved(ad)["option_named"] == ""


def test_an_unknown_option_named_beside_an_option_question_leaves_the_question_to_set_it(
    ad: Job,
) -> None:
    _sells(ad, STONES, photographed={"Jade": 1, "Rose quartz": 2})

    shown = _shown(ad, _option_card(WHICH_STONE, 'Jade pendant 18"'))

    assert "only 'Which stone?' sets it; option_named was cleared" in shown
    assert "the card decides no option" not in shown
    assert not _kinds(ad, "plan_card_invalid")
    saved = _saved(ad)
    assert saved["option_named"] == ""
    [stone] = [q for q in saved["questions"] if q["asks"] == "Which stone?"]
    assert stone["product_options"] == ["Jade", "Rose quartz", "all"]


def test_a_choice_whose_option_the_page_does_not_sell_narrows_nothing(ad: Job) -> None:
    _sells(ad, STONES, photographed={"Jade": 1, "Rose quartz": 2})
    question = {
        "asks": "Which stone?",
        "choices": ["Jade", "Rose quartz 18 inch"],
        "product_options": ["Jade", "Rose quartz 18 inch"],
        "pick": 1,
    }

    shown = _shown(ad, _option_card(question))

    assert "The Ideas card is shown." in shown
    assert (
        "question 1's product option names 'Rose quartz 18 inch' are not the page's product "
        "options (Jade; Rose quartz), so a choice with such a name uses 'all' and every product "
        "photo stays usable for it"
    ) in shown
    assert not _kinds(ad, "plan_card_invalid")
    assert _owner_view(ad)["questions"][2]["choices"] == ["Jade", "Rose quartz 18 inch"]
    # Answering 'all' narrows nothing and 'Jade' narrows to jade (test_plan_card.py,
    # test_all_of_the_options_narrows_nothing and the two-options test).
    [stone] = [q for q in _saved(ad)["questions"] if q["asks"] == "Which stone?"]
    assert stone["product_options"] == ["Jade", "all"]


def test_an_option_list_that_does_not_match_the_choices_is_dropped_and_the_card_shows(
    ad: Job,
) -> None:
    _sells(ad, STONES, photographed={"Jade": 1, "Rose quartz": 2})
    question = {
        "asks": "Which stone?",
        "choices": ["Jade", " ", "Rose quartz"],
        "product_options": ["Jade", "Rose quartz"],
        "pick": 1,
    }
    blank = {"asks": " ", "choices": ["Yes", "No"], "pick": 1, "product_options": None}

    shown = _shown(ad, {**CARD, "questions": [blank, question]})

    assert "Code changed:" in shown and "The Ideas card is shown." in shown
    assert (
        "question 2 gave 2 product options for 3 choices, so its option list was dropped and "
        "it asks in plain choices that set no option"
    ) in shown
    assert not _kinds(ad, "plan_card_invalid")
    assert len(_kinds(ad, "plan_card_adjusted")) == 1
    [stone] = [q for q in _saved(ad)["questions"] if q["asks"] == "Which stone?"]
    assert stone["choices"] == ["Jade", "Rose quartz"] and "product_options" not in stone


@pytest.mark.parametrize("singleton", [False, True])
def test_fixing_option_questions_keeps_the_first_and_drops_blank_choices_with_their_options(
    ad: Job, singleton: bool
) -> None:
    _sells(ad, STONES, photographed={"Jade": 1, "Rose quartz": 2})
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

    answer = _shown(ad, {**CARD, "questions": [first, second], "option_named": "all"})

    assert "question 1's blank choices were dropped" in answer
    assert "only 'Which material?' sets it" in answer
    saved = _saved(ad)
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
    assert _owner_view(ad)["state"] == "open"


@pytest.mark.parametrize("named", [False, True], ids=["question choice", "decided option"])
def test_the_ideas_card_checks_which_versions_are_in_the_photos(ad: Job, named: bool) -> None:
    _sells(ad, [*STONES, "Set of two"], photographed={"Jade": 1, "Rose quartz": 2})
    choices = {
        "asks": "Which version should we feature?",
        "choices": ["Set of two in jade", "One in rose quartz"],
        "product_options": ["Set of two", "Rose quartz"],
        "pick": 1,
    }
    wrong = _option_card(None, "Set of two") if named else _option_card(choices)
    corrected = (
        _option_card(None, "jade")
        if named
        else _option_card({**choices, "product_options": ["jade", "Rose quartz"]})
    )

    refusal = _shown(ad, wrong)

    assert refusal.startswith("Refused:")
    assert all(option in refusal for option in ("Set of two", "Jade", "Rose quartz"))
    assert "pack" in refusal and "choice" in refusal
    assert len(_kinds(ad, "plan_card_invalid")) == 1
    assert not PlanCard.objects.filter(session=ad.session).exists()
    assert _no_card_shown(ad)

    assert _shown(ad, corrected).startswith("The Ideas card is shown")
    stored = _saved(ad)
    if named:
        assert stored["option_named"].casefold() == "jade"
    else:
        assert _owner_view(ad)["questions"][2]["choices"] == choices["choices"]
        assert stored["questions"][2]["product_options"][0].casefold() == "jade"


@pytest.mark.parametrize(
    ("options", "photographed"),
    [(["Jade", "Rose quartz", "Onyx", "Opal"], {}), (["Jade"], {"Jade": 1})],
    ids=["no photo labelled", "a single option"],
)
def test_no_options_block_without_a_labelled_photo_or_a_second_option(
    options: list[str], photographed: dict[str, int], ad: Job
) -> None:
    _sells(ad, options, photographed={**photographed, "all": 9})

    assert product_options.in_the_photos(ad.product) == ""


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


def test_a_plan_with_a_scene_of_unknown_length_has_no_own_length() -> None:
    from agents.plan_tools import _plan_seconds

    timed = _SceneSeconds(5), _SceneSeconds(6.6)
    assert _plan_seconds(cast(Any, timed)) == 15  # 11.6 + 3.4 end card
    assert _plan_seconds(cast(Any, (*timed, _SceneSeconds(None)))) is None
    assert _plan_seconds(()) is None


class _SceneSeconds:
    def __init__(self, seconds: float | None) -> None:
        self.seconds = seconds


def _handed_over(idea: dict[str, Any]) -> str:
    """What the plan step is told of a picked idea."""
    return plan_card._idea_detail(idea, whole_ad=True, special="")


def _saved_idea(ad: Job, idea_boxes: dict[str, Any], shot_boxes: dict[str, Any]) -> dict[str, Any]:
    """The first idea as the card saves it, with these boxes written on it and its first shot."""
    card = deepcopy(CARD)
    card["ideas"][0].update(idea_boxes)
    card["ideas"][0]["shots"][0].update(shot_boxes)
    assert "The Ideas card is shown." in _shown(ad, card)
    idea: dict[str, Any] = _saved(ad)["questions"][0]["choices"][0]
    return idea


def test_a_picked_idea_hands_over_what_is_missed_why_to_buy_and_what_each_shot_does(
    ad: Job,
) -> None:
    boxes = {
        "why_it_matters": "Her coffee is cold again.",
        "proof": "Steam still rises at noon, as in picture 7. $30.",
        "change": "The grey desk at dawn, then a warm lamp on the late shift.",
        "story_shape": "built",
    }
    shot = {
        "does_for_story": "Shows her giving up on the cup.",
        "done_because": "She drinks it and types on.",
    }

    idea = _saved_idea(ad, boxes, shot)
    told = _handed_over(idea)

    for written in (*boxes.values(), *shot.values()):
        assert written.rstrip(".") in told
    assert "(part:" not in told
    assert told.count(plan_card.STORY_SCENES_NOTE) == 1
    assert told.count(plan_card.STORY_SHOTS_NOTE) == 1
    [plan] = [q for q in _owner_view(ad)["questions"] if q["key"] == "plan"]
    shown = str(plan["choices"][0])
    boxes.pop("story_shape")  # Its word is also in the owner's built_on key.
    assert not [box for box in (*boxes.values(), *shot.values()) if box in shown]


def test_a_card_saved_with_the_older_boxes_loads_with_them() -> None:
    idea = {**CARD["ideas"][0], "swap": "A plain cup would let it go cold."}
    boxes = {"part": "the change", "different_at_end": "The coffee is hot."}
    idea["shots"] = [{**shot, **boxes} for shot in idea["shots"]]

    loaded = plan_card.OneAgentIdea.model_validate(idea)

    assert loaded.swap == idea["swap"]
    assert [shot.part for shot in loaded.shots] == ["the change"] * len(loaded.shots)
    assert loaded.shots[0].different_at_end == "The coffee is hot."


def _bare_idea(idea_boxes: dict[str, Any], shot_boxes: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": "Still hot",
        "kind": "Original",
        "seconds": 20,
        "built_on": "Hot coffee.",
        "opens": "She reaches for her cup.",
        "why_it_matters": "Her coffee is cold again.",
        **idea_boxes,
        "shots": [{"shows": "She drinks.", "done_because": "She types on.", **shot_boxes}],
    }


@pytest.mark.parametrize(
    ("idea_boxes", "shot_boxes", "older"),
    [
        ({"swap": "A plain cup would let it go cold."}, {}, True),
        ({}, {"part": "the change"}, True),
        ({}, {"different_at_end": "The coffee is hot."}, True),
        ({}, {}, False),
        (
            {"swap": "A plain cup would let it go cold."},
            {"part": "the change", "does_for_story": "Shows her giving up on the cup."},
            False,
        ),
    ],
    ids=["swap", "part", "different-at-end", "none-of-them", "with-the-new-box-too"],
)
def test_a_box_that_left_the_form_marks_an_older_idea_unless_the_new_box_is_written(
    idea_boxes: dict[str, str], shot_boxes: dict[str, str], older: bool
) -> None:
    told = _handed_over(_bare_idea(idea_boxes, shot_boxes))

    assert (plan_card.OLD_STORY_SHOTS_NOTE in told) is older
    assert (plan_card.STORY_SHOTS_NOTE in told) is not older
    assert (plan_card.STORY_SCENES_NOTE in told) is not older
    if not older:
        assert "(part:" not in told


@pytest.mark.parametrize(
    "boxes",
    [
        dict.fromkeys(("why_it_matters", "proof"), "product shots, no story"),
        dict.fromkeys(("why_it_matters", "proof"), "'Product shots, no story.'"),
        {
            "story_shape": "product shots",
            "why_it_matters": "No story: product shots.",
            "proof": "No story: product shots.",
        },
    ],
    ids=["as-asked", "in-quotes", "by-its-shape"],
)
def test_a_product_shot_idea_hands_over_no_story(boxes: dict[str, str]) -> None:
    told = _handed_over(_bare_idea(boxes, {}))

    assert "no story" not in told.casefold()
    assert plan_card.STORY_SCENES_NOTE not in told


@pytest.mark.parametrize(
    ("idea_boxes", "shot_boxes"),
    [
        ({}, {}),
        ({"why_it_matters": "none", "proof": "None."}, {"done_because": "none"}),
    ],
    ids=["saved-without-them", "written-as-none"],
)
def test_an_idea_without_the_shape_boxes_hands_over_nothing_new(
    ad: Job, idea_boxes: dict[str, str], shot_boxes: dict[str, str]
) -> None:
    idea = _saved_idea(ad, idea_boxes, shot_boxes)
    before = deepcopy(idea)
    for box in ("two_pictures_test", "story_shape", "why_it_matters", "proof"):
        before.pop(box, None)
    for shot in before["shots"]:
        for box in ("part", "different_at_end", "done_because"):
            shot.pop(box, None)

    told = _handed_over(idea)

    assert told == _handed_over(before)
    assert plan_card.STORY_SHOTS_NOTE not in told


@pytest.mark.parametrize("label", ["", "none", "product shots, no story"])
def test_a_label_off_the_short_list_is_left_empty_and_the_card_still_shows(
    ad: Job, label: str
) -> None:
    idea = _saved_idea(ad, {"story_shape": label}, {"part": label})

    assert idea.get("story_shape") is None
    assert idea["shots"][0].get("part") is None
