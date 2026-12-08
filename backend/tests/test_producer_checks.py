"""The planning checks, driven through the chat. The producer's model is faked at the gateway
to read the page, plan the ad, make the person and call run_planning_checks, and each test
checks the timing findings and the plan after the tool returns."""

from collections.abc import Callable, Sequence
from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from gateway.types import Turn
from jobs.models import Job

from .conftest import (
    NO_CHOICES,
    PLAN,
    READABLE,
    chat,
    facts_ok,
    handoffs,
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


# The plan's lines of 12 words each play as clips of 5 seconds: each clip lasts its words at
# the fixed 2.8 words per second, plus 0.6 seconds, rounded up, at least 5. The 3.4-second
# end card follows them.
@pytest.mark.parametrize("target_seconds", [16, 17])
def test_a_script_no_more_than_3_seconds_over_its_target_fits(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], target_seconds: int
) -> None:
    checking(fake_model, product_page_url, PLAN, target_seconds=target_seconds)

    say(f"Make a {target_seconds} second ad for {product_page_url}")

    (result,) = results_of("run_planning_checks")
    assert result.splitlines()[0] == (
        "The checks passed. Every spoken line fits its clip. The planned cuts fit your "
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

    say(product_page_url)
    before = scenes_now()
    checking_again(fake_model)
    say("Check this plan before making it.")

    (result,) = results_of("run_planning_checks")
    assert "18.4 seconds" in result and "6.4 seconds over the 12-second target" in result
    assert scenes_now() == before
    assert not {"shorten_script", "shorten_line", "lengthen_line"} & {
        request.purpose for request in fake_model.asked
    }
    assert any("6.4 seconds over" in text for _, text in recorded(api, session_id))
    assert not any(
        "6 seconds over" in text for role, text in chat(api, session_id) if role == "notice"
    )


def test_music_can_continue_after_a_target_length_finding(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    checking(
        fake_model,
        product_page_url,
        PLAN,
        target_seconds=11,
        after_checks=[turn(calls=[("create_music", {"mood": "calm warm piano"})])],
    )

    say(product_page_url)

    assert "7.4 seconds over the 11-second target" in results_of("run_planning_checks")[-1]
    assert "shorten_script" not in {request.purpose for request in fake_model.asked}
    assert results_of("create_music")[-1].startswith("Made the music")


# --- Scenes that show something while the line is said ---------------------------------------

POUR = "tea poured from a teapot into the mug"
# Each kind uses the fixed 2.5-word speaking speed.
SAID_OVER = "Hand-thrown, holds 350 ml, and dishwasher safe at home too every day."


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


def scenes_now() -> list[tuple[str, str, str]]:
    """The plan's lines, actions and overlays in its current order."""
    return list(Job.objects.get().scenes.values_list("line", "shows", "overlay"))
