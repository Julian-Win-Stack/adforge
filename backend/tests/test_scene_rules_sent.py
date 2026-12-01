"""Rules and advice for scene changes through the chat, with outside models scripted."""

from collections.abc import Callable
from typing import Any

import pytest

from agents import playbooks
from gateway.fake import FakeModel, turn
from jobs.plan_rules import LENS_FIRST_OR_LAST, MIDDLE_IS_BROLL
from jobs.scene_rules import (
    ACTION_IN_NO_OTHER_SCENE,
    BROLL_ONE_ACTION_INSTRUCTIONS,
    BROLL_SELLS_RULE,
    CONTENTS_RULE,
    HOW_TO_METHOD,
    KEEPS_THE_HOOK,
    KEEPS_THE_LAST_SCENE,
    RESULT_SHOWN,
)

from .conftest import HeldSteps, facts_ok, handoffs
from .legacy_ads import archived_broll_checked  # noqa: F401 (a fixture)
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_producer_checks import failing
from .test_scene_agent import scene_agent_ready  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

NEW_LINE = (
    "Okay, this mug holds three hundred fifty millilitres of tea, and honestly I love how it feels."
)
NEW_ACTION = "a hand lifts the mug from the saucer"


def scene_2_failed(wrong: str) -> dict[str, Any]:
    """The fact check failing scene 2's line, its action or both, and passing the others."""
    check = failing(2, "The page doesn't say that.", passing=(1, 3))
    check["lines"][-1]["wrong"] = wrong
    return check


def asked(fake_model: FakeModel, purpose: str) -> list[str]:
    """The instructions sent for each answer or agent turn for `purpose`, oldest first."""
    answers = [request.instructions for request in fake_model.asked if request.purpose == purpose]
    turns = [
        request.instructions for request in fake_model.turns_taken if request.purpose == purpose
    ]
    return answers or turns


def broll_rules_in(told: str) -> bool:
    return all(
        rule in told
        for rule in (
            BROLL_SELLS_RULE,
            CONTENTS_RULE,
            BROLL_ONE_ACTION_INSTRUCTIONS.strip(),
            ACTION_IN_NO_OTHER_SCENE[1:],
            RESULT_SHOWN,
            HOW_TO_METHOD,
        )
    )


def test_the_producer_leaves_the_legacy_scene_order_to_historical_plans() -> None:
    from agents.producer import INSTRUCTIONS

    for legacy_rule in (KEEPS_THE_HOOK, KEEPS_THE_LAST_SCENE, MIDDLE_IS_BROLL):
        assert legacy_rule not in INSTRUCTIONS


def test_a_broll_scene_gets_its_playbooks_without_the_planners_shape_rules(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "scene_agent", turn(calls=[("give_up", {"reason": "Need another product view."})])
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Make it.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    told = asked(fake_model, "scene_agent")[0]
    assert playbooks.read("people") in told
    assert playbooks.read("checking") in told
    assert playbooks.read("talking-scene") not in told
    assert told.count(CONTENTS_RULE) == 1
    assert BROLL_SELLS_RULE not in told
    assert ACTION_IN_NO_OTHER_SCENE[1:] not in told
    assert LENS_FIRST_OR_LAST not in told
    assert KEEPS_THE_HOOK not in told
    assert KEEPS_THE_LAST_SCENE not in told


def test_the_scene_agent_gets_new_playbooks_after_a_kind_change(
    fake_model: FakeModel,
    archived_broll_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from jobs.models import Scene

    # Scene 2 talks while she uses the mug, then its agent makes it B-roll.
    Scene.objects.filter(number=2).update(
        kind=Scene.Kind.TALKING, talking_style="talking while doing it", product_state="in use"
    )
    scene = Scene.objects.get(number=2)
    to_broll = {
        **{
            name: getattr(scene, name)
            for name in ("line", "shows", "usage", "result", "broll_kind", "person_shown")
        },
        "kind": "broll",
        "kind_why": "The inside of the mug needs a close view.",
    }
    fake_model.respond("fact_check", facts_ok(2))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("change_scene", to_broll)]),
        turn(calls=[("give_up", {"reason": "Need another product view."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Film it close.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    assert handoffs("scene_agent")[1]["conversation"][-1]["result"].startswith(
        "The scene row changed: kind."
    )
    first, then = asked(fake_model, "scene_agent")[:2]
    assert playbooks.read("talking-scene") in first
    assert playbooks.read("talking-scene") not in then
    for told in (first, then):
        assert playbooks.read("people") in told
        assert playbooks.read("checking") in told
        assert MIDDLE_IS_BROLL not in told
