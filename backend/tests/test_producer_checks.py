"""The planning checks, driven through the chat. The producer's model is faked at the gateway
to read the page, plan the ad, make the person and call run_planning_checks, and each test
checks what the tool handed back, what was stored and what the checks' models were given."""

from collections.abc import Callable, Sequence
from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import Turn
from jobs.models import Job

from .conftest import (
    FACTS_OK,
    NO_CHOICES,
    PLAN,
    READABLE,
    broll,
    chat,
    facts_ok,
    handoffs,
    lines,
    paid_for,
    plan_with,
    recorded,
    results_of,
)
from .legacy_ads import filled_legacy_scene_fields, open_legacy_ad

# Each request commits on its own, as on the real server, and so does the producer's work.
pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def checking(
    fake_model: FakeModel,
    link: str,
    plan: dict[str, Any],
    *,
    target_seconds: int | None = None,
    reply: str = "Here's where your ad stands.",
    checks: bool = True,
    after_checks: Sequence[Turn | Callable[[], Turn]] = (),
) -> None:
    """Script the Producer to read `link` and open the stored `plan`,
    make the person and run the planning checks, then reply."""
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": target_seconds})]),
        open_legacy_ad(filled_legacy_scene_fields(plan)),
        turn(calls=[("create_person", {})]),
        *([turn(calls=[("run_planning_checks", NO_CHOICES)])] if checks else []),
        *after_checks,
        turn(says=reply),
    )
    fake_model.respond("check_page", READABLE)


def checking_again(fake_model: FakeModel) -> None:
    """Script the producer to run the automatic checks on the prepared plan."""
    fake_model.respond(
        "produce",
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(says="Here's where your ad stands."),
    )


def failing(scene: int, problem: str, *, passing: tuple[int, ...] = ()) -> dict[str, Any]:
    """What the fact check answers when `scene` gives the wrong price, and `passing` match."""
    return {
        "decision": "checked",
        "reason": f"The price in scene {scene} isn't the page's.",
        "question": None,
        "lines": [
            *facts_ok(*passing)["lines"],
            {
                "scene": scene,
                "verdict": "wrong",
                "wrong": "line",
                "problem": problem,
                "page_says": "$24.00",
            },
        ],
    }


# What a fact check is sent of a scene besides its line and what it shows: its overlay, and
# for the last scene the end card that plays after it.
NOTHING_ELSE_ON_SCREEN: dict[str, Any] = {
    "overlay": None,
    "end_card_line": None,
    "end_card_price": None,
}


def on_screen(overlay: str) -> dict[str, Any]:
    return {**NOTHING_ELSE_ON_SCREEN, "overlay": overlay}


def with_the_end_card(overlay: str | None = None) -> dict[str, Any]:
    return {
        "overlay": overlay,
        "end_card_line": PLAN["plan"]["end_card_line"],
        "end_card_price": PLAN["plan"]["end_card_price"],
    }


# --- Lines that fail the fact check ---------------------------------------------------------


