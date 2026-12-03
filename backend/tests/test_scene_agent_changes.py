"""Live changes to a scene through the Producer's plan and filming tools."""

from typing import Any

import pytest
from pytest_django import Settings

from gateway.fake import FakeModel, turn
from jobs import stale
from jobs.models import Job
from jobs.plan_form import EARLIER_PRESENTER

from .conftest import ScriptedProducer, facts_ok, handoffs, paid_for, results_of
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import BROLL_PLAN

# The remaining historical fixtures still script recorded scene-agent turns.
LINE_2 = BROLL_PLAN["plan"]["scenes"][1]["line"]
ACTION = "Tea is stirred in the mug with a spoon."
GIVE_UP = turn(calls=[("give_up", {"reason": "Another view is needed."})])


def change(**fields: Any) -> tuple[str, dict[str, Any]]:
    return "change_scene", {
        "line": LINE_2,
        "shows": ACTION,
        "usage": "",
        "result": "",
        "broll_kind": "showcase",
        "person_shown": "no face",
        **fields,
    }


def result_of(turn_number: int) -> str:
    """What the archived scene agent's tool answered before the given turn."""
    return " ".join(handoffs("scene_agent")[turn_number]["conversation"][-1]["result"].split())


OPENING = free_scene(shows="The mug sits by the window in morning light.", seconds=8)
SPOKEN = free_scene(
    shows="The mug is seen from above.",
    line="The Kiln & Co mug holds 350 ml.",
    speaker=EARLIER_PRESENTER,
    seconds=8,
)
pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read", "planned"),
    pytest.mark.parametrize(
        "the_plan", [free_plan(OPENING, SPOKEN, voice="A calm voice")], indirect=True
    ),
]


def test_changing_the_action_can_match_another_scene_and_keeps_the_line(
    producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    fake_model.respond("fact_check", facts_ok(1, 2))
    before = paid_for()
    producer.told(
        "Show the mug by the window in the second scene as well.",
        ("edit_scene", {"scene": 2, "scene_plan": SPOKEN | {"shows": OPENING["shows"]}}),
        ("run_planning_checks", {}),
        "Both scenes now show the mug by the window.",
    )

    [edited] = results_of("edit_scene")
    assert edited.startswith("Changed the plan: scene 2's shows.")
    _, checked_line = handoffs("fact_check")[-1]["lines"]
    assert checked_line["scene"] == 2
    assert (checked_line["line"], checked_line["shows"]) == (SPOKEN["line"], OPENING["shows"])
    first, second = Job.objects.get().scenes.order_by("number")
    assert first.shows == second.shows == OPENING["shows"]
    assert second.line == SPOKEN["line"]
    assert paid_for() == [*before, "fact_check"]
    assert not producer.steps.held


def test_a_changed_line_can_drop_the_brand_and_is_checked_without_making_voice(
    producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    request = "Keep the handle visible, and there's no need to name the brand."
    line = "This mug holds three hundred and fifty millilitres."
    fake_model.respond("fact_check", facts_ok(1, 2))
    before = paid_for()

    producer.told(
        request,
        ("edit_scene", {"scene": 2, "scene_plan": SPOKEN | {"line": line}}),
        ("run_planning_checks", {}),
        "The revised line checks out.",
    )

    [edited] = results_of("edit_scene")
    assert edited.startswith("Changed the plan: scene 2's line.")
    check = handoffs("fact_check")[-1]
    assert check["lines"][1]["line"] == line
    assert {"by": "user", "text": request} in check["conversation"]
    assert Job.objects.get().scenes.get(number=2).line == line
    assert paid_for() == [*before, "fact_check"]
    assert not producer.steps.held


def test_planning_checks_explain_an_unsupported_claim_in_a_live_edit(
    producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    fake_model.respond(
        "fact_check",
        {
            "decision": "checked",
            "reason": "Claim not on page.",
            "question": None,
            "lines": [
                *facts_ok(1)["lines"],
                {
                    "scene": 2,
                    "verdict": "wrong",
                    "wrong": "line",
                    "problem": "Heat retention is not stated.",
                    "page_says": "It holds 350 ml.",
                },
            ],
        },
    )
    line = "This mug keeps your tea hot for many hours."
    before = paid_for()
    producer.told(
        "Review the proposed claim about heat retention.",
        ("edit_scene", {"scene": 2, "scene_plan": SPOKEN | {"line": line}}),
        ("run_planning_checks", {}),
        "The shop page does not confirm that claim.",
    )

    [finding] = results_of("run_planning_checks")
    assert "Scene 2: Heat retention is not stated." in finding
    assert "The page says: It holds 350 ml." in finding
    scene = Job.objects.get().scenes.get(number=2)
    assert not scene.fact_checked
    assert scene.fact_problems[0]["problem"] == "Heat retention is not stated."
    assert paid_for() == [*before, "fact_check"]
    assert not producer.steps.held


def test_a_line_that_cannot_fit_a_clip_is_refused_before_filming(
    producer: ScriptedProducer,
) -> None:
    before = paid_for()
    producer.told(
        "See if a much longer line fits.",
        ("edit_scene", {"scene": 2, "scene_plan": SPOKEN | {"line": "This mug holds tea. " * 20}}),
        "That line needs to be shorter or split.",
    )

    [refused] = results_of("edit_scene")
    assert refused.startswith("Refused:") and "Shorten the line" in refused
    assert Job.objects.get().scenes.get(number=2).line == SPOKEN["line"]
    assert paid_for() == before
    assert not producer.steps.held


def test_a_kept_film_preserves_the_changed_scene_action(
    producer: ScriptedProducer, fake_model: FakeModel, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told(
        "Show the mug in use.",
        ("edit_scene", {"scene": 1, "scene_plan": OPENING | {"shows": ACTION}}),
        draw(1, description=ACTION),
        "The new picture is underway.",
    )
    producer.steps.run_held()
    producer.told("Film that action.", film(1, description=ACTION), "The clip is underway.")
    producer.steps.run_held()
    producer.told("Keep the new clip.", keep(1), "I kept the new clip.")

    [kept] = results_of("keep_clip")
    assert kept.startswith("Kept try 1")
    [made] = handoffs("make_broll_clip")
    assert ACTION in made["prompt"]
    scene = Job.objects.get().scenes.get(number=1)
    assert scene.shows == ACTION
    assert stale.current_clip(scene) is not None
    assert not scene.steps.filter(kind="scene_agent").exists()
