import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents import product_shots
from agents.look_check import FixProductPart
from agents.models import ToolCall
from agents.one_agent_pictures import EditScenePicture, MakeSceneEndPicture
from agents.product_shots import SHOT_TOOL, START_PHOTO_LINE
from agents.scene_agent.photos import (
    COLOUR_PHOTO_LINE,
    ONE_PHOTO_LINE,
    SelectedPhoto,
    edit_photos,
    evidence_photos,
    one_photo,
)
from gateway.models import ModelCall
from jobs import notices
from jobs.library import PagePhoto, PictureLabel, add_to_library
from jobs.models import Job, LibraryItem, ProducedItem, SceneStep

from .conftest import MUG_FRONT, MUG_SIDE, HeldSteps, handoffs, recorded
from .test_draw_product_shots import (
    PEOPLE,
    shot,
    six_scenes,  # noqa: F401
)


def recorded_start(job: Job, *, colour: bool) -> ProducedItem:
    scene = job.scenes.get(number=1)
    session = job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool=SHOT_TOOL,
        call_id="first-shot",
        arguments={},
    )
    step = scene.steps.create(
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        status=SceneStep.Status.FINISHED,
        tool_call=call,
        **SceneStep.snapshot(scene),
    )
    source = LibraryItem.objects.get(number=1)
    photos = [
        SelectedPhoto(
            file=source.file, line=ONE_PHOTO_LINE, library_number=1, original_file=source.file
        )
    ]
    if colour:
        extra = LibraryItem.objects.get(number=2)
        photos.append(
            SelectedPhoto(
                file=extra.file,
                line=f"Image 2: {COLOUR_PHOTO_LINE.format(colour='green')}",
                library_number=2,
                original_file=extra.file,
            )
        )
    return scene.produced.create(
        job=job,
        step=step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file=file_store.save("one-photo-start.png", MUG_FRONT),
        ruling={"status": "passed"},
        sent={"form": {"start_from": 1}, "photos": [photo.model_dump() for photo in photos]},
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("colour", [False, True], ids=["one-photo", "with-colour-photo"])
def test_edit_and_end_requests_and_checks_keep_the_shots_photo(
    steps: HeldSteps, colour: bool
) -> None:
    job = Job.objects.get()
    session = job.session
    assert session is not None
    other_side = add_to_library(
        job,
        file_store.save("other-mug-side.png", MUG_SIDE),
        PictureLabel(kind="side", side="back", alone="yes", colour="green", label="Mug back."),
        PagePhoto(photo=3),
    )
    start = recorded_start(job, colour=colour)
    photo = LibraryItem.objects.get(number=1).file
    extra = LibraryItem.objects.get(number=2).file

    for tool_class, purpose in (
        (EditScenePicture, "draw_scene_picture"),
        (EditScenePicture, "draw_scene_picture"),
        (MakeSceneEndPicture, "make_end_picture"),
    ):
        arguments = {"scene": 1, "picture": start.pk, "change": "Move the mug closer.", "keep": []}
        tool = tool_class.model_validate(arguments)
        call = ToolCall.objects.create(
            session=session,
            job=job,
            agent="producer",
            tool=tool.name,
            call_id=f"{tool.name}-{start.pk}",
            arguments=arguments,
        )
        tool.run(call)
        steps.run_next()

        sent = handoffs(purpose)[-1]
        assert sent["pictures"] == [start.file, photo, *([extra] if colour else [])]
        check = ModelCall.objects.filter(job=job, purpose="check_scene_picture").last()
        assert check is not None
        [drawing, reference] = [image["key"] for image in check.images]
        assert drawing != start.file
        assert reference == photo
        assert other_side.file not in sent["pictures"]
        if isinstance(tool, EditScenePicture):
            start = call.scene_steps.get().produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)


@pytest.mark.django_db
@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("how", ["legacy", "kept", "paste", "drawn"])
def test_other_picture_records_have_no_single_shop_photo(how: str) -> None:
    picture = recorded_start(Job.objects.get(), colour=False)
    if how == "legacy":
        picture.sent["photos"][0]["line"] = START_PHOTO_LINE  # type: ignore[index]
    else:
        picture.sent = {"form": {"how": how}}
    assert one_photo(picture) is None


@pytest.mark.django_db
@pytest.mark.usefixtures("six_scenes")
def test_edit_keeps_a_scene_plate_and_whole_shop_model() -> None:
    picture = recorded_start(Job.objects.get(), colour=False)
    other = LibraryItem.objects.get(number=2)
    shop_model = SelectedPhoto(
        file=other.file, line="Image 8: Keep the person.", library_number=2, whole_shop_model=True
    )
    plate = SelectedPhoto(file="scene-plate.png", line="Image 9: Keep the room.", scene_picture=12)
    view = SelectedPhoto(file="page-crop.png", line="Image 6: Page view.", page_view=True)
    reference = one_photo(picture)
    assert reference is not None

    sent = edit_photos(picture, [shop_model, plate, view], making="edited picture", shot=reference)

    assert [(photo.file, photo.line.split(":", 1)[0]) for photo in sent] == [
        (reference.source.file, "Image 2"),
        (other.file, "Image 3"),
        (plate.file, "Image 4"),
    ]


