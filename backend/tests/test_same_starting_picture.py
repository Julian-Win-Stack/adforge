"""Reasons for using a scene's starting picture again for an owner's change."""

import re
from typing import Any

import pytest

from agents import reusable_media
from agents.loop import Refused
from agents.models import AskedChangeFiling, ToolCall
from agents.one_agent_changes import FileSceneChange
from agents.one_agent_filming import SAME_PICTURE_REASON_BLANK, SAME_PICTURE_REASON_HELP, FilmScene
from chat import messages
from chat.models import Attachment, Message, Session
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.picture_rules import PICTURE_FIX_FACTS

from .conftest import HeldSteps
from .library_photos import label, page_photo

pytestmark = pytest.mark.django_db


@pytest.fixture
def scene(session_id: str) -> Scene:
    job = Job.start(Session.objects.get(pk=session_id))
    return job.scenes.create(number=1, kind=Scene.Kind.SILENT)


def _call(scene: Scene, tool: str, arguments: dict[str, Any]) -> ToolCall:
    session = scene.job.session
    assert session is not None
    return session.tool_calls.create(
        job=scene.job,
        agent="producer",
        tool=tool,
        call_id=f"{tool}-{scene.job.tool_calls.count()}",
        arguments=arguments,
    )


def _starting_picture(scene: Scene, *, version: int = 1) -> ProducedItem:
    step = scene.steps.create(
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        status=SceneStep.Status.FINISHED,
        tool_call=_call(scene, "draw_scene_picture", {"scene": scene.number}),
    )
    return scene.produced.create(
        kind=ProducedItem.Kind.STARTING_PICTURE,
        job=scene.job,
        step=step,
        version=version,
        file=f"picture-{version}.png",
    )


def _filmed(
    scene: Scene, picture: ProducedItem, *, status: SceneStep.Status = SceneStep.Status.FINISHED
) -> SceneStep:
    return scene.steps.create(
        kind=SceneStep.Kind.FILM_SCENE,
        status=status,
        tool_call=_call(scene, "earlier-film", {}),
        picture=picture,
    )


def _file_change(scene: Scene) -> AskedChangeFiling:
    quote = "Please have her turn more slowly."
    session = scene.job.session
    assert session is not None
    messages.add(session, role=Message.Role.USER, text=quote)
    tool = FileSceneChange(
        scene=scene.number,
        instruction=quote,
        quotes=[quote],
        new_asked_change=quote,
        product_looks_wrong=False,
    )
    call = _call(scene, tool.name, tool.model_dump())
    tool.run(call)
    return AskedChangeFiling.objects.get(tool_call=call)


def _film(scene: Scene, **extra: Any) -> ToolCall:
    return _call(
        scene,
        FilmScene.name,
        {"scene": scene.number, "description": "A still camera", "sounds": "Quiet room", **extra},
    )


def test_the_film_box_explains_when_to_give_a_reason() -> None:
    box = FilmScene.model_fields["same_picture_reason"]
    assert box.description == SAME_PICTURE_REASON_HELP
    assert box.default == ""


def test_filing_stays_available_after_the_same_picture_needs_a_reason(
    scene: Scene, steps: HeldSteps
) -> None:
    original = _starting_picture(scene)
    first = _film(scene)
    FilmScene.model_validate(first.arguments).run(first)
    first.scene_steps.update(status=SceneStep.Status.FINISHED)
    first_run = first.scene_run
    assert first_run is not None
    first_run.clips = 1
    first_run.save(update_fields=["clips"])
    filing = _file_change(scene)
    call = _film(scene)

    with pytest.raises(Refused) as caught:
        FilmScene.model_validate(call.arguments).run(call)

    assert str(caught.value) == SAME_PICTURE_REASON_BLANK.format(scene=scene.number)
    assert PICTURE_FIX_FACTS in str(caught.value)
    assert not call.scene_steps.exists() and not call.model_calls.exists()
    assert not filing.runs.exists() and not steps.held
    first_run.refresh_from_db()
    assert first_run.finished_at is None and first_run.clips == 1

    retried = _film(scene, same_picture_reason="Same frame; a slower camera move.")
    assert FilmScene.model_validate(retried.arguments).run(retried).startswith("Started filming")
    assert retried.scene_steps.get().picture == original
    assert filing.runs.get() == retried.scene_run


