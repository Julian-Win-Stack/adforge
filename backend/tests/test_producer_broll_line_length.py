"""Both scene kinds use the same fixed 4–14 second speech limits."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from jobs.models import Job

from .conftest import chat, facts_ok, paid_for, recorded, results_of
from .test_h3_planning import h3_plan, script_historical_plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("historical_planning_tools"),
]

FITS = "The mug holds your favourite hot drink at home today and every day."
LONG = " ".join(["mug"] * 40)


def with_line(kind: str, line: str) -> dict[str, Any]:
    """The H3 plan with `line` in scene 2, of `kind`. A talking scene 2 is a middle scene,
    so she talks in it while she drinks from the mug, and the B-roll scene plays third,
    before the last scene, which is always talking."""
    if kind == "talking":
        plan = h3_plan(4)
        scenes = plan["plan"]["scenes"]
        scenes[1], scenes[2] = scenes[2], scenes[1]
        scenes[0]["line"] = (
            "Meet the Stoneware Mug, made for your morning tea and easy evenings at home."
        )
        scenes[2]["line"] = "It holds 350 ml of hot tea, with a hand thrown finish."
        scenes[3]["line"] = "Enjoy it at home, and get yours today for $24.00 from Kiln & Co."
    else:
        plan = h3_plan()
        scenes = plan["plan"]["scenes"]
    scenes[1].update(line=line)
    return plan


def all_facts_ok(plan: dict[str, Any]) -> dict[str, Any]:
    """A fact check that passes every scene of `plan`."""
    return facts_ok(*range(1, len(plan["plan"]["scenes"]) + 1))


@pytest.mark.parametrize("kind", ["talking", "broll"])
@pytest.mark.parametrize("line", [FITS, " ".join(["mug"] * 39)])
def test_lines_at_both_fixed_speed_boundaries_need_no_rewrite(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None], kind: str, line: str
) -> None:
    plan = with_line(kind, line)
    script_historical_plan(fake_model, product_page_url, plan, checks=True)
    fake_model.respond("fact_check", all_facts_ok(plan))
    say(product_page_url)
    assert "lengthen_line" not in paid_for()
    assert "shorten_line" not in paid_for()
    assert results_of("run_planning_checks")[0].startswith("The checks passed.")


@pytest.mark.parametrize("kind", ["talking", "broll"])
@pytest.mark.parametrize(
    ("line", "reason"),
    [
        pytest.param("A mug.", "4 seconds of speech", id="too short"),
        pytest.param(LONG, "more than 14 seconds to say", id="too long"),
    ],
)
def test_the_check_reports_a_line_that_cannot_fit_without_changing_it(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    kind: str,
    line: str,
    reason: str,
) -> None:
    plan = with_line(kind, line)
    script_historical_plan(fake_model, product_page_url, plan, checks=True)
    fake_model.respond("fact_check", all_facts_ok(plan))

    say(product_page_url)

    answer = results_of("run_planning_checks")[0]
    assert answer.startswith("Scene 2's line")
    assert reason in answer
    assert not answer.startswith(("Failed:", "Refused:"))
    assert not results_of("ask_owner")
    assert any(reason in text for _, text in recorded(api, session_id))
    assert not any(reason in text for _, text in chat(api, session_id))
    assert not {"shorten_line", "lengthen_line"} & {request.purpose for request in fake_model.asked}
    scene = Job.objects.get().scenes.get(number=2)
    assert (scene.kind, scene.line) == (kind, line)

    fake_model.respond(
        "produce", turn(calls=[("create_music", {"mood": "warm piano"})]), turn(says="Music ready.")
    )
    say("Make the music while we discuss the timing.")
    assert results_of("create_music")[-1].startswith("Made the music")