@pytest.mark.django_db
@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("link", ["missing-photo-id", "self"])
def test_invalid_ancestry_keeps_valid_evidence_and_records_the_problem(
    api: APIClient, session_id: str, link: str
) -> None:
    picture = recorded_start(Job.objects.get(), colour=False)
    saved = picture.sent or {}
    source = saved["photos"][0]
    picture.sent = {
        "edited_from": picture.pk if link == "self" else link,
        "photos": [source, {"line": "A damaged optional reference"}],
    }
    picture.save(update_fields=["sent"])

    assert one_photo(picture) is None
    assert [photo.file for photo in evidence_photos(picture)] == [source["file"]]
    failures = recorded(api, session_id, kind=notices.PICTURE_EVIDENCE_INCOMPLETE.name)
    assert any(
        "repeats picture" in str(row) if link == "self" else "is invalid" in str(row)
        for row in failures
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("six_scenes")
def test_a_bad_optional_photo_row_leaves_the_saved_source_available() -> None:
    picture = recorded_start(Job.objects.get(), colour=False)
    saved = picture.sent or {}
    saved["photos"].append({"line": "A damaged optional reference"})

    reference = one_photo(picture)

    assert reference is not None
    assert reference.source.file == saved["photos"][0]["file"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("six_scenes")
def test_a_redo_never_draws_from_replacement_pixels_at_the_saved_library_number(
    steps: HeldSteps, api: APIClient, session_id: str
) -> None:
    job = Job.objects.get()
    start = recorded_start(job, colour=False)
    reference = one_photo(start)
    assert reference is not None
    session = job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="check_product_look",
        call_id="owner-redo",
        arguments={},
    )
    with_old_photo = {
        "group": "old-shot",
        "cast": [],
        "shots": [shot(1)],
        "people_place_light": PEOPLE,
    }
    product_shots._start_shot(
        call,
        None,
        with_old_photo,
        0,
        "Move the mug closer.",
        photo_this_way=reference.source.library_number,
        source_file=reference.source.file,
    )
    LibraryItem.objects.filter(number=1).update(file=file_store.save("different-mug.png", MUG_SIDE))
    steps.run_next()

    assert not handoffs(product_shots.SHOT_PURPOSE)
    assert recorded(api, session_id, kind=notices.SHOT_REDO_SOURCE_CHANGED.name)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("six_scenes")
def test_edit_and_end_keep_the_named_photo_from_the_part_fix(steps: HeldSteps) -> None:
    job = Job.objects.get()
    session = job.session
    assert session is not None
    old = recorded_start(job, colour=True)
    named = add_to_library(
        job,
        file_store.save("other-mug-side.png", MUG_SIDE),
        PictureLabel(kind="side", side="back", alone="yes", colour="green", label="Mug back."),
        PagePhoto(photo=3),
    )
    job.product.photos.create(position=3, file=named.file)
    repair_args = {"scene": 1, "part": "the handle", "what": "one handle", "photo": named.number}
    repair_call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool=FixProductPart.name,
        call_id="named-repair",
        arguments=repair_args,
    )
    FixProductPart.model_validate(repair_args).run(repair_call)
    repaired = job.scenes.get(number=1).produced.latest("version")
    assert repaired.pk != old.pk
    shot = one_photo(repaired)
    assert shot is not None and shot.source.file == named.file
    colour = LibraryItem.objects.get(number=2).file

    for tool_class, purpose in (
        (EditScenePicture, "draw_scene_picture"),
        (MakeSceneEndPicture, "make_end_picture"),
    ):
        args = {"scene": 1, "picture": repaired.pk, "change": "Move the mug closer.", "keep": []}
        tool = tool_class.model_validate(args)
        call = ToolCall.objects.create(
            session=session,
            job=job,
            agent="producer",
            tool=tool.name,
            call_id=f"{tool.name}-{repaired.pk}",
            arguments=args,
        )
        tool.run(call)
        steps.run_next()
        assert handoffs(purpose)[-1]["pictures"] == [repaired.file, named.file, colour]
        check = ModelCall.objects.filter(job=job, purpose="check_scene_picture").latest("pk")
        expected = [repaired.file, named.file] if purpose == "make_end_picture" else [named.file]
        assert [each["key"] for each in check.images][1:] == expected
        repaired = call.scene_steps.get().produced.get()
    repaired.sent = {**(repaired.sent or {}), "redrawn_from": repaired.pk}
    inherited = one_photo(repaired)
    assert inherited is not None and inherited.source.file == named.file
