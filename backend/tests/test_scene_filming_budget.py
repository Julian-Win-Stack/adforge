"""Each scene run can film two clips, through the chat with outside services faked."""

from collections.abc import Callable

import pytest

from agents.scene_agent.instructions import SECOND_CLIP
from gateway.fake import FakeModel, turn

from .conftest import HeldSteps, paid_for, results_of
from .test_asked_changes import filed_note
from .test_producer_auto_fix import FLOATS, failing
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_scene_and_its_owner_requested_remake_each_get_two_clips(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    draw = ("draw_starting_picture", PICTURE_FORM)
    film = ("film", FILM)
    give_up = ("give_up", {"reason": "The mug is still wrong."})
    request = "Remake this scene from closer up."
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FLOATS))

    fake_model.respond(
        "scene_agent",
        turn(calls=[draw]),
        turn(calls=[film]),
        turn(calls=[draw]),
        turn(calls=[film, film, ("keep_clip", {"try": 1, "still_wrong": FLOATS})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    fake_model.respond(
        "scene_agent",
        turn(calls=[draw]),
        turn(calls=[film]),
        turn(calls=[draw]),
        turn(calls=[film, film, give_up]),
    )
    fake_model.respond(
        "produce",
        turn(calls=[filed_note(2, request, new_asked_change=request)]),
        turn(says="I’ll try a closer view."),
    )
    say(request)
    run(fake_model, steps)

    first, second, third, remake_first, remake_second, remake_third = results_of("film")
    for one, two, refused in ((first, second, third), (remake_first, remake_second, remake_third)):
        assert "clips 1 of 2." in one
        assert "clips 2 of 2." in two
        assert refused.startswith("Refused: This run has used both of its clips.")
    assert paid_for().count("make_broll_clip") == 4
    assert "try 1" in results_of("pass_note")[-1].lower()

    requests = [each for each in fake_model.turns_taken if each.purpose == "scene_agent"]
    for each in requests:
        assert each.instructions.count(SECOND_CLIP) == 1
        assert "ladder" not in each.instructions


def test_the_scene_agent_hands_a_kind_change_back_to_the_producer(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from jobs.models import Scene

    from .test_scene_agent_changes import change

    scene = Scene.objects.get(number=2)
    fake_model.respond(
        "scene_agent",
        turn(calls=[change(shows=scene.shows, kind="talking")]),
        turn(calls=[("give_up", {"reason": "The plan needs a talking scene."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    request = next(each for each in fake_model.turns_taken if each.purpose == "scene_agent")
    tool = next(tool for tool in request.tools if tool.name == "change_scene")
    kind = tool.arguments.model_json_schema()["properties"]["kind"]
    assert {"const": "broll", "type": "string"} in kind["anyOf"]
    assert all(choice.get("const") != "talking" for choice in kind["anyOf"])
    assert results_of("change_scene")[-1].startswith(
        "Refused: The Producer can change this scene's filming path in the plan."
    )
    scene.refresh_from_db()
    assert scene.kind == Scene.Kind.BROLL


@pytest.mark.parametrize("paid", [False, True], ids=["unstarted", "already-requested"])
def test_restart_collects_paid_legacy_third_clip_without_starting_a_new_render(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    paid: bool,
) -> None:
    from django.utils import timezone

    from agents import tasks
    from agents.models import ToolCall
    from jobs.models import AgentFixTry, SceneAgentRun

    from .conftest import WorkerStopped

    fake_model.respond("collect_clip" if paid else "make_clip", WorkerStopped())
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    with pytest.raises(WorkerStopped):
        steps.run_held()

    # Give the interrupted checkpoint the ordinal it had under the old clip cap.
    pending = AgentFixTry.objects.get()
    pending.number = 3
    pending.save(update_fields=["number"])
    for number in (1, 2):
        earlier = ToolCall.objects.create(
            session=pending.tool_call.session,
            call_id=f"legacy-clip-{number}",
            agent="scene_agent",
            tool="film",
            arguments={},
            result="It fails.",
            finished_at=timezone.now(),
        )
        AgentFixTry.objects.create(
            agent_fix=pending.agent_fix, number=number, tool_call=earlier, sent=pending.sent
        )
    SceneAgentRun.objects.filter(agent_fix=pending.agent_fix).update(clips=3)
    submissions = list(fake_model.clips_submitted)
    assert len(submissions) == int(paid)
    fake_model.respond("produce", turn(says="I checked the scene."))
    tasks.carry_on_after_the_worker_starts()
    steps.run_held()

    assert fake_model.clips_submitted == submissions
    pending.tool_call.refresh_from_db()
    result = pending.tool_call.result
    if paid:
        assert "It passes." in result
    else:
        assert result.startswith("Refused: This run has used both of its clips.")
