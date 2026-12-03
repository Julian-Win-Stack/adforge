"""H3 plans and length checks through the producer's chat, with paid services scripted."""

from collections.abc import Callable
from typing import Any

import pytest
from pytest_django import Settings

from gateway.fake import FakeModel, turn
from jobs.models import Job

from .conftest import (
    NO_CHOICES,
    READABLE,
    a_plan_with,
    broll,
    facts_ok,
    handoffs,
    paid_for,
    plan_for_scenes,
    results_of,
)
from .legacy_ads import open_legacy_ad

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def h3_plan(count: int = 3) -> dict[str, Any]:
    """The mug's H3 plan of `count` scenes, meeting spec #401's plan rules: talking first and
    last, B-roll in the middle but for scene 3 of a longer plan, which she talks in while
    she drinks from the mug, and each talking scene's style and product state different from
    the talking scene before it."""
    middle = [
        {
            "line": "Enjoy the Stoneware Mug at home with your favourite drink, and get "
            "yours today for just $24.00 from the shop.",
            "kind": "talking",
            "shows": f"the presenter sips tea from the mug in scene {number}",
            "talking_style": "talking while doing it",
            "product_state": "in use",
            "shows_to_lens": False,
        }
        if number == 3
        else broll(
            {
                "line": "Enjoy the Stoneware Mug at home with your favourite drink, and get "
                "yours today for just $24.00 from the shop.",
                "shows": f"a hand sets the mug down on the table in scene {number}",
                "kind_why": "The mug on the table cannot be shown at arm's length.",
            }
        )
        for number in range(3, count)
    ]
    last_in_use = count == 3
    scenes = [
        {
            "line": "Meet the Stoneware Mug, made for your morning tea and easy evenings "
            "with a drink you can enjoy at home.",
            "kind": "talking",
            "shows": "the presenter shows the mug to the lens",
            "talking_style": "selfie",
            "product_state": "out of the box",
            "shows_to_lens": True,
        },
        broll(
            {
                "line": "It holds 350 ml of your favourite hot tea, with a hand thrown finish "
                "that makes each drink feel special.",
                "shows": "tea pours into the mug",
                "kind": "broll",
                "kind_why": "The close view inside the mug cannot be shown at arm's length.",
            }
        ),
        *middle,
        {
            "line": "Enjoy the Stoneware Mug at home with your favourite drink, and get "
            "yours today for $24.00 from Kiln & Co.",
            "kind": "talking",
            "shows": "the presenter drinks from the mug"
            if last_in_use
            else f"the presenter displays the mug in scene {count}",
            "talking_style": "propped",
            # Scene 3 of a longer plan is already in use.
            "product_state": "in use" if last_in_use else "out of the box",
            "shows_to_lens": not last_in_use,
        },
    ]
    return a_plan_with(scenes=scenes)


def script_plan(
    fake_model: FakeModel,
    link: str,
    plan: dict[str, Any],
    *,
    target: int | None = None,
    checks: bool = False,
) -> None:
    """Read the page and save the dialogue and scenes through the Producer."""
    from .test_write_plan import free_plan_from

    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": target})]),
        turn(calls=[("write_plan", free_plan_from(plan_for_scenes(plan)))]),
        *([turn(calls=[("run_planning_checks", NO_CHOICES)])] if checks else []),
        turn(says="Here is your ad's plan."),
    )
    fake_model.respond("check_page", READABLE)


def script_historical_plan(
    fake_model: FakeModel,
    link: str,
    plan: dict[str, Any],
    *,
    target: int | None = None,
    checks: bool = False,
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": link, "target_seconds": target})]),
        open_legacy_ad(plan),
        *([turn(calls=[("run_planning_checks", NO_CHOICES)])] if checks else []),
        turn(says="Here is your ad's plan."),
    )
    fake_model.respond("check_page", READABLE)


def a_plan_with_no_brand() -> dict[str, Any]:
    """The mug's plan for a page that never writes its brand: no brand, and no brand in any
    line. The page's photos are the mug's own, served by product_page_url."""
    plan = h3_plan()
    plan["plan"]["brand"] = ""
    plan["plan"]["scenes"][-1]["line"] = (
        "Enjoy the Stoneware Mug at home with your favourite drink, and get yours today "
        "for $24.00 from the shop."
    )
    return plan


def test_an_owners_long_target_allows_more_than_four_scenes_and_needs_no_measured_voice(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], settings: Settings
) -> None:
    script_historical_plan(fake_model, product_page_url, h3_plan(7), target=70, checks=True)
    fake_model.respond("fact_check", facts_ok(*range(1, 8)))

    say(f"Make a 70 second ad for {product_page_url}")

    job = Job.objects.get()
    assert job.scenes.count() == 7
    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
    assert not {"design_voice", "measure_voice"} & set(paid_for())


def test_a_no_face_scene_may_show_her_feet(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    plan = h3_plan()
    action = "Her feet walk across the kitchen floor beside the mug on a low stool."
    plan["plan"]["scenes"][1]["shows"] = action
    script_plan(fake_model, product_page_url, plan, checks=True)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))

    say(product_page_url)

    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
    scene = Job.objects.get().scenes.get(number=2)
    assert (scene.saved_person_in_shot, scene.shows) == (False, action)
    assert handoffs("fact_check")[0]["lines"][1]["shows"] == action


@pytest.mark.parametrize("target", [None, 50], ids=["no target", "owner target"])
def test_a_43_second_ad_keeps_its_plan_with_an_optional_target(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], target: int | None
) -> None:
    plan = h3_plan(4)
    for scene in plan["plan"]["scenes"]:
        scene["line"] = "Stoneware Mug " + " ".join(["tea"] * 23)
    plan["plan"]["scenes"][-1]["line"] = "Kiln & Co " + " ".join(["tea"] * 22)
    script_historical_plan(fake_model, product_page_url, plan, target=target, checks=True)
    fake_model.respond("fact_check", facts_ok(1, 2, 3, 4))

    say(product_page_url)

    result = results_of("run_planning_checks")[-1]
    assert result.startswith("The checks passed.")
    assert "Planned length with the end card: 43 seconds" in result
    assert list(Job.objects.get().scenes.values_list("line", flat=True)) == [
        scene["line"] for scene in plan["plan"]["scenes"]
    ]
    assert "shorten_script" not in {request.purpose for request in fake_model.asked}