@pytest.mark.without_end_card_rules
def test_the_producer_gets_fact_findings_without_rewriting_the_script(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    line = "Yours for $19.99, get the Stoneware Mug from our shop every day."
    draft = plan_with(
        "Meet the Stoneware Mug from Kiln & Co for tea every day.",
        "Holds 350 ml for your favourite hot and cold drinks every day.",
        line,
    )
    draft["plan"]["end_card_price"] = "$19.99"
    checking(fake_model, product_page_url, draft)
    fake_model.respond(
        "fact_check",
        failing(3, "The spoken price and end card say $19.99.", passing=(1, 2)),
    )

    say(f"Make an ad for {product_page_url}")

    (report,) = results_of("run_planning_checks")
    assert "Scene 3" in report
    assert "The spoken price and end card say $19.99." in report
    assert "The page says: $24.00" in report
    assert lines()[-1] == line
    assert Job.objects.get().end_card_price == "$19.99"
    assert "rewrite_line" not in paid_for()
    (sent,) = handoffs("fact_check")
    assert sent["product_colour"] == "sage-green"
    assert sent["lines"][-1]["end_card_price"] == "$19.99"


@pytest.mark.without_end_card_rules
def test_the_producer_can_fix_a_reported_fact_and_check_only_the_edited_scene(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    corrected = "Yours for $24.00, get the Stoneware Mug from our shop every day."

    def correct_scene() -> Turn:
        from .archived_cards import edit_scene_fields

        scene = Job.objects.get().scenes.get(number=2)
        return turn(
            calls=[
                ("edit_scene", {"scene": 2, "scene_plan": edit_scene_fields(scene, line=corrected)})
            ]
        )

    checking(
        fake_model,
        product_page_url,
        plan_with(
            "Meet the mug for your favourite drinks at home today every day.",
            "Yours for $19.99, get the Stoneware Mug from our shop every day.",
            "Get your Stoneware Mug today for your favourite tea at home each day.",
        ),
        after_checks=[
            correct_scene,
            turn(calls=[("run_planning_checks", NO_CHOICES)]),
        ],
    )
    fake_model.respond(
        "fact_check", failing(2, "The line says $19.99.", passing=(1, 3)), facts_ok(2)
    )

    say(product_page_url)

    report, passed = results_of("run_planning_checks")
    assert "Scene 2: The line says $19.99." in report
    assert "The page says: $24.00" in report
    assert ("problem", "Scene 2: The line says $19.99. The page says: $24.00") in recorded(
        api, session_id
    )
    assert not any("The line says $19.99." in text for _, text in chat(api, session_id))
    assert results_of("edit_scene")[-1].startswith("Changed the plan")
    assert passed.startswith("The checks passed.")
    first, second = handoffs("fact_check")
    assert [given["scene"] for given in first["lines"]] == [1, 2, 3]
    [edited] = second["lines"]
    assert (edited["scene"], edited["line"]) == (2, corrected)
    assert Job.objects.get().status == "ready_to_render"


@pytest.mark.without_end_card_rules
def test_a_saved_fact_finding_is_rechecked_when_the_owner_supplies_the_fact(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    line = "Yours for $19.99, get the Stoneware Mug from our shop every day."
    checking(
        fake_model,
        product_page_url,
        plan_with(
            "Meet the mug for your favourite drinks at home today every day.",
            line,
            "Get your Stoneware Mug today for your favourite tea at home each day.",
        ),
    )
    fake_model.respond("fact_check", failing(2, "The line says $19.99.", passing=(1, 3)))
    say(product_page_url)

    checking_again(fake_model)
    fake_model.respond("fact_check", facts_ok(2))
    say("The new sale price for the mug is $19.99 today.")

    assert results_of("run_planning_checks")[-1].startswith("The checks passed.")
    checked = handoffs("fact_check")[-1]
    assert [given["line"] for given in checked["lines"]] == [line]
    assert checked["conversation"][-1] == {
        "by": "user",
        "text": "The new sale price for the mug is $19.99 today.",
    }


@pytest.mark.parametrize("over_limit", [False, True])
def test_an_unchecked_scene_can_start_only_if_its_line_fits_one_clip(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], over_limit: bool
) -> None:
    from .test_one_agent_film import film

    checking(fake_model, product_page_url, PLAN, checks=False)
    say(product_page_url)
    if over_limit:
        # A pre-upgrade ad may already have a wide line, independently of the current checks.
        Job.objects.get().scenes.filter(number=2).update(line=" ".join(["word"] * 43))
    fake_model.respond(
        "produce",
        turn(calls=[film(2, seconds=6, examples=[1])]),
        turn(says="Done."),
    )

    say("Go on")

    (result,) = results_of("film")
    if over_limit:
        assert "The line takes more than 14 seconds to say." in result
        assert not Job.objects.get().scenes.get(number=2).steps.exists()
    else:
        assert result.startswith("Started filming scene 2")
    assert handoffs("fact_check") == []


# --- What is drawn on screen: overlays and the end card ---------------------------------------


def _plan_with_overlay(overlay: str, *, end_card_price: str = "$24.00") -> dict[str, Any]:
    plan = plan_with(
        "Meet the Stoneware Mug from Kiln & Co for tea every day.",
        "Holds 350 ml for your favourite hot and cold drinks every day.",
        "Yours for $24.00, get the Stoneware Mug from our shop every day.",
    )
    plan["plan"]["scenes"][1]["overlay"] = overlay
    plan["plan"]["end_card_price"] = end_card_price
    return plan


def test_the_fact_check_reads_each_overlay_and_the_end_card_with_the_last_scene(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    checking(fake_model, product_page_url, _plan_with_overlay("Holds 350 ml"))
    fake_model.respond("fact_check", FACTS_OK)

    say(f"Make an ad for {product_page_url}")

    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
    (sent,) = handoffs("fact_check")
    first, second, last = sent["lines"]
    assert (first["overlay"], second["overlay"], last["overlay"]) == (None, "Holds 350 ml", None)
    # The end card plays after the last scene: it is checked with that scene's line.
    assert (first["end_card_line"], first["end_card_price"]) == (None, None)
    assert (second["end_card_line"], second["end_card_price"]) == (None, None)
    assert (last["end_card_line"], last["end_card_price"]) == (
        "Hand-thrown, holds 350 ml, dishwasher safe.",
        "$24.00",
    )


def test_the_fact_check_reads_the_card_that_will_actually_be_drawn(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    from jobs.card_parts import CardParts, PartKind

    checking(fake_model, product_page_url, _plan_with_overlay("Holds 350 ml"))
    fake_model.respond("fact_check", FACTS_OK)
    say(product_page_url)
    job = Job.objects.get()
    card = CardParts.of(
        {
            PartKind.HEADLINE: {"text": "Guaranteed for life"},
            PartKind.SMALL_LINE: {"text": "Not shown", "shown": False},
            PartKind.PRICE: {"text": "$19.99", "old_price": "$24.00", "percent": 17},
        }
    ).record()
    Job.objects.filter(pk=job.pk).update(end_card=card)

    checking_again(fake_model)
    fake_model.respond("fact_check", failing(3, "The end card promises a lifetime guarantee."))
    say("Check the ad.")

    report = results_of("run_planning_checks")[-1]
    assert "Scene 3" in report and "lifetime guarantee" in report
    _, sent = handoffs("fact_check")
    (last,) = sent["lines"]
    assert last["end_card_line"].splitlines() == ["Guaranteed for life", "$24.00", "17% off"]
    assert last["end_card_price"] == "$19.99"
    job.refresh_from_db()
    assert job.end_card == card

    corrected = CardParts.of({PartKind.HEADLINE: {"text": "Stoneware Mug"}}).record()
    Job.objects.filter(pk=job.pk).update(end_card=corrected)
    checking_again(fake_model)
    fake_model.respond("fact_check", facts_ok(3))
    say("Check the edited card.")

    assert results_of("run_planning_checks")[-1].startswith("The checks passed.")
    (checked_again,) = handoffs("fact_check")[-1]["lines"]
    assert checked_again["end_card_line"] == "Stoneware Mug"


def test_an_edit_to_a_previously_checked_overlay_is_fact_checked(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    checking(
        fake_model,
        product_page_url,
        _plan_with_overlay("Holds 350 ml"),
        after_checks=[
            turn(calls=[("edit_scene", {"scene": 2, "overlay": "Holds 500 ml"})]),
            turn(calls=[("run_planning_checks", NO_CHOICES)]),
        ],
    )
    fake_model.respond("fact_check", FACTS_OK, failing(2, "The overlay says 500 ml."))

    say(product_page_url)

    assert "Scene 2: The overlay says 500 ml." in results_of("run_planning_checks")[-1]
    (overlay,) = handoffs("fact_check")[-1]["lines"]
    assert (overlay["scene"], overlay["overlay"]) == (2, "Holds 500 ml")


def test_an_overlay_the_producer_fixes_after_a_finding_is_checked_again(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    checking(
        fake_model,
        product_page_url,
        _plan_with_overlay("Holds 500 ml"),
        after_checks=[
            turn(calls=[("edit_scene", {"scene": 2, "overlay": "Holds 350 ml"})]),
            turn(calls=[("run_planning_checks", NO_CHOICES)]),
        ],
    )
    fake_model.respond(
        "fact_check",
        failing(2, "The overlay says 500 ml.", passing=(1, 3)),
        facts_ok(2),
    )

    say(f"Make an ad for {product_page_url}")

    assert "Scene 2: The overlay says 500 ml." in results_of("run_planning_checks")[0]
    assert results_of("run_planning_checks")[-1].startswith("The checks passed.")
    (checked_again,) = handoffs("fact_check")[-1]["lines"]
    assert (checked_again["scene"], checked_again["overlay"]) == (2, "Holds 350 ml")


# --- The script's length ---------------------------------------------------------------------


# The plan's lines of 12 words each play as clips of 5 seconds: each clip lasts its words at
# the fixed 2.8 words per second, plus 0.6 seconds, rounded up, at least 5. The 3-second end
# card follows them.
@pytest.mark.parametrize("target_seconds", [15, 17])
def test_a_script_no_more_than_3_seconds_over_its_target_fits(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], target_seconds: int
) -> None:
    checking(fake_model, product_page_url, PLAN, target_seconds=target_seconds)
    fake_model.respond("fact_check", FACTS_OK)

    say(f"Make a {target_seconds} second ad for {product_page_url}")

    (result,) = results_of("run_planning_checks")
    assert result.splitlines()[0] == (
        "The checks passed. Every line matches the product page, and the planned cuts fit your "
        f"{target_seconds}-second target. The ad is ready to render."
    )
    assert Job.objects.get().status == "ready_to_render"


def test_an_over_target_script_reports_the_duration_without_changing_the_plan(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    checking(fake_model, product_page_url, PLAN, target_seconds=12, checks=False)
    fake_model.respond("fact_check", FACTS_OK)

    say(product_page_url)
    before = scenes_now()
    checking_again(fake_model)
    say("Check this plan before making it.")

    (result,) = results_of("run_planning_checks")
    assert "18 seconds" in result and "6 seconds over the 12-second target" in result
    assert scenes_now() == before
    assert not {"shorten_script", "shorten_line", "lengthen_line"} & {
        request.purpose for request in fake_model.asked
    }
    assert any("6 seconds over" in text for _, text in recorded(api, session_id))
    assert not any(
        "6 seconds over" in text for role, text in chat(api, session_id) if role == "notice"
    )


def test_fact_and_target_findings_are_reported_together_and_music_can_continue(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    checking(
        fake_model,
        product_page_url,
        PLAN,
        target_seconds=11,
        after_checks=[turn(calls=[("create_music", {"mood": "calm warm piano"})])],
    )
    fake_model.respond("fact_check", failing(2, "The overlay is unsupported.", passing=(1, 3)))

    say(product_page_url)

    assert "Scene 2: The overlay is unsupported." in results_of("run_planning_checks")[-1]
    assert "7 seconds over the 11-second target" in results_of("run_planning_checks")[-1]
    assert "shorten_script" not in {request.purpose for request in fake_model.asked}
    assert results_of("create_music")[-1].startswith("Made the music")


# --- Scenes that show something while the line is said ---------------------------------------

POUR = "tea poured from a teapot into the mug"
# Each kind uses the fixed 2.5-word speaking speed.
SAID_OVER = "Hand-thrown, holds 350 ml, and dishwasher safe at home too every day."


def showing(shows: str) -> dict[str, Any]:
    """The mug plan, with its second scene showing `shows` while its line is said."""
    scenes = [
        {"line": "Meet the Stoneware Mug from Kiln & Co for tea every day."},
        broll({"line": SAID_OVER, "shows": shows}),
        {"line": "Yours for $24.00, get the Stoneware Mug from our shop every day."},
    ]
    return {**PLAN, "plan": {**PLAN["plan"], "scenes": scenes}}


def shows_wrong(
    problem: str, *, passing: tuple[int, ...] = (), wrong: str | None = "shows"
) -> dict[str, Any]:
    """What the fact check answers when what scene 2 shows isn't supported: with `wrong`
    "both", its line isn't either."""
    return {
        "decision": "checked",
        "reason": "Nothing supports what scene 2 shows.",
        "question": None,
        "lines": [
            *facts_ok(*passing)["lines"],
            {
                "scene": 2,
                "verdict": "wrong",
                "wrong": wrong,
                "problem": problem,
                "page_says": "The page doesn't mention it.",
            },
        ],
    }


def images_shown(purpose: str) -> list[list[str]]:
    """The label of each picture shown to each call for `purpose`, oldest first."""
    return [
        [image["label"] for image in images]
        for images in ModelCall.objects.filter(purpose=purpose)
        .order_by("created_at", "id")
        .values_list("images", flat=True)
    ]


def test_talking_scene_actions_are_checked_with_the_product_photos(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    checking(fake_model, product_page_url, PLAN)
    fake_model.respond("fact_check", FACTS_OK)

    say(f"Make an ad for {product_page_url}")

    assert images_shown("fact_check") == [["Photo 1"]]


# Each rule is tested in tests/test_check_answers.py; one case here goes through the chat.
@pytest.mark.parametrize(
    ("plan", "verdict", "told"),
    [
        pytest.param(
            PLAN,
            shows_wrong("The page doesn't mention tea.", passing=(1, 3), wrong=None),
            'A "wrong" line needs what is wrong',
            id="a talking scene's shows found wrong",
        ),
    ],
)
def test_a_fact_check_that_doesnt_say_which_part_of_the_scene_is_wrong_cant_be_used(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    plan: dict[str, Any],
    verdict: dict[str, Any],
    told: str,
) -> None:
    checking(fake_model, product_page_url, plan)
    # Told why and asked again, the check breaks the same rule again.
    fake_model.respond("fact_check", verdict, verdict)

    say(f"Make an ad for {product_page_url}")

    (failed,) = results_of("run_planning_checks")
    assert failed.startswith("Failed: a model's answer couldn't be used")
    assert told in failed
    assert "Planned length with the end card:" in failed
    assert Job.objects.get().scenes.filter(fact_checked=True).count() == 0


# --- A B-roll scene's details ----------------------------------------------------------------

USAGE = "tea poured in from a teapot"
RESULT = "the mug full of steaming tea"

# Scene 2 of `doing_a_job()`: the mug doing a job, which needs photo 2 for its glaze.
DOES_A_JOB: dict[str, Any] = {
    "line": SAID_OVER,
    "shows": POUR,
    "broll_kind": "does a job",
    "person_shown": "no face",
    "usage": USAGE,
    "result": RESULT,
    "needs": [{"what": "the glaze up close", "photos": [2]}],
}


def doing_a_job(**scene_2: Any) -> dict[str, Any]:
    """The mug plan, with its second scene showing the mug doing a job."""
    plan = showing(POUR)
    scenes = list(plan["plan"]["scenes"])
    scenes[1] = {**DOES_A_JOB, **scene_2}
    return {**plan, "plan": {**plan["plan"], "scenes": scenes}}


@pytest.mark.without_end_card_rules
def test_the_fact_check_reads_scene_details_and_reports_unsupported_use(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    problem = "The page doesn't say tea is poured in."
    checking(
        fake_model,
        product_page_url,
        doing_a_job(needs=[], scene_pictures=[{"number": 2, "for": "content"}]),
    )
    fake_model.respond("fact_check", shows_wrong(problem, passing=(1, 3)))

    say(f"Make an ad for {product_page_url}")

    (checked,) = handoffs("fact_check")
    assert checked["lines"][1] == {
        "scene": 2,
        "line": SAID_OVER,
        "shows": POUR,
        "usage": USAGE,
        "result": RESULT,
        **NOTHING_ELSE_ON_SCREEN,
    }
    assert images_shown("fact_check") == [["Photo 1", "Photo 2"]]
    assert f"Scene 2: {problem}" in results_of("run_planning_checks")[0]
    scene = Job.objects.get().scenes.get(number=2)
    assert (scene.shows, scene.usage, scene.result) == (POUR, USAGE, RESULT)


def scenes_now() -> list[tuple[str, str, str]]:
    """The plan's lines, actions and overlays in its current order."""
    return list(Job.objects.get().scenes.values_list("line", "shows", "overlay"))
