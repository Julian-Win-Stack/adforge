"""The waiting bubble follows the work of making an ad through chat."""

import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any, Never
from uuid import uuid4

import pytest
from django.conf import settings
from django.utils import timezone
from rest_framework.test import APIClient

from agents import producer_versions
from agents.models import ToolCall
from chat.models import Session, StepLine
from gateway.fake import FakeModel, turn
from jobs import assembly, step_lines, work
from jobs.card_parts import CardParts
from jobs.models import Job, SceneStep

from .conftest import FACTS_OK, NO_CHOICES, REVIEW_FIRST_AD, HeldSteps, plan_for_scenes, results_of
from .test_producer_assemble import ads_shown, finish
from .test_producer_broll import BROLL_PLAN
from .test_scene_step_lines import _line, _step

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
    from .test_write_plan import free_plan_from

    seen: list[dict[str, str] | None] = []
    fake_model.answer_unscripted("produce", lambda _: turn())

    def watch() -> dict[str, Any]:
        seen.append(_line(api, session_id))
        return {}

    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", free_plan_from(plan_for_scenes(BROLL_PLAN)))]),
        turn(says="Here's the plan."),
    )
    say("Plan it")

    fake_model.respond("draw_person", watch, watch)
    fake_model.respond(
        "produce", turn(calls=[("create_person", {})]), turn(says="Meet the presenter.")
    )
    say("Make the presenter")
    assert _line(api, session_id) is None

    fake_model.respond(
        "produce",
        turn(calls=[("set_place", {"scene": 1, "new_place": "A sunny kitchen."})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(says="The script and place are ready."),
    )
    fake_model.respond("fact_check", FACTS_OK)
    say("Use a sunny kitchen for scene 1, and check the plan.")
    [place] = results_of("set_place")
    assert place.startswith("Made and showed scene 1"), place
    assert _line(api, session_id) is None

    fake_model.respond("make_music", watch)
    finish(fake_model, steps, say)
    assert _line(api, session_id) is None

    def watch_joining() -> None:
        history = api.get(f"/api/sessions/{session_id}/messages/").json()
        assert (history[-1]["role"], history[-1]["text"]) == ("agent", "I'll join the clips.")
        seen.append(_line(api, session_id, after=history[-1]["seq"]))

    timeline = work.ad_timeline
    card = work.end_card_parts
    join = assembly.join

    def watch_timeline(*args: Any, **kwargs: Any) -> work.AdTimeline:
        watch_joining()
        return timeline(*args, **kwargs)

    def watch_card(*args: Any, **kwargs: Any) -> CardParts:
        watch_joining()
        return card(*args, **kwargs)

    def watch_join(*args: Any, **kwargs: Any) -> float | None:
        watch_joining()
        return join(*args, **kwargs)

    def fail_during_preparation(*_args: object, **_kwargs: object) -> Never:
        watch_joining()
        raise assembly.AssemblyFailed("The end card image could not be read.")

    monkeypatch.setattr(producer_versions, "end_card_parts", fail_during_preparation)
    fake_model.respond(
        "produce",
        turn(says="I'll join the clips.", calls=[("assemble_ad", {})]),
        turn(says="I couldn't join the clips."),
    )
    say("Put the ad together")
    assert ads_shown(api, session_id) == []
    assert _line(api, session_id) is None

    monkeypatch.setattr(work, "ad_timeline", watch_timeline)
    monkeypatch.setattr(producer_versions, "end_card_parts", watch_card)
    monkeypatch.setattr(assembly, "join", watch_join)
    fake_model.respond(
        "produce",
        turn(says="I'll join the clips.", calls=[("assemble_ad", {})]),
        turn(calls=[REVIEW_FIRST_AD]),
        turn(says="Here's your ad!"),
    )
    say("Try putting the ad together again")

    assert seen == [
        _step("Making the person"),
        _step("Making the place", "Scene 1"),
        _step("Making the music"),
        _step("Joining the ad"),
        _step("Joining the ad"),
        _step("Joining the ad"),
        _step("Joining the ad"),
    ]
    assert len(ads_shown(api, session_id)) == 1
    assert _line(api, session_id) is None


def test_the_waiting_bubble_names_the_ad_for_each_operation(
    api: APIClient, session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    first = Job.start(session)
    second = Job.start(session)
    scene = second.scenes.create(number=2)
    call = ToolCall.objects.create(
        session=session,
        job=second,
        agent="producer",
        tool="film",
        call_id="scene-two",
        arguments={"ad": 2, "scene": 2},
    )
    step = scene.steps.create(
        kind=SceneStep.Kind.FILM_SCENE,
        status=SceneStep.Status.RUNNING,
        taken_at=timezone.now(),
        tool_call=call,
    )

    with step_lines.showing(first, step_lines.JOINING_AD):
        assert _line(api, session_id) == _step("Joining ad 1")
        with step_lines.showing(second, "filming clip 1", scene_step=step):
            assert _line(api, session_id) == _step("Filming clip 1", "Ad 2 · scene 2")
        with step_lines.showing(
            second, "The label was hidden. I’ll film it from the front.", scene_step=step
        ):
            assert _line(api, session_id) == _step(
                "The label was hidden. I’ll film it from the front.", "Ad 2 · scene 2"
            )
        with step_lines.showing(second, step_lines.MAKING_PLACE, scene=scene):
            assert _line(api, session_id) == _step("Making the place", "Ad 2 · scene 2")
        with step_lines.showing(second, step_lines.MAKING_PERSON):
            assert _line(api, session_id) == _step("Making the person", "Ad 2")
        with step_lines.showing(second, step_lines.MAKING_MUSIC):
            assert _line(api, session_id) == _step("Making the music", "Ad 2")
        with step_lines.showing(session, step_lines.FETCHING_PAGE):
            assert _line(api, session_id) == _step("Fetching the page")
        assert _line(api, session_id) == _step("Joining ad 1")
    assert _line(api, session_id) is None


def test_old_tabs_still_get_a_string_while_new_tabs_get_place_and_action(
    api: APIClient, session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    Job.start(session)
    second = Job.start(session)
    scene = second.scenes.create(number=2)
    url = f"/api/sessions/{session_id}/messages/?after=0"

    with step_lines.showing(second, "filming clip 1", scene=scene):
        old = api.get(url)
        assert json.loads(old.headers["X-Step-Line"]) == "Ad 2 · scene 2: filming clip 1"
        assert "X-Step-Line-Format" in old.headers["Vary"]
        assert _line(api, session_id) == _step("Filming clip 1", "Ad 2 · scene 2")

    with step_lines.showing(second, "Making the music"):
        assert json.loads(api.get(url).headers["X-Step-Line"]) == "Ad 2 · making the music"
        assert _line(api, session_id) == _step("Making the music", "Ad 2")


@pytest.mark.parametrize("claim_ended", ["heartbeat expired", "stopped", "replaced"])
def test_an_abandoned_producer_line_is_hidden_when_its_claim_ends(
    api: APIClient, session_id: str, claim_ended: str
) -> None:
    job = Job.start(Session.objects.get(pk=session_id))
    old_copy = uuid4()
    session = Session.objects.filter(pk=session_id)
    session.update(producer_copy=old_copy, producer_running=True, producer_beat_at=timezone.now())
    StepLine.objects.create(job=job, action="Making the music", producer_copy=old_copy)
    assert _line(api, session_id) == _step("Making the music")

    if claim_ended == "heartbeat expired":
        dead_since = timezone.now() - timedelta(seconds=settings.PRODUCER_DEAD_AFTER_SECONDS + 1)
        session.update(producer_beat_at=dead_since)
    elif claim_ended == "stopped":
        session.update(producer_running=False)
    else:
        session.update(producer_copy=uuid4())

    assert _line(api, session_id) is None