@pytest.mark.parametrize("case", ["first make", "new picture", "another scene", "failed film"])
def test_filming_only_asks_about_the_same_scenes_finished_take(
    scene: Scene, steps: HeldSteps, case: str
) -> None:
    original = _starting_picture(scene)
    if case == "another scene":
        other = scene.job.scenes.create(number=2, kind=Scene.Kind.SILENT)
        _filmed(other, original)
    elif case == "failed film":
        _filmed(scene, original, status=SceneStep.Status.FAILED)
    else:
        _filmed(scene, original)
    if case != "first make":
        _file_change(scene)
    starting = _starting_picture(scene, version=2) if case == "new picture" else original
    call = _film(scene, picture=starting.pk)

    assert FilmScene.model_validate(call.arguments).run(call).startswith("Started filming")
    assert call.scene_steps.get().picture == starting


def test_an_owner_change_can_film_from_examples_without_a_reason(
    scene: Scene, steps: HeldSteps
) -> None:
    _filmed(scene, _starting_picture(scene))
    _file_change(scene)
    example = page_photo(scene.job, label("side", "front", "blue", "Blue mug from the front"))
    call = _film(scene, examples=[example])

    assert FilmScene.model_validate(call.arguments).run(call).startswith("Started filming")
    assert call.scene_steps.get().picture is None


@pytest.mark.parametrize("another_alias", [False, True], ids=["source", "alias"])
def test_an_adopted_starting_picture_still_needs_a_reason(
    scene: Scene, steps: HeldSteps, another_alias: bool
) -> None:
    other = scene.job.scenes.create(number=2, kind=Scene.Kind.SILENT)
    source = _starting_picture(other)
    adopted = reusable_media.use_picture(_call(scene, "film", {}), scene, source)
    prior = _filmed(scene, adopted)
    prior.made_from = source
    prior.save(update_fields=["made_from"])
    picked = (
        reusable_media.use_picture(_call(scene, "film", {}), scene, source)
        if another_alias
        else source
    )
    _file_change(scene)
    call = _film(scene, picture=picked.pk)

    with pytest.raises(Refused, match=re.escape(SAME_PICTURE_REASON_BLANK.format(scene=1))):
        FilmScene.model_validate(call.arguments).run(call)

    assert not call.scene_steps.exists()


def test_worker_restart_keeps_an_older_argument_form_filming(
    scene: Scene, steps: HeldSteps
) -> None:
    _filmed(scene, _starting_picture(scene))
    _file_change(scene)
    old = _film(scene)
    context = {"restarted": True}
    new = _film(scene, same_picture_reason="  ")

    with pytest.raises(Refused, match=re.escape(SAME_PICTURE_REASON_BLANK.format(scene=1))):
        FilmScene.model_validate(new.arguments, context=context).run(new)

    assert (
        FilmScene.model_validate(old.arguments, context=context)
        .run(old)
        .startswith("Started filming")
    )


def test_showing_the_ad_also_makes_reuse_an_owner_change(scene: Scene, steps: HeldSteps) -> None:
    _filmed(scene, _starting_picture(scene))
    ad = scene.job.produced.create(kind=ProducedItem.Kind.FINISHED_AD, file="ad.mp4")
    session = scene.job.session
    assert session is not None
    shown = session.messages.create(role=Message.Role.AGENT, seq=1)
    shown.attachments.create(
        kind=Attachment.Kind.VIDEO, position=1, ad=scene.job.number, file=ad.file
    )
    call = _film(scene)

    with pytest.raises(Refused, match=re.escape(SAME_PICTURE_REASON_BLANK.format(scene=1))):
        FilmScene.model_validate(call.arguments).run(call)
