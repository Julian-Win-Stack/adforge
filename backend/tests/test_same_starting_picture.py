"""Reasons for reusing a starting picture or its source photo for an owner's change."""

import re
from typing import Any

import pytest

from agents import reusable_media
from agents.loop import Refused
from agents.models import AskedChangeFiling, ToolCall
from agents.one_agent_changes import FileSceneChange
from agents.one_agent_filming import SAME_PICTURE_REASON_BLANK, SAME_PICTURE_REASON_HELP, FilmScene
from agents.product_shots import SAME_PICTURE_REASON_HELP as DRAW_REASON_HELP
from agents.product_shots import DrawProductShots, Redo, Shot
from chat import messages
from chat.models import Attachment, Message, Session
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.picture_rules import PICTURE_FIX_FACTS

from .conftest import HeldSteps
from .library_photos import label, page_photo
from .test_draw_product_shots import PEOPLE, shot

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


def _starting_picture(
    scene: Scene, *, version: int = 1, start_from: int | None = None
) -> ProducedItem:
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
        sent={"form": {"start_from": start_from}} if start_from is not None else None,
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


def _draw(scene: Scene, *named: dict[str, Any]) -> ToolCall:
    return _call(scene, DrawProductShots.name, {"people_place_light": PEOPLE, "shots": list(named)})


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


def test_one_reused_photo_leaves_the_entire_draw_and_filing_unstarted(
    scene: Scene, steps: HeldSteps
) -> None:
    original = page_photo(scene.job, label("side", "front", "blue", "Blue mug from the front"))
    other = page_photo(scene.job, label("side", "back", "blue", "Blue mug from the back"))
    scene.photo_this_way = str(original)
    scene.save(update_fields=["photo_this_way"])
    initial = _draw(scene, shot(scene.number))
    DrawProductShots.model_validate(initial.arguments).run(initial)
    previous = scene.steps.get()
    previous.status = SceneStep.Status.FINISHED
    previous.save(update_fields=["status"])
    run = previous.tool_call.scene_run
    assert run is not None
    run.starting_pictures = 1
    run.save(update_fields=["starting_pictures"])
    _starting_picture(scene, start_from=original)
    filing = _file_change(scene)
    earlier = scene.job.scenes.create(
        number=2, kind=Scene.Kind.SILENT, photo_this_way=str(original)
    )
    call = _draw(
        scene, shot(earlier.number, photo_this_way=other), shot(scene.number, photo_this_way=999)
    )

    with pytest.raises(Refused) as caught:
        DrawProductShots.model_validate(call.arguments).run(call)

    assert str(caught.value) == (
        f"Scene 1 was already drawn starting from library photo {original}. {PICTURE_FIX_FACTS} "
        "To draw from the same photo anyway, fill same_picture_reason: why will the same picture "
        "give a different result? Nothing was drawn and no try was used."
    )
    earlier.refresh_from_db()
    assert earlier.photo_this_way == str(original)
    assert not earlier.steps.exists()
    assert not filing.runs.exists()
    assert not ToolCall.objects.filter(session=call.session, call_id__startswith=f"{call.call_id}~")
    assert not steps.held
    run.refresh_from_db()
    assert run.finished_at is None and run.starting_pictures == 1

    retried = _draw(scene, shot(scene.number, same_picture_reason="Use it again."))
    DrawProductShots.model_validate(retried.arguments).run(retried)
    assert filing.runs.get().agent_fix.step.tool_call.arguments["photo_this_way"] == original


@pytest.mark.parametrize("case", ["first make", "another photo", "none", "old photo"])
def test_drawing_only_asks_about_the_source_of_the_latest_picture(
    scene: Scene, steps: HeldSteps, case: str
) -> None:
    original = page_photo(scene.job, label("side", "front", "blue", "Blue mug from the front"))
    other = page_photo(scene.job, label("side", "back", "blue", "Blue mug from the back"))
    scene.photo_this_way = {"none": "none", "another photo": str(other)}.get(case, str(original))
    scene.save(update_fields=["photo_this_way"])
    _starting_picture(scene, start_from=original)
    if case == "old photo":
        _starting_picture(scene, version=2, start_from=other)
    if case != "first make":
        _file_change(scene)
    args = {"photo_this_way": original} if case == "another photo" else {}
    call = _draw(scene, shot(scene.number, **args))

    assert DrawProductShots.model_validate(call.arguments).run(call).startswith("Started scenes 1")
    child = ToolCall.objects.get(session=call.session, call_id=f"{call.call_id}~1")
    expected = {"another photo": other, "none": None}.get(case, original)
    assert child.arguments.get("photo_this_way") == expected


def test_worker_restart_keeps_an_older_argument_form_drawing(
    scene: Scene, steps: HeldSteps
) -> None:
    original = page_photo(scene.job, label("side", "front", "blue", "Blue mug from the front"))
    _starting_picture(scene, start_from=original)
    _file_change(scene)
    same = {"photo_this_way": original}
    old = _draw(scene, shot(scene.number, **same))
    new = _draw(scene, shot(scene.number, **same, same_picture_reason="  "))
    omitted = _draw(scene, shot(scene.number, **same))
    omitted.form_version = DrawProductShots.form_version
    omitted.save(update_fields=["form_version"])
    omitted.refresh_from_db()
    context = {"restarted": True}

    with pytest.raises(Refused, match="already drawn starting from library photo"):
        DrawProductShots.model_validate(new.arguments, context=context).run(new)
    with pytest.raises(Refused, match="already drawn starting from library photo"):
        DrawProductShots.model_validate(omitted.arguments, context=context).run(omitted)

    assert (
        DrawProductShots.model_validate(old.arguments, context=context)
        .run(old)
        .startswith("Started scenes 1")
    )


@pytest.mark.parametrize("same_as_finished", [True, False])
def test_unusable_picture_rows_do_not_decide_whether_a_draw_needs_a_reason(
    scene: Scene, steps: HeldSteps, same_as_finished: bool
) -> None:
    original = page_photo(scene.job, label("side", "front", "blue", "Blue mug from the front"))
    other = page_photo(scene.job, label("side", "back", "blue", "Blue mug from the back"))
    _starting_picture(scene, start_from=original)
    partial = _starting_picture(scene, version=2, start_from=other)
    assert partial.step is not None
    partial.step.status = SceneStep.Status.FAILED
    partial.step.save(update_fields=["status"])
    missing = _starting_picture(scene, version=3, start_from=other)
    missing.file = ""
    missing.save(update_fields=["file"])
    _file_change(scene)
    call = _draw(scene, shot(scene.number, photo_this_way=original if same_as_finished else other))
    drawing = DrawProductShots.model_validate(call.arguments)

    if same_as_finished:
        with pytest.raises(Refused, match="already drawn starting from library photo"):
            drawing.run(call)
    else:
        assert drawing.run(call).startswith("Started scenes 1")


def test_the_draw_boxes_explain_when_to_give_a_reason() -> None:
    for model in (Shot, Redo):
        assert model.model_fields["same_picture_reason"].description == DRAW_REASON_HELP
    assert DRAW_REASON_HELP == (
        "Only when you draw for an owner's change starting from the same photo this scene's "
        "picture was already drawn from: why will the same picture give a different result? "
        "Any reason is taken as written. Blank otherwise."
    )
