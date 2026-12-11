"""Saved scene history and the live Producer tools used by card tests."""

from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest
from django.utils import timezone

from adforge import file_store
from agents.models import ToolCall
from gateway.fake import FakeModel, turn
from jobs import plan_edits
from jobs.models import HISTORICAL_SCENE_WORK, AgentFix, ProducedItem, Scene, SceneStep

from .conftest import REVIEW_FIRST_AD, HeldSteps, photo, plan_for_scenes, results_of
from .legacy_ads import archived_broll_checked  # noqa: F401 (a fixture)
from .legacy_records import legacy_assemble_through_the_chat
from .test_free_scene_plan import free_from_checked
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import BROLL_PLAN, calling, check_broll_plan
from .test_write_plan import with_plan_detail

PICTURE_PASSES = {
    "product_same": {"passes": True, "says": "The product matches."},
    "physics": {"passes": True, "says": "Everything is possible."},
    "product_ready": {"passes": True, "says": "The mug is ready to pour into."},
}


@pytest.fixture
def checked_cards(fake_model: FakeModel, page_read: str, say: Callable[..., None]) -> None:
    plan = plan_for_scenes(BROLL_PLAN)
    plan["idea"] = "Show how a familiar product fits into the morning."
    plan["key_moment"] = 1
    plan["scenes"] = [free_from_checked({"start_photo": None, **scene}) for scene in plan["scenes"]]
    fake_model.respond(
        "produce", turn(calls=[("write_plan", with_plan_detail(plan))]), turn(says="Plan ready.")
    )
    say("Plan the ad.")
    assert results_of("write_plan")[-1].startswith("Saved 3 scenes")
    check_broll_plan(fake_model, say)


@pytest.fixture
def archived_card_ad(
    archived_broll_checked: None,  # noqa: F811
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
) -> ProducedItem:
    ad = legacy_assemble_through_the_chat(fake_model, steps, say)
    calling(fake_model, say, REVIEW_FIRST_AD)
    return ad


@pytest.fixture
def made_card_ad(
    checked_cards: None, fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None]
) -> ProducedItem:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    calling(fake_model, say, *(draw(number) for number in (1, 2, 3)))
    steps.run_held()
    calling(fake_model, say, *(film(number) for number in (1, 2, 3)))
    steps.run_held()
    calling(fake_model, say, *(keep(number) for number in (1, 2, 3)))
    calling(fake_model, say, ("create_music", {}), ("assemble_ad", {}), REVIEW_FIRST_AD)
    return ProducedItem.objects.get(kind=ProducedItem.Kind.FINISHED_AD)


def edit_scene_fields(scene: Scene, **changes: object) -> dict[str, object]:
    current = free_from_checked(plan_edits.scene_plan(scene).model_dump())
    current["purpose"] = None
    if scene.people is not None:
        current.pop("saved_person_in_shot", None)
        current.update(people=scene.people, speaker=scene.speaker or None)
    return {**current, **changes}


def finish_scene(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    number: int,
    *,
    seconds: int | None = None,
) -> ProducedItem:
    fake_model.answer_unscripted("produce", lambda _: turn())
    duration = {"seconds": seconds} if seconds is not None else {}
    calling(fake_model, say, film(number, **duration))
    filming = results_of("film")[-1]
    assert filming.startswith("Started"), filming
    steps.run_held()
    calling(fake_model, say, keep(number))
    kept = results_of("keep_clip")[-1]
    assert kept.startswith("Kept"), (kept, results_of("film")[-1])
    return (
        Scene.objects.get(number=number).produced.filter(kind=ProducedItem.Kind.CLIP).latest("pk")
    )


def draw_version(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    number: int,
    note: str,
    *,
    seconds: int | None = None,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "produce",
        turn(calls=[file_change(number, note), draw(number, description=note)]),
        turn(says="I started the picture."),
    )
    say(note)
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    steps.run_held()
    finish_scene(fake_model, steps, say, number, seconds=seconds)


def file_change(number: int, note: str) -> tuple[str, dict[str, object]]:
    return (
        "file_scene_change",
        {
            "product_looks_wrong": False,
            "scene": number,
            "instruction": note,
            "quotes": [note],
            "new_asked_change": note,
        },
    )


def saved_run(scene: Scene) -> tuple[SceneStep, AgentFix]:
    session = scene.job.session
    assert session is not None
    now = timezone.now()
    call = ToolCall.objects.create(
        session=session,
        job=scene.job,
        agent="producer",
        tool="start_scene_agent",
        call_id=f"stored-scene-{uuid4()}",
        arguments={"scene": scene.number},
        finished_at=now,
    )
    step = scene.steps.create(
        tool_call=call,
        kind=HISTORICAL_SCENE_WORK,
        status=SceneStep.Status.FINISHED,
        finished_at=now,
        **SceneStep.snapshot(scene),
    )
    fix = AgentFix.objects.create(
        step=step, door=AgentFix.Door.OWNER, is_scene_agent=True, finished_at=now
    )
    fix.scene_runs.create(number=1, instruction=scene.shows, finished_at=now)
    return step, fix


def saved_picture(
    scene: Scene, *, start: ProducedItem | None = None, sent: dict[str, Any] | None = None
) -> ProducedItem:
    step, _ = saved_run(scene)
    kind = (
        ProducedItem.Kind.END_PICTURE if start is not None else ProducedItem.Kind.STARTING_PICTURE
    )
    number = scene.produced.filter(kind=kind).count() + 1
    return scene.produced.create(
        job=scene.job,
        step=step,
        kind=kind,
        file=file_store.save(f"stored/{step.pk}/{kind}.png", photo(1)),
        version=number,
        made_from=start,
        sent=sent,
    )
