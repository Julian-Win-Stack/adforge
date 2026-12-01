"""The scene card shows each saved clip before its check and the scene run finish."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn

from .conftest import CLIP_PRODUCT_OK, HeldSteps
from .test_producer_auto_fix import FLOATS, failing
from .test_producer_broll import calling, run
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, picture_checked  # noqa: F401


@pytest.mark.django_db(transaction=True)
def test_saved_clips_reach_the_scene_card_while_their_checks_run(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    def on_card() -> list[tuple[int, str | None, str, str]]:
        response = api.get(f"/api/sessions/{session_id}/scenes/")
        assert response.status_code == 200
        card = next(each for each in response.json() if each["scene"] == 2)
        return [
            (clip["number"], clip.get("status"), clip["verdict"], clip["problem"])
            for clip in card["versions"]
        ]

    while_checking = []

    def judge(_: Any) -> dict[str, Any]:
        while_checking.append(on_card())
        return failing(FLOATS) if len(while_checking) == 1 else CLIP_PRODUCT_OK

    fake_model.answer_unscripted("check_clip_product", judge)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", {"form": {**FILM["form"], "camera": "The phone tracks the hand"}})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["Go on"]}),
    )
    run(fake_model, steps)

    assert while_checking == [
        [(1, "checking", "not_checked", "")],
        [(1, "redoing", "fail", FLOATS), (2, "checking", "not_checked", "")],
    ]
    assert on_card() == [(1, None, "fail", FLOATS), (2, "kept", "pass", "")]
