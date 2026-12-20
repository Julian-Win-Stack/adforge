"""The waiting bubble follows background scene work through the chat poll."""

import json
from collections.abc import Callable
from typing import Any, cast

import pytest
from rest_framework.test import APIClient

from chat.models import StepLine
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter
from jobs.models import AgentFixTry, ProducedItem

from .conftest import CLIP_PRODUCT_OK, HeldSteps, recorded
from .test_one_agent_film import film, product_plan
from .test_one_agent_scene_pictures import draw
from .test_pause import pause
from .test_producer_auto_fix import failing
from .test_producer_broll import calling
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.parametrize("the_plan", [product_plan()], indirect=True),
]


def _line(api: APIClient, session_id: str, *, after: int = 0) -> dict[str, str] | None:
    response = api.get(
        f"/api/sessions/{session_id}/messages/?after={after}",
        headers={"X-Step-Line-Format": "parts"},
    )
    header = response.headers.get("X-Step-Line")
    return cast(dict[str, str], json.loads(header)) if header is not None else None


def _step(action: str, place: str = "") -> dict[str, str]:
    return {"place": place, "action": action}


@pytest.fixture
def ready(planned: None, fake_model: FakeModel) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


@pytest.mark.usefixtures("ready")
def test_the_chat_tracks_picture_checks_and_two_clip_attempts(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    seen: list[dict[str, str] | None] = []

    def watch() -> dict[str, Any]:
        seen.append(_line(api, session_id))
        return {}

    def picture() -> dict[str, Any]:
        watch()
        return PICTURE_PASSES

    def clip(answer: dict[str, Any]) -> Callable[[], dict[str, Any]]:
        def judge() -> dict[str, Any]:
            watch()
            return answer

        return judge

    fake_model.respond("draw_scene_picture", watch, watch)
    fake_model.respond("check_scene_picture", picture, picture)
    fake_model.respond("make_clip", watch, watch)
    fake_model.respond(
        "check_clip_product", clip(failing("The mug shape changed.")), clip(CLIP_PRODUCT_OK)
    )
    for call in (
        draw(),
        film(why="Filming clip 1"),
        draw(description="Frame the handle from the other side."),
        film(why="Filming clip 2"),
    ):
        calling(fake_model, say, call)
        steps.run_held()

    assert seen == [
        _step("Making the starting picture", "Scene 1"),
        _step("Checking the picture", "Scene 1"),
        _step("Filming clip 1", "Scene 1"),
        _step("Checking clip 1", "Scene 1"),
        _step("Making the starting picture", "Scene 1"),
        _step("Checking the picture", "Scene 1"),
        _step("Filming clip 2", "Scene 1"),
        _step("Checking clip 2", "Scene 1"),
    ]
    assert AgentFixTry.objects.filter(clip__isnull=False).count() == 2
    assert _line(api, session_id) is None


@pytest.mark.usefixtures("ready")
def test_the_newest_running_scene_line_gives_way_to_the_older_one_when_done(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    seen: list[dict[str, str] | None] = []

    def first_picture() -> dict[str, Any]:
        seen.append(_line(api, session_id))
        steps.run_next()
        seen.append(_line(api, session_id))
        return {}

    def second_picture() -> dict[str, Any]:
        seen.append(_line(api, session_id))
        return {}

    fake_model.respond("draw_scene_picture", first_picture, second_picture)
    calling(fake_model, say, draw(), draw(2))
    steps.run_held()

    assert seen == [
        _step("Making the starting picture", "Scene 1"),
        _step("Making the starting picture", "Scene 2"),
        _step("Making the starting picture", "Scene 1"),
    ]
    assert _line(api, session_id) is None


@pytest.mark.usefixtures("ready")
@pytest.mark.parametrize("paused", [False, True], ids=["failed", "paused-with-a-queued-scene"])
def test_a_scene_line_clears_when_the_work_fails_or_pauses(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    paused: bool,
) -> None:
    def stop_drawing() -> dict[str, Any]:
        assert _line(api, session_id) == _step("Making the starting picture", "Scene 1")
        if paused:
            assert pause(api, session_id) == {"paused": True}
        else:
            raise BlockedBySafetyFilter("The starting picture could not be drawn.")
        return {}

    fake_model.respond("draw_scene_picture", stop_drawing)
    calling(fake_model, say, draw(), *([draw(2)] if paused else []))
    assert _line(api, session_id) is None
    steps.run_held()

    assert _line(api, session_id) is None
    assert fake_model.edits_asked.count(("draw_scene_picture", "1152x2048")) == 1


@pytest.mark.usefixtures("ready")
@pytest.mark.parametrize("unavailable", ["creation", "deletion"])
def test_a_broken_step_line_is_recorded_and_the_picture_still_finishes(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
    unavailable: str,
) -> None:
    def unavailable_create(**_: Any) -> StepLine:
        raise OSError("Recording unavailable")

    def unavailable_delete(_line: StepLine) -> None:
        raise OSError("Deletion unavailable")

    if unavailable == "creation":
        monkeypatch.setattr(StepLine.objects, "create", unavailable_create)
        operation, problem = "record", "Recording unavailable"
    else:
        monkeypatch.setattr(StepLine, "delete", unavailable_delete)
        operation, problem = "clear", "Deletion unavailable"

    calling(fake_model, say, draw())
    steps.run_held()

    assert _line(api, session_id) is None
    assert (
        "problem",
        f"Could not {operation} the step line for making the starting picture: {problem}",
    ) in recorded(api, session_id)
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    assert any(warning["kind"] == "step_line_failed" for warning in warnings)
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert problem not in str(messages)
    # The picture still finishes; its card shows it once it is filmed (#1970).
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()
