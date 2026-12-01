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
from jobs.planning import KEEPS_THE_HOOK, KEEPS_THE_LAST_SCENE

from .conftest import (
    FACTS_OK,
    NO_CHOICES,
    PLAN,
    READABLE,
    a_plan_with,
    broll,
    broll_labels,
    chat,
    facts_ok,
    handoffs,
    lines,
    paid_for,
    plan_with,
    recorded,
    results_of,
)
from .test_producer_plan import current_plan

# Each request commits on its own, as on the real server, and so does the producer's work.
pytestmark = [pytest.mark.django_db(transaction=True)]


def checking(
    fake_model: FakeModel,
    link: str,
    plan: dict[str, Any],
    *,
    target_seconds: int | None = None,
    reply: str = "Here's where your ad stands.",
    checks: bool = True,
    after_checks: Sequence[Turn] = (),
) -> None:
    """Script the producer to read `link`, plan the ad with the planner answering `plan`,
    make the person and run the planning checks, then reply."""
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": target_seconds})]),
        turn(calls=[("plan_ad", {})]),
        turn(calls=[("create_person", {})]),
        *([turn(calls=[("run_planning_checks", NO_CHOICES)])] if checks else []),
        *after_checks,
        turn(says=reply),
    )
    fake_model.respond("check_page", READABLE)
    fake_model.respond("plan_ad", current_plan(plan))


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
    checking(
        fake_model,
        product_page_url,
        plan_with(
            "Meet the mug for your favourite drinks at home today every day.",
            "Yours for $19.99, get the Stoneware Mug from our shop every day.",
            "Get your Stoneware Mug today for your favourite tea at home each day.",
        ),
        after_checks=[
            turn(calls=[("edit_scene", {"scene": 2, "line": corrected})]),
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
    checking(fake_model, product_page_url, PLAN, checks=False)
    say(product_page_url)
    if over_limit:
        # A pre-upgrade ad may already have a wide line, independently of the current checks.
        Job.objects.get().scenes.filter(number=2).update(line=" ".join(["word"] * 43))
    fake_model.respond(
        "produce",
        turn(
            calls=[
                ("start_scene_agent", {"scene": 2, "instruction": "Film it.", "quotes": ["Go on"]})
            ]
        ),
        turn(says="Done."),
    )

    say("Go on")

    (result,) = results_of("start_scene_agent")
    if over_limit:
        assert "Scene 2 cannot be filmed in one clip" in result
        assert "The line takes more than 14 seconds to say." in result
        assert not Job.objects.get().scenes.get(number=2).steps.exists()
    else:
        assert result.startswith("Started scene 2's agent")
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
        "The checks passed. Every line matches the product page, and the whole clips fit your "
        f"{target_seconds}-second target. The ad is ready to render."
    )
    assert Job.objects.get().status == "ready_to_render"


@pytest.mark.parametrize("target", [6, 12])
def test_an_over_target_script_is_shortened_then_kept_longer_without_a_question(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    target: int,
) -> None:
    checking(fake_model, product_page_url, PLAN, target_seconds=target)
    fake_model.respond("fact_check", FACTS_OK)
    unchanged = {
        "lines": [
            {"scene": n, "line": scene["line"]} for n, scene in enumerate(PLAN["plan"]["scenes"], 1)
        ]
    }
    fake_model.respond("shorten_script", unchanged, unchanged)

    say(product_page_url)

    assert results_of("run_planning_checks")[-1].startswith("The checks passed.")
    assert paid_for().count("shorten_script") == 2
    assert not results_of("ask_owner")
    expected = (
        f"Your ad is about 18 seconds, longer than your {target}-second "
        "target after shortening; I've kept it at this length."
    )
    assert [(role, text) for role, text in chat(api, session_id) if text == expected] == [
        ("notice", expected)
    ]
    assert ("info", expected) in recorded(api, session_id)
    assert Job.objects.get().status == "ready_to_render"

    # Another owner note or a worker continuing later must not reopen this decision.
    fake_model.respond(
        "produce", turn(calls=[("run_planning_checks", NO_CHOICES)]), turn(says="Continuing.")
    )
    say("Continue")
    assert results_of("run_planning_checks")[-1].startswith("The checks passed.")
    assert paid_for().count("shorten_script") == 2
    assert sum(text == expected for _, text in chat(api, session_id)) == 1

    changed_line = "It holds 350 ml for your favourite hot drinks, and is dishwasher safe at home."
    changed = {
        "lines": [
            {"scene": row["scene"], "line": changed_line if row["scene"] == 2 else row["line"]}
            for row in unchanged["lines"]
        ]
    }
    fake_model.respond("shorten_script", changed, changed)
    fake_model.respond("fact_check", facts_ok(2))
    fake_model.respond(
        "produce",
        turn(calls=[("edit_scene", {"scene": 2, "line": changed_line})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(says="The updated script is ready."),
    )
    say("Add that it is dishwasher safe to scene 2.")
    assert results_of("run_planning_checks")[-1].startswith("The checks passed.")
    assert paid_for().count("shorten_script") == 4
    updated = (
        f"Your ad is about 18 seconds, longer than your {target}-second "
        "target after shortening; I've kept it at this length."
    )
    assert sum(text == updated for _, text in chat(api, session_id)) == 1


@pytest.fixture
def over_target(fake_model: FakeModel, product_page_url: str, say: Callable[..., None]) -> None:
    """A chat with a 20-second plan (its clips and end card) and an 11-second target, ready
    for automatic checks."""
    checking(
        fake_model,
        product_page_url,
        PLAN,
        target_seconds=11,
        reply="The plan is ready to check.",
        checks=False,
    )
    fake_model.respond("fact_check", FACTS_OK)
    say(f"Make an 11 second ad for {product_page_url}")


def test_reported_facts_do_not_keep_an_older_plan_from_fitting_its_timing_and_making_music(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    checking(
        fake_model,
        product_page_url,
        PLAN,
        target_seconds=11,
        after_checks=[turn(calls=[("create_music", {"mood": "calm warm piano"})])],
    )
    draft = PLAN["plan"]["scenes"]
    unchanged = {"lines": [{"scene": n, "line": scene["line"]} for n, scene in enumerate(draft, 1)]}
    fake_model.respond("shorten_script", unchanged, unchanged)
    fake_model.respond("fact_check", failing(2, "The overlay is unsupported.", passing=(1, 3)))

    say(product_page_url)

    assert "Scene 2: The overlay is unsupported." in results_of("run_planning_checks")[-1]
    assert paid_for().count("shorten_script") == 2
    assert results_of("create_music")[-1].startswith("Made the music")


def test_an_over_target_script_is_rewritten_and_its_new_lines_checked(
    fake_model: FakeModel, over_target: None, say: Callable[..., None]
) -> None:
    checking_again(fake_model)
    # Keep the first line and shorten the remainder to fit the target.
    fake_model.respond(
        "shorten_script",
        {
            "lines": [
                {"scene": 1, "line": PLAN["plan"]["scenes"][0]["line"]},
                {
                    "scene": 3,
                    "line": "Yours for $24.00 from Kiln & Co, for drinks at home every day.",
                },
            ]
        },
    )
    fake_model.respond("fact_check", facts_ok(2))

    say("Shorten it")

    assert results_of("run_planning_checks")[-1].startswith("The checks passed.")
    assert lines() == [
        PLAN["plan"]["scenes"][0]["line"],
        "Yours for $24.00 from Kiln & Co, for drinks at home every day.",
    ]
    (sent,) = handoffs("shorten_script")
    # Eleven seconds plus the three allowed over, less the 3-second end card and 1.6 seconds for
    # each of the 3 clips (0.6 after its line, and its rounding up), at 2.8 words per second.
    assert (sent["target_seconds"], sent["most_words"]) == (11, 17)
    # The unchanged first line passed before, so only the new second line is checked.
    assert handoffs("fact_check")[1]["lines"] == [
        {
            "scene": 2,
            "line": "Yours for $24.00 from Kiln & Co, for drinks at home every day.",
            "shows": PLAN["plan"]["scenes"][2]["shows"],
            "usage": None,
            "result": None,
            **with_the_end_card("$24.00"),
        }
    ]


def test_a_shortened_scene_keeps_its_part_of_the_script(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    parts = ["hook", "result", "call to action"]
    scenes = [
        {**scene, "part": part} for scene, part in zip(PLAN["plan"]["scenes"], parts, strict=True)
    ]
    checking(
        fake_model,
        product_page_url,
        a_plan_with(scenes=scenes),
        target_seconds=8,
        reply="The plan is ready to check.",
        checks=False,
    )
    fake_model.respond("fact_check", FACTS_OK)
    say(f"Make a 10 second ad for {product_page_url}")
    checking_again(fake_model)
    fake_model.respond(
        "shorten_script",
        {
            "lines": [
                {"scene": 1, "line": PLAN["plan"]["scenes"][0]["line"]},
                {
                    "scene": 3,
                    "line": "Yours for $24.00 from Kiln & Co, for drinks at home every day.",
                },
            ]
        },
    )
    fake_model.respond("fact_check", facts_ok(2))

    say("Shorten it")

    assert list(Job.objects.get().scenes.values_list("number", "part")) == [
        (1, "hook"),
        (2, "call to action"),
    ]


@pytest.mark.parametrize(
    ("kept", "second_states"),
    [
        pytest.param((1, 3, 4, 5), [False, False, True, False], id="both ways kept"),
        pytest.param((1, 2, 4, 5), [False, False, False, False], id="the first way dropped"),
    ],
)
@pytest.mark.without_end_card_rules
def test_a_shortened_second_state_stays_one_while_the_first_plays_just_before_it(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    kept: tuple[int, ...],
    second_states: list[bool],
) -> None:
    sip = {
        "line": "Sip hot tea from it on a cold and rainy morning each day.",
        "shows": "a hand lifts it",
    }
    chill = {"line": "Or fill it with ice and cold brew on a summer day.", "shows": "ice drops in"}
    scenes = [
        {"line": "Meet the Stoneware Mug from Kiln & Co for tea every day."},
        {"line": "It's hand-thrown in a small studio by one local potter every day."},
        broll(sip),
        broll({**chill, "second_state": True}),
        {"line": "Yours for $24.00, get the Stoneware Mug from our shop every day."},
    ]
    checking(
        fake_model,
        product_page_url,
        a_plan_with(scenes=scenes),
        target_seconds=8,
        reply="Your script runs over. Shorten it, or keep it longer?",
    )
    fake_model.respond("fact_check", facts_ok(1, 2, 3, 4, 5))
    say(f"Make a 10 second ad for {product_page_url}")
    checking_again(fake_model)
    fake_model.respond(
        "shorten_script",
        {"lines": [{"scene": number, "line": scenes[number - 1]["line"]} for number in kept]},
    )

    say("Shorten it")

    assert list(Job.objects.get().scenes.values_list("second_state", flat=True)) == (second_states)


def test_shortening_is_told_to_keep_the_hook_and_the_call_to_action(
    fake_model: FakeModel, over_target: None, say: Callable[..., None]
) -> None:
    # Shortening could drop the hook or the call to action scene.
    told: list[str] = []

    def shorten(request: Any) -> dict[str, Any]:
        told.append(request.instructions)
        return {
            "lines": [
                {"scene": 1, "line": PLAN["plan"]["scenes"][0]["line"]},
                {
                    "scene": 3,
                    "line": "Yours for $24.00 from Kiln & Co, for drinks at home every day.",
                },
            ]
        }

    checking_again(fake_model)
    fake_model.answer_unscripted("shorten_script", shorten)
    fake_model.respond("fact_check", facts_ok(2))

    say("Shorten it")

    (instructions,) = told
    assert KEEPS_THE_HOOK in instructions
    assert KEEPS_THE_LAST_SCENE in instructions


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


def rechecked() -> list[list[dict[str, Any]]]:
    """The lines handed to each fact check after the first, oldest first."""
    return [handoff["lines"] for handoff in handoffs("fact_check")[1:]]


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


# --- A line too long for one scene -----------------------------------------------------------


# Forty words exceed the 35-word maximum.
TOO_LONG = " ".join(["Hand-thrown and dishwasher safe, it holds 350 ml."] * 5)
# Thirty-nine words: just under 14 seconds at the fixed speaking speed.
LONGEST = " ".join(["tea"] * 39)


# Ten words meet the four-second minimum for either kind.
SHORTENED = "Hand-thrown and dishwasher safe, it holds 350 ml at home every day."


# The B-roll scene of a plan whose second scene is talking.
BROLL_3 = "It's hand-thrown in a small studio by one local potter every day."


def scene_2_saying(line: str, *, shows: str | None = None) -> dict[str, Any]:
    """The mug plan with scene 2 saying `line`, over what it `shows` if anything."""
    plan = plan_with(
        "Meet the Stoneware Mug from Kiln & Co for tea every day.",
        line,
        "Yours for $24.00, get the Stoneware Mug from our shop every day.",
    )
    scenes = plan["plan"]["scenes"]
    if shows is None:
        # A talking middle scene is one she talks in while using the product, and the ad's
        # B-roll plays before the last scene, which is always talking.
        scenes[1].update(kind="talking", talking_style="talking while doing it")
        scenes.insert(2, broll({"line": BROLL_3, "shows": "A hand lifts the mug at angle 3"}))
    else:
        scenes[1] = broll({**scenes[1], "shows": shows})
    return plan


# Both scene kinds allow 39 words, or 14 seconds at 2.8 words a second.
@pytest.mark.parametrize(
    ("shows", "most_words"),
    [pytest.param(None, 39, id="talking"), pytest.param(POUR, 39, id="B-roll")],
)
@pytest.mark.without_end_card_rules
def test_a_line_too_long_for_one_scene_is_shortened_to_the_most_words_and_checked_again(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    shows: str | None,
    most_words: int,
) -> None:
    # Scene 2 exceeds the same 39-word limit for either kind.
    plan = scene_2_saying(TOO_LONG, shows=shows)
    checking(fake_model, product_page_url, plan)
    fake_model.respond(
        "fact_check", facts_ok(*range(1, len(plan["plan"]["scenes"]) + 1)), facts_ok(2)
    )
    fake_model.respond("shorten_line", {"line": SHORTENED})

    say(f"Make an ad for {product_page_url}")

    closer = "Yours for $24.00, get the Stoneware Mug from our shop every day."
    broll_3 = [] if shows else [BROLL_3]
    assert lines() == [
        "Meet the Stoneware Mug from Kiln & Co for tea every day.",
        SHORTENED,
        *broll_3,
        closer,
    ]
    # The shortener is told the most words the line may have, and handed the whole script
    # with what each scene shows.
    (sent,) = handoffs("shorten_line")
    assert (sent["scene"], sent["most_words"]) == (2, most_words)
    assert sent["script"] == [
        {
            "scene": 1,
            "line": "Meet the Stoneware Mug from Kiln & Co for tea every day.",
            "shows": "The presenter displays the mug from angle 1",
            "usage": None,
            "result": None,
            **NOTHING_ELSE_ON_SCREEN,
        },
        {
            "scene": 2,
            "line": TOO_LONG,
            "shows": shows or "The presenter displays the mug from angle 2",
            "usage": None,
            "result": None,
            **NOTHING_ELSE_ON_SCREEN,
        },
        *[
            {
                "scene": 3,
                "line": BROLL_3,
                "shows": "A hand lifts the mug at angle 3",
                "usage": None,
                "result": None,
                **NOTHING_ELSE_ON_SCREEN,
            }
            for _ in broll_3
        ],
        {
            "scene": 3 + len(broll_3),
            "line": closer,
            "shows": f"The presenter displays the mug from angle {3 + len(broll_3)}",
            "usage": None,
            "result": None,
            **with_the_end_card(),
        },
    ]
    # The shortened line is fact checked again, with what its scene shows.
    assert rechecked() == [
        [
            {
                "scene": 2,
                "line": SHORTENED,
                "shows": shows or "The presenter displays the mug from angle 2",
                "usage": None,
                "result": None,
                **NOTHING_ELSE_ON_SCREEN,
            }
        ]
    ]


def test_a_shortened_last_line_that_drops_the_brand_is_asked_again(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    # The casual ask keeps the brand through shortening too (Julian, Nov 8 2026).
    scenes = [dict(scene) for scene in PLAN["plan"]["scenes"]]
    scenes[2]["line"] = "From Kiln & Co. " + TOO_LONG
    checking(fake_model, product_page_url, a_plan_with(scenes=scenes))
    fake_model.respond("fact_check", FACTS_OK, facts_ok(3))
    kept = "Honestly, it holds 350 ml. Yours for $24.00 from Kiln & Co today."
    fake_model.respond("shorten_line", {"line": SHORTENED}, {"line": kept})

    say(f"Make an ad for {product_page_url}")

    asked = [request for request in fake_model.asked if request.purpose == "shorten_line"]
    assert len(asked) == 2
    assert (
        'The last scene\'s line must say the brand, "Kiln & Co", in its casual ask.'
        in asked[1].instructions
    )
    assert lines()[-1] == kept


@pytest.fixture
def asked_for_a_shorter_line(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    """Scene 2 is still too long after three shortenings and is returned to the producer."""
    checking(
        fake_model,
        product_page_url,
        scene_2_saying(TOO_LONG),
        reply="I am splitting the long scene.",
    )
    fake_model.respond("fact_check", facts_ok(1, 2, 3, 4), facts_ok(2), facts_ok(2), facts_ok(2))
    fake_model.respond(
        "shorten_line",
        {"line": TOO_LONG},
        {"line": TOO_LONG + " Really."},
        {"line": TOO_LONG + " Really. Truly."},
    )
    say(product_page_url)


@pytest.mark.without_end_card_rules
def test_a_line_still_too_long_after_three_shortenings_goes_to_the_producer(
    asked_for_a_shorter_line: None,
    api: APIClient,
    session_id: str,
) -> None:
    (answer,) = results_of("run_planning_checks")
    assert "after 3 shortenings" in answer
    assert "Split the scene or rewrite its line with the scene tools" in answer
    assert "including talking scenes" in answer
    assert not results_of("ask_owner")
    assert paid_for().count("shorten_line") == 3
    assert any("after 3 shortenings" in text for _, text in recorded(api, session_id))
    assert not any("after 3 shortenings" in text for _, text in chat(api, session_id))


@pytest.mark.without_end_card_rules
def test_music_waits_for_a_line_too_long_for_one_scene(
    fake_model: FakeModel, asked_for_a_shorter_line: None, say: Callable[..., None]
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("create_music", {"mood": "light upbeat lo-fi"})]),
        turn(says="The music waits for a shorter line."),
    )

    say("Make the music meanwhile")

    assert results_of("create_music") == [
        "Refused: scene 2's line takes longer to say than a scene can last. Run the planning "
        "checks first. Nothing was done."
    ]


# --- Shortening a script with scenes that show something -------------------------------------


@pytest.fixture
def over_target_with_a_pour(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    """An over-target script with a pour action and per-scene historical overlays."""
    plan = showing(POUR)
    first, pour, price = plan["plan"]["scenes"]
    plan["plan"]["scenes"] = [
        first,
        {**pour, "overlay": "Hand-thrown"},
        {**price, "overlay": "$24.00"},
    ]
    checking(fake_model, product_page_url, plan, target_seconds=10, checks=False)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    say(f"Make a 10 second ad for {product_page_url}")


def shortening_to(fake_model: FakeModel, *lines: tuple[int, str]) -> None:
    """Script the producer to shorten the script automatically, and the shortening
    model to give back `lines`, each as the number of the scene it comes from and its line."""
    checking_again(fake_model)
    fake_model.respond(
        "shorten_script", {"lines": [{"scene": scene, "line": line} for scene, line in lines]}
    )


def scenes_now() -> list[tuple[str, str, str]]:
    """Each scene's line, what it shows and its overlay, in order."""
    return list(Job.objects.get().scenes.values_list("line", "shows", "overlay"))


def lines_and_shows() -> list[tuple[str, str]]:
    """Each scene's line and what it shows, in order."""
    return list(Job.objects.get().scenes.values_list("line", "shows"))


@pytest.mark.without_end_card_rules
def test_shortening_keeps_what_each_scene_shows_and_checks_each_changed_line_with_it(
    fake_model: FakeModel, over_target_with_a_pour: None, say: Callable[..., None]
) -> None:
    # Every scene stays, with new lines for the first two.
    shortening_to(
        fake_model,
        (1, "Meet the Stoneware Mug for your favourite drinks at home every day."),
        (2, "Holds 350 ml for your favourite hot and cold drinks every day."),
        (3, "Yours for $24.00, get the Stoneware Mug from our shop every day."),
    )
    fake_model.respond("fact_check", facts_ok(1, 2))
    fake_model.respond(
        "shorten_script",
        {
            "lines": [
                {
                    "scene": 1,
                    "line": "Meet the Stoneware Mug for your favourite drinks at home every day.",
                },
                {
                    "scene": 2,
                    "line": "Holds 350 ml for your favourite hot and cold drinks every day.",
                },
                {
                    "scene": 3,
                    "line": "Yours for $24.00, get the Stoneware Mug from our shop every day.",
                },
            ]
        },
    )

    say("Shorten it")

    # The shortening model is handed what each scene shows.
    assert [handoffs("shorten_script")[0]["script"]] == [
        [
            {
                "scene": 1,
                "line": "Meet the Stoneware Mug from Kiln & Co for tea every day.",
                "shows": "The presenter displays the mug from angle 1",
                "usage": None,
                "result": None,
                **NOTHING_ELSE_ON_SCREEN,
            },
            {
                "scene": 2,
                "line": SAID_OVER,
                "shows": POUR,
                "usage": None,
                "result": None,
                **on_screen("Hand-thrown"),
            },
            {
                "scene": 3,
                "line": "Yours for $24.00, get the Stoneware Mug from our shop every day.",
                "shows": "The presenter displays the mug from angle 3",
                "usage": None,
                "result": None,
                **with_the_end_card("$24.00"),
            },
        ]
    ]
    # A shortened line keeps what its scene shows.
    assert lines_and_shows() == [
        (
            "Meet the Stoneware Mug for your favourite drinks at home every day.",
            "The presenter displays the mug from angle 1",
        ),
        ("Holds 350 ml for your favourite hot and cold drinks every day.", POUR),
        (
            "Yours for $24.00, get the Stoneware Mug from our shop every day.",
            "The presenter displays the mug from angle 3",
        ),
    ]
    # Each line that changed is fact checked with what its scene shows.
    assert rechecked() == [
        [
            {
                "scene": 1,
                "line": "Meet the Stoneware Mug for your favourite drinks at home every day.",
                "shows": "The presenter displays the mug from angle 1",
                "usage": None,
                "result": None,
                **NOTHING_ELSE_ON_SCREEN,
            },
            {
                "scene": 2,
                "line": "Holds 350 ml for your favourite hot and cold drinks every day.",
                "shows": POUR,
                "usage": None,
                "result": None,
                **on_screen("Hand-thrown"),
            },
        ]
    ]


# A scene where the mug does a job, with the presenter's face and a need of its own.
POUR_DOES_A_JOB: dict[str, Any] = {
    "line": "Pour in hot tea and it stays warm in your hands each day.",
    "shows": POUR,
    "broll_kind": "does a job",
    "person_shown": "no face",
    "usage": "Pour a hot drink into the mug.",
    "result": "The mug full of steaming tea.",
    "needs": [{"what": "the handle", "photos": [2]}],
}


@pytest.mark.without_end_card_rules
def test_a_line_moved_up_in_shortening_takes_its_broll_labels_with_it(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    # Scene 2, said to camera, is dropped, so the pour's line plays second.
    closer = "Yours for $24.00, get the Stoneware Mug from our shop every day."
    plan = a_plan_with(
        scenes=[
            {"line": "Meet the Stoneware Mug from Kiln & Co for tea every day."},
            {"line": "Hand-thrown, holds 350 ml, and dishwasher safe for daily drinks every day."},
            POUR_DOES_A_JOB,
            {"line": closer},
        ]
    )
    checking(fake_model, product_page_url, plan, target_seconds=10, checks=False)
    fake_model.respond("fact_check", facts_ok(1, 2, 3, 4))
    say(f"Make a 10 second ad for {product_page_url}")
    shortening_to(
        fake_model,
        (1, "Meet the Stoneware Mug for your favourite drinks at home every day."),
        (3, "Pour in hot tea and it stays warm in your hands each day."),
        (4, closer),
    )
    fake_model.respond("fact_check", facts_ok(1, 2, 3))

    say("Shorten it")

    assert [line for line, _ in lines_and_shows()] == [
        "Meet the Stoneware Mug for your favourite drinks at home every day.",
        "Pour in hot tea and it stays warm in your hands each day.",
        closer,
    ]
    assert lines_and_shows()[:2] == [
        (
            "Meet the Stoneware Mug for your favourite drinks at home every day.",
            "The presenter displays the mug from angle 1",
        ),
        ("Pour in hot tea and it stays warm in your hands each day.", POUR),
    ]
    assert broll_labels() == [
        ("", "", "", "", []),
        (
            "does a job",
            "no face",
            "Pour a hot drink into the mug.",
            "The mug full of steaming tea.",
            [{"what": "the handle", "photos": [2]}],
        ),
        ("", "", "", "", []),
    ]


@pytest.mark.without_end_card_rules
def test_a_scene_dropped_in_shortening_takes_its_overlay_and_a_moved_line_isnt_checked_again(
    fake_model: FakeModel, over_target_with_a_pour: None, say: Callable[..., None]
) -> None:
    # Drop the pour; its action and overlay go with it.
    shortening_to(
        fake_model,
        (1, "Meet the Stoneware Mug from Kiln & Co for tea every day."),
        (3, "Yours for $24.00, get the Stoneware Mug from our shop every day."),
    )

    say("Shorten it")

    # "Hand-thrown" went with the pour, and the price kept its own overlay.
    assert list(Job.objects.get().scenes.values_list("overlay", flat=True)) == ["", "$24.00"]
    # The price's line moved up, but had already passed the fact check: no fact check after
    # the shortening.
    assert paid_for(including_card=False) == [
        "check_page",
        "copy_page_text",
        "note_face",
        "note_face",
        "label_photo",
        "label_photo",
        "plan_ad",
        "draw_person",
        "fact_check",
        "shorten_script",
    ]


@pytest.mark.without_end_card_rules
def test_a_checked_line_put_over_what_another_scene_shows_is_fact_checked_again(
    fake_model: FakeModel, over_target_with_a_pour: None, say: Callable[..., None]
) -> None:
    # Moving the checked pour line to the last scene requires a new check of its action. The
    # last scene is never dropped (Julian, Nov 8 2026), so the pour is.
    price = Job.objects.get().scenes.get(number=3)
    shortening_to(
        fake_model,
        (1, "Meet the Stoneware Mug from Kiln & Co for tea every day."),
        (3, SAID_OVER),
    )
    fake_model.respond("fact_check", facts_ok(2))

    say("Shorten it")

    assert rechecked() == [
        [
            {
                "scene": 2,
                "line": SAID_OVER,
                "shows": price.shows,
                "usage": None,
                "result": None,
                **with_the_end_card("$24.00"),
            }
        ]
    ]


# Each rule is tested in tests/test_check_answers.py; one case here goes through the chat.
@pytest.mark.parametrize(
    ("kept", "broken_rule"),
    [
        pytest.param([1, 4], "There's no scene 4: the script has 3.", id="a scene not sent"),
    ],
)
@pytest.mark.without_end_card_rules
def test_a_shortened_script_that_breaks_the_rules_changes_nothing(
    fake_model: FakeModel,
    over_target_with_a_pour: None,
    say: Callable[..., None],
    kept: list[int],
    broken_rule: str,
) -> None:
    before = scenes_now()
    shortening_to(
        fake_model,
        *[
            (scene, "Short lines fit our favourite drinks at home every day every day.")
            for scene in kept
        ],
    )
    # Told why and asked again, the shortening breaks the same rule again.
    fake_model.respond(
        "shorten_script",
        {
            "lines": [
                {
                    "scene": scene,
                    "line": "Short lines fit our favourite drinks at home every day every day.",
                }
                for scene in kept
            ]
        },
    )

    say("Shorten it")

    result = results_of("run_planning_checks")[-1]
    assert result.startswith("Failed: a model's answer couldn't be used")
    assert broken_rule in result
    assert scenes_now() == before


# --- The rules on their own ------------------------------------------------------------------
