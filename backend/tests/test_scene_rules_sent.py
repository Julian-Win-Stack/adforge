"""Rules and advice for scene changes through the chat, with outside models scripted."""

from collections.abc import Callable

import pytest

from agents import playbooks
from gateway.fake import FakeModel, turn

from .conftest import HeldSteps, facts_ok, handoffs
from .legacy_ads import archived_broll_checked  # noqa: F401 (a fixture)
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def asked(fake_model: FakeModel, purpose: str) -> list[str]:
    """The instructions sent for each answer or agent turn for `purpose`, oldest first."""
    answers = [request.instructions for request in fake_model.asked if request.purpose == purpose]
    turns = [
        request.instructions for request in fake_model.turns_taken if request.purpose == purpose
    ]
    return answers or turns


def test_a_broll_scene_gets_its_people_and_checking_playbooks(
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


def test_the_scene_agent_gets_new_playbooks_after_a_kind_change(
    fake_model: FakeModel,
    archived_broll_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from jobs.models import Scene

    # Scene 2 talks while she uses the mug, then its agent makes it B-roll.
    Scene.objects.filter(number=2).update(
        on_screen="",
        kind=Scene.Kind.TALKING,
        talking_style="talking while doing it",
        product_state="in use",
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
        "The scene row changed: kind, kind_why."
    )
    first, then = asked(fake_model, "scene_agent")[:2]
    assert playbooks.read("talking-scene") in first
    assert playbooks.read("talking-scene") not in then
    for told in (first, then):
        assert playbooks.read("people") in told
        assert playbooks.read("checking") in told
