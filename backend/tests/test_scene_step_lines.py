"""The waiting bubble follows scene work through the chat's ordinary message poll."""

import json
from collections.abc import Callable
from typing import Any, cast

import pytest
from rest_framework.test import APIClient

from agents.scene_agent.instructions import STEP_LINE
from chat.models import Session, StepLine
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter, Turn
from jobs.models import AgentFixTry, Job

from .conftest import (
    CLIP_PRODUCT_OK,
    FACTS_OK,
    NO_CHOICES,
    HeldSteps,
    handoffs,
    plan_for_scenes,
    recorded,
)
from .test_pause import pause
from .test_producer_auto_fix import failing
from .test_producer_broll import BROLL_PLAN, calling, run
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)


def _line(api: APIClient, session_id: str, *, after: int = 0) -> dict[str, str] | None:
    response = api.get(
        f"/api/sessions/{session_id}/messages/?after={after}",
        headers={"X-Step-Line-Format": "parts"},
    )
    header = response.headers.get("X-Step-Line")
    return cast(dict[str, str], json.loads(header)) if header is not None else None


def _step(action: str, place: str = "") -> dict[str, str]:
    return {"place": place, "action": action}


def test_the_chat_tracks_picture_checks_and_two_clip_attempts_without_agent_messages(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    seen: list[dict[str, str] | None] = []
    picture_messages: list[int] = []

    def watch() -> dict[str, Any]:
        seen.append(_line(api, session_id, after=last_message))
        return {}

    def watch_first_picture() -> dict[str, Any]:
        watch()
        messages = api.get(f"/api/sessions/{session_id}/messages/").json()
        picture_messages.append(messages[-1]["seq"])
        return {}

    def picture() -> dict[str, Any]:
        watch_first_picture()
        return PICTURE_PASSES

    def next_picture() -> dict[str, Any]:
        watch()
        return PICTURE_PASSES

    def clip(answer: dict[str, Any]) -> Callable[[], dict[str, Any]]:
        def judge() -> dict[str, Any]:
            watch()
            return answer

        return judge

    fake_model.respond("draw_scene_picture", watch_first_picture, watch)
    fake_model.respond("check_scene_picture", picture, next_picture)
    fake_model.respond("make_clip", watch, watch)
    fake_model.respond(
        "check_clip_product", clip(failing("The mug shape changed.")), clip(CLIP_PRODUCT_OK)
    )
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "pose": "Keep the mug upright"})]),
        turn(calls=[("film", {"form": {**FILM["form"], "camera": "The phone tracks the hand"}})]),
        turn(calls=[("give_up", {"reason": "Done."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    last_message = api.get(f"/api/sessions/{session_id}/messages/").json()[-1]["seq"]
    assert _line(api, session_id) is None
    run(fake_model, steps)

    assert seen == [
        _step("Making the starting picture", "Scene 2"),
        _step("Checking the picture", "Scene 2"),
        _step("Filming clip 1", "Scene 2"),
        _step("Checking clip 1", "Scene 2"),
        _step("Making the starting picture", "Scene 2"),
        _step("Checking the picture", "Scene 2"),
        _step("Filming clip 2", "Scene 2"),
        _step("Checking clip 2", "Scene 2"),
    ]
    drawing, checking = picture_messages
    assert drawing == checking
    assert _line(api, session_id) is None
    for model in ("produce", "scene_agent", "check_scene_picture", "check_clip_product"):
        assert all(line["action"] not in str(handoffs(model)) for line in seen if line)


def test_the_scene_agent_explains_its_next_try_in_the_waiting_bubble(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    drawing = "The shared room fits the shot, drawing the starting picture."
    first = "The starting picture is ready, filming the pour."
    second = (
        "The cup moved out of the picture, so this time I am filming the pour from much farther "
        "back to keep it in view and show the whole counter."
    )
    filming: list[dict[str, str] | None] = []

    def while_drawing() -> dict[str, Any]:
        assert _line(api, session_id) == _step(drawing, "Scene 2")
        return {}

    def while_checking_picture() -> dict[str, Any]:
        assert _line(api, session_id) == _step("Checking the picture", "Scene 2")
        return PICTURE_PASSES

    def while_filming() -> dict[str, Any]:
        filming.append(_line(api, session_id))
        return {}

    fake_model.respond("draw_scene_picture", while_drawing)
    fake_model.respond("check_scene_picture", while_checking_picture)
    fake_model.respond("make_clip", while_filming, while_filming)
    fake_model.respond("check_clip_product", failing("The cup moved."), CLIP_PRODUCT_OK)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "step_line": drawing})]),
        turn(calls=[("film", {**FILM, "step_line": first})]),
        turn(
            calls=[
                (
                    "film",
                    {"form": {**FILM["form"], "camera": "Show the counter"}, "step_line": second},
                )
            ]
        ),
        turn(calls=[("give_up", {"reason": "Done."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    assert filming == [
        _step(first, "Scene 2"),
        _step(
            "The cup moved out of the picture, so this time I am filming the pour from much "
            "farther back to keep it in view and show…",
            "Scene 2",
        ),
    ]
    first_try, second_try = AgentFixTry.objects.select_related("tool_call").order_by("number")
    assert first_try.clip_id is not None and second_try.clip_id is not None
    assert first_try.tool_call.why == first
    assert second_try.tool_call.why == second
    assert _line(api, session_id) is None
    request = next(turn for turn in fake_model.turns_taken if turn.purpose == "scene_agent")
    assert request.instructions.splitlines().count(STEP_LINE) == 1
    for tool in request.tools:
        schema = tool.arguments.model_json_schema()
        assert "step_line" in schema["properties"]
        assert "step_line" not in schema.get("required", [])
    for purpose in ("produce", "scene_agent", "check_scene_picture", "check_clip_product"):
        given = str(handoffs(purpose))
        assert all(line not in given for line in (drawing, first, second))


def test_the_scene_agents_two_ad_progress_names_the_ad_and_keeps_the_full_explanation(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    first_ad = session.jobs.get()
    second_ad = Job.start(session)
    fake_model.respond("fact_check", FACTS_OK)
    calling(
        fake_model,
        say,
        ("write_plan", plan_for_scenes(BROLL_PLAN, ad=2)),
        ("create_person", {"ad": 2}),
        ("run_planning_checks", {**NO_CHOICES, "ad": 2}),
    )
    drawing = "The mug fits the shot. I’ll draw the starting picture."
    filming = (
        "The mug handle is hidden behind the hand, so I will film the same pour from farther "
        "to the left to keep the handle and the rim visible."
    )
    seen: list[dict[str, str] | None] = []

    def during_work() -> dict[str, Any]:
        seen.append(_line(api, session_id))
        return {}

    fake_model.respond("draw_scene_picture", during_work)
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("make_clip", during_work)
    fake_model.respond("check_clip_product", CLIP_PRODUCT_OK)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "step_line": drawing})]),
        turn(calls=[("film", {**FILM, "step_line": filming})]),
        turn(calls=[("give_up", {"reason": "Done."})]),
    )
    calling(
        fake_model,
        say,
        (
            "start_scene_agent",
            {"ad": 2, "scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]},
        ),
    )
    run(fake_model, steps)

    assert seen == [
        _step(drawing, "Ad 2 · scene 2"),
        _step(
            "The mug handle is hidden behind the hand, so I will film the same pour from farther "
            "to the left to keep the handle and…",
            "Ad 2 · scene 2",
        ),
    ]
    kept = AgentFixTry.objects.select_related("tool_call").get(clip__job=second_ad)
    assert kept.tool_call.why == filming
    assert "step_line" not in kept.tool_call.arguments
    assert not first_ad.scenes.get(number=2).steps.exists()
    assert _line(api, session_id) is None


def test_an_unrecordable_scene_explanation_keeps_the_clip_call_and_fixed_step_line(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    filming: list[dict[str, str] | None] = []

    def while_filming() -> dict[str, Any]:
        filming.append(_line(api, session_id))
        return {}

    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("make_clip", while_filming)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", {**FILM, "step_line": "The picture looks ready\x00, filming now."})]),
        turn(calls=[("give_up", {"reason": "Done."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    assert filming == [_step("Filming clip 1", "Scene 2")]
    filmed = AgentFixTry.objects.get()
    assert filmed.clip_id is not None
    assert filmed.tool_call.why == ""
    assert _line(api, session_id) is None


def test_the_newest_running_scene_line_gives_way_to_the_older_one_when_done(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    seen: list[dict[str, str] | None] = []

    def first_picture() -> dict[str, Any]:
        seen.append(_line(api, session_id))
        # Let the second worker do its whole picture while the first is still drawing.
        steps.run_next()
        seen.append(_line(api, session_id))
        return {}

    def second_picture() -> dict[str, Any]:
        seen.append(_line(api, session_id))
        return {}

    fake_model.respond("draw_scene_picture", first_picture, second_picture)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("give_up", {"reason": "The picture is ready."})]),
        turn(calls=[("give_up", {"reason": "The picture is ready."})]),
    )
    calling(
        fake_model,
        say,
        *(
            ("start_scene_agent", {"scene": scene, "instruction": "Draw it.", "quotes": ["Go on"]})
            for scene in (2, 3)
        ),
    )
    run(fake_model, steps)

    assert seen == [
        _step("Making the starting picture", "Scene 2"),
        _step("Making the starting picture", "Scene 3"),
        _step("Making the starting picture", "Scene 2"),
    ]
    assert _line(api, session_id) is None


@pytest.mark.parametrize("paused", [False, True], ids=["failed", "paused-with-a-queued-scene"])
def test_a_scene_line_clears_when_the_work_fails_or_parks_for_pause(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    paused: bool,
) -> None:
    def stop_drawing() -> dict[str, Any]:
        assert _line(api, session_id) == _step("Making the starting picture", "Scene 2")
        if paused:
            assert pause(api, session_id) == {"paused": True}
        else:
            raise BlockedBySafetyFilter("The starting picture could not be drawn.")
        return {}

    fake_model.respond("draw_scene_picture", stop_drawing)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        *([] if paused else [turn(calls=[("give_up", {"reason": "Drawing failed."})])]),
    )
    calling(
        fake_model,
        say,
        *(
            ("start_scene_agent", {"scene": scene, "instruction": "Draw it.", "quotes": ["Go on"]})
            for scene in ((2, 3) if paused else (2,))
        ),
    )
    assert _line(api, session_id) is None  # A queued scene has no running operation yet.
    fake_model.respond("produce", turn(says="Paused." if paused else "Drawing stopped."))
    if paused:
        fake_model.respond("produce", turn(says="The scene is parked."))
    steps.run_held()

    assert _line(api, session_id) is None
    assert fake_model.edits_asked.count(("draw_scene_picture", "1152x2048")) == 1


def test_a_missing_step_line_is_recorded_for_developers_and_the_picture_still_finishes(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(**_: Any) -> StepLine:
        raise OSError("Recording unavailable")

    monkeypatch.setattr(StepLine.objects, "create", unavailable)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("give_up", {"reason": "The picture is ready."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Draw it.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    assert (
        "problem",
        "Could not record the step line for making the starting picture: Recording unavailable",
    ) in recorded(api, session_id)
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    assert any(warning["kind"] == "step_line_failed" for warning in warnings)
    polled = api.get(f"/api/sessions/{session_id}/messages/")
    assert "Recording unavailable" not in str(polled.json())
    assert any(
        attachment["kind"] == "picture" and attachment["scene"] == 2
        for message in polled.json()
        for attachment in message["attachments"]
    )


def test_a_line_that_cannot_be_deleted_stays_hidden_when_the_picture_is_ready(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    after_picture: list[dict[str, str] | None] = []

    def cannot_delete(_line: StepLine) -> None:
        raise OSError("Deletion unavailable")

    def picture_is_ready() -> Turn:
        after_picture.append(_line(api, session_id))
        return turn(calls=[("give_up", {"reason": "The picture is ready."})])

    monkeypatch.setattr(StepLine, "delete", cannot_delete)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent", turn(calls=[("draw_starting_picture", PICTURE_FORM)]), picture_is_ready
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Draw it.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    assert after_picture == [None]
    assert (
        "problem",
        "Could not clear the step line for making the starting picture: Deletion unavailable",
    ) in recorded(api, session_id)
    assert any(
        attachment["kind"] == "picture" and attachment["scene"] == 2
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        for attachment in message["attachments"]
    )
