"""The waiting bubble follows the work of making an ad through chat."""

from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest
from rest_framework.test import APIClient

from chat.models import Session, StepLine
from gateway.fake import FakeModel, turn
from jobs import assembly
from jobs.models import Job

from .conftest import FACTS_OK, NO_CHOICES, HeldSteps
from .test_producer_assemble import ads_shown, finish
from .test_producer_broll import BROLL_PLAN
from .test_scene_step_lines import _line

pytestmark = pytest.mark.django_db(transaction=True)


def test_the_chat_tracks_the_person_place_music_and_joining_in_order(
    fake_model: FakeModel,
    page_read: str,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str | None] = []

    def watch() -> dict[str, Any]:
        seen.append(_line(api, session_id))
        return {}

    fake_model.respond("produce", turn(calls=[("plan_ad", {})]), turn(says="Here's the plan."))
    fake_model.respond("plan_ad", BROLL_PLAN)
    say("Plan it")

    fake_model.respond("draw_person", watch)
    fake_model.respond(
        "produce", turn(calls=[("create_person", {})]), turn(says="Meet the presenter.")
    )
    say("Make the presenter")
    assert _line(api, session_id) is None

    fake_model.respond("make_scene_person_in_room", watch)
    fake_model.respond("make_scene_room", watch)
    fake_model.respond(
        "produce",
        turn(calls=[("set_place", {"scene": 1, "new_place": "A sunny kitchen."})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(says="The script and place are ready."),
    )
    fake_model.respond("fact_check", FACTS_OK)
    say("Use a sunny kitchen for scene 1, and check the plan.")
    assert _line(api, session_id) is None

    fake_model.respond("make_music", watch)
    finish(fake_model, steps, say)
    assert _line(api, session_id) is None

    join = assembly.join

    def watch_join(*args: Any, **kwargs: Any) -> float | None:
        history = api.get(f"/api/sessions/{session_id}/messages/").json()
        assert (history[-1]["role"], history[-1]["text"]) == ("agent", "I'll join the clips.")
        seen.append(_line(api, session_id, after=history[-1]["seq"]))
        return join(*args, **kwargs)

    monkeypatch.setattr(assembly, "join", watch_join)
    fake_model.respond(
        "produce",
        turn(says="I'll join the clips.", calls=[("assemble_ad", {})]),
        turn(says="Here's your ad!"),
    )
    say("Put the ad together")

    assert seen == [
        "Making the person",
        "Making the place",
        "Making the place",
        "Making the music",
        "Joining the ad",
    ]
    assert len(ads_shown(api, session_id)) == 1
    assert _line(api, session_id) is None


def test_an_abandoned_producer_line_is_hidden_when_its_session_is_taken_over(
    api: APIClient, session_id: str
) -> None:
    job = Job.objects.create(session_id=session_id)
    old_copy = uuid4()
    session = Session.objects.filter(pk=session_id)
    session.update(producer_copy=old_copy)
    StepLine.objects.create(job=job, action="Making the music", producer_copy=old_copy)
    assert _line(api, session_id) == "Making the music"

    session.update(producer_copy=uuid4())

    assert _line(api, session_id) is None
