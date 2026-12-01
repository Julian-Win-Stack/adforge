"""The waiting bubble follows scene work through the chat's ordinary message poll."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from chat.models import StepLine
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter, Turn

from .conftest import CLIP_PRODUCT_OK, HeldSteps, handoffs, recorded
from .test_pause import pause
from .test_producer_auto_fix import failing
from .test_producer_broll import calling, run
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)


def _line(api: APIClient, session_id: str, *, after: int = 0) -> str | None:
    response = api.get(f"/api/sessions/{session_id}/messages/?after={after}")
    header = response.headers.get("X-Step-Line")
    return str(json.loads(header)) if header is not None else None


def test_the_chat_tracks_picture_checks_and_two_clip_attempts_without_agent_messages(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    seen: list[str | None] = []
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
        "Scene 2: making the starting picture",
        "Scene 2: checking the picture",
        "Scene 2: filming clip 1",
        "Scene 2: checking clip 1",
        "Scene 2: making the starting picture",
        "Scene 2: checking the picture",
        "Scene 2: filming clip 2",
        "Scene 2: checking clip 2",
    ]
    drawing, checking = picture_messages
    assert drawing == checking
    assert _line(api, session_id) is None
    for model in ("produce", "scene_agent", "check_scene_picture", "check_clip_product"):
        assert all(line not in str(handoffs(model)) for line in seen if line)


def test_the_newest_running_scene_line_gives_way_to_the_older_one_when_done(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    seen: list[str | None] = []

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
        "Scene 2: making the starting picture",
        "Scene 3: making the starting picture",
        "Scene 2: making the starting picture",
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
        assert _line(api, session_id) == "Scene 2: making the starting picture"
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
    after_picture: list[str | None] = []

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
