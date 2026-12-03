"""The Producer makes and publishes a scene through the current tools."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel

from .conftest import HeldSteps, paid_for, results_of
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, checked  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401

pytestmark = [pytest.mark.django_db(transaction=True)]


def test_retired_clip_and_picture_tools_cannot_start_work(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    calling(
        fake_model,
        say,
        ("make_clip", {"scene": 2}),
        ("make_starting_picture", {"scene": 2, "note": None}),
    )

    assert not steps.held
    assert results_of("make_clip")[-1].startswith("Failed:")
    assert results_of("make_starting_picture")[-1].startswith("Failed:")


def test_producer_keeps_owner_exclusions_when_replacing_drawing_references(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    calling(
        fake_model,
        say,
        ("set_references", {"scene": 2, "pictures": [{"number": 1, "for": "state"}]}),
    )
    assert not results_of("set_references")[-1].startswith("Refused:")
    calling(fake_model, say, ("set_references", {"scene": 2, "pictures": [], "exclude": [1]}))
    calling(fake_model, say, draw(2, picks=[{"library_item": 1, "take": "Copy the glaze."}]))
    assert "owner excluded" in results_of("draw_scene_picture")[-1].casefold()
    assert not steps.held and "draw_scene_picture" not in paid_for()


def test_keeping_a_clip_shows_it_once_in_the_owners_chat(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: object,
    session_id: str,
) -> None:
    from typing import cast

    from rest_framework.test import APIClient

    from .scene_script import make_scene_clip

    make_scene_clip(fake_model, steps, say)
    messages = cast(APIClient, api).get(f"/api/sessions/{session_id}/").json()["messages"]
    clips = [
        attachment
        for message in messages
        for attachment in message["attachments"]
        if attachment["kind"] == "video" and attachment["scene"] == 2
    ]
    assert len(clips) == 1
    assert clips[0]["sent"]["starting_picture"]
