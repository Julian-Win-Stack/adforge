from collections.abc import Sequence

import pytest
from django.db import connection
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import product_shots
from agents.look_check import FixProductPart
from agents.models import ToolCall
from agents.one_agent_pictures import EditScenePicture, MakeSceneEndPicture, edit_picture
from agents.product_shots import SHOT_TOOL, START_PHOTO_LINE
from agents.scene_agent import part_fix_zoom, zoom_after_draw
from agents.scene_agent.photos import (
    COLOUR_PHOTO_LINE,
    CUSTOMER_PHOTO_LINE,
    ONE_PHOTO_LINE,
    SelectedPhoto,
    edit_photos,
    evidence_photos,
    one_photo,
)
from gateway.fake import FakeModel
from gateway.gateway import charged_to
from gateway.models import ModelCall
from jobs import notices, product_look
from jobs.library import CustomerPhoto, LibraryEntry, PagePhoto, PictureLabel, add_to_library, entry
from jobs.models import Job, LibraryItem, ProducedItem, SceneStep

from .conftest import MUG_FRONT, MUG_SIDE, HeldSteps, handoffs, picture, recorded
from .test_draw_product_shots import (
    PEOPLE,
    customer_photo,
    shot,
    six_scenes,  # noqa: F401
)
from .test_part_fix_zoom import AT_LINE, BEFORE, found

EDIT_PURPOSE = "draw_scene_picture"
CHECK_PURPOSE = "check_scene_picture"
ZOOM, PUT_BACK = zoom_after_draw.PICTURE_PURPOSES
EMPTY_BOX = {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0}


def recorded_start(job: Job, *, colour: bool, photo: LibraryEntry | None = None) -> ProducedItem:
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
    source = photo or entry(job.product.library.get(number=1))
    photos = [
        SelectedPhoto(
            file=source.file,
            line=CUSTOMER_PHOTO_LINE
            if isinstance(source.source, CustomerPhoto)
            else ONE_PHOTO_LINE,
            library_number=source.number,
            original_file=source.file,
            customer_photo=isinstance(source.source, CustomerPhoto),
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
        sent={
            "form": {"start_from": source.number},
            "photos": [photo.model_dump() for photo in photos],
        },
    )


def start_change(
    start: ProducedItem, tool_class: type[EditScenePicture] | type[MakeSceneEndPicture]
) -> SceneStep:
    session = start.job.session
    assert session is not None
    arguments = {"scene": 1, "picture": start.pk, "change": "Move the mug closer.", "keep": []}
    tool = tool_class.model_validate(arguments)
    call = ToolCall.objects.create(
        session=session,
        job=start.job,
        agent="producer",
        tool=tool.name,
        call_id=f"{tool.name}-{start.pk}",
        arguments=arguments,
    )
    tool.run(call)
    return call.scene_steps.get()


def edit_start(start: ProducedItem) -> ProducedItem:
    step = start_change(start, EditScenePicture)
    with charged_to(step.tool_call, save_picture_intent=True):
        return edit_picture(step)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize(
    ("colour", "customer"),
    [(False, False), (True, False), (False, True)],
    ids=["one-photo", "with-colour-photo", "customer-photo"],
)
def test_edit_and_end_requests_and_checks_keep_the_shots_photo(
    steps: HeldSteps, fake_model: FakeModel, colour: bool, customer: bool, settings: Settings
) -> None:
    job = Job.objects.get()
    other_side = add_to_library(
        job,
        file_store.save("other-mug-side.png", MUG_SIDE),
        PictureLabel(kind="side", side="back", alone="yes", colour="green", label="Mug back."),
        PagePhoto(photo=3),
    )
    chosen = customer_photo(job) if customer else entry(job.product.library.get(number=1))
    start = recorded_start(job, colour=colour, photo=chosen)
    assert (start.sent or {})["photos"][0].get("customer_photo", False) is customer
    if customer:
        settings.CUSTOMER_PHOTOS = False
    photo = chosen.file
    extra = LibraryItem.objects.get(number=2).file
    edited = picture(1152, 2048, (20, 40, 60))
    zoomed = picture(1152, 2048, (80, 100, 120))

    def find_outside_lock(_: object) -> dict[str, dict[str, float]]:
        assert not connection.in_atomic_block
        return {"box": BEFORE}

    def put_back(images: Sequence[bytes]) -> bytes:
        assert not connection.in_atomic_block
        assert len(images) == 2
        return zoomed

    fake_model.draws(EDIT_PURPOSE, lambda _: edited)
    fake_model.answer_unscripted(product_look.BOX_PURPOSE, find_outside_lock)
    fake_model.draws(PUT_BACK, put_back)

    for tool_class, purpose in (
        (EditScenePicture, EDIT_PURPOSE),
        (EditScenePicture, EDIT_PURPOSE),
        (MakeSceneEndPicture, "make_end_picture"),
    ):
        step = start_change(start, tool_class)
        steps.run_next()
        made = step.produced.get()
        sent = handoffs(purpose)[-1]
        assert sent["pictures"] == [start.file, photo, *([extra] if colour else [])]
        check = ModelCall.objects.filter(job=job, purpose=CHECK_PURPOSE).last()
        assert check is not None
        [drawing, reference] = [image["key"] for image in check.images]
        assert drawing == made.file != start.file
        assert reference == photo
        assert other_side.file not in sent["pictures"]
        assert made.sent is not None
        if tool_class is EditScenePicture:
            assert file_store.read(made.file) == zoomed
            assert made.sent["form"]["small_zoom"]["kept"] is True
            last_zoom = handoffs(ZOOM)[-1]
            last_put_back = handoffs(PUT_BACK)[-1]
            [crop, source] = last_zoom["pictures"]
            assert crop != start.file and source == photo
            assert last_zoom["prompt"] == zoom_after_draw.SMALL_WORDS
            assert len(last_put_back["pictures"]) == 2
            assert last_put_back["prompt"] == part_fix_zoom.PUT_BACK_WORDS
            start = made
        else:
            assert "small_zoom" not in made.sent["form"]
    assert len(handoffs(ZOOM)) == len(handoffs(PUT_BACK)) == 2


@pytest.mark.django_db
@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize(
    ("reason", "before"),
    [
        ("at_or_over_zoom_line", AT_LINE),
        ("not_found", EMPTY_BOX),
        ("disabled", None),
        ("no_source", None),
    ],
)
def test_edit_skips_zoom_when_it_cannot_help(
    fake_model: FakeModel,
    settings: Settings,
    reason: str,
    before: dict[str, float] | None,
) -> None:
    start = recorded_start(Job.objects.get(), colour=False)
    if reason == "no_source":
        start.sent = {"form": {"description": "A mug on a table."}}
        start.save(update_fields=["sent"])
    settings.ZOOM_SMALL_AFTER_DRAW = reason != "disabled"
    if before is not None:
        found(fake_model, before)
    edited = picture(1152, 2048, (20, 40, 60))
    fake_model.draws(EDIT_PURPOSE, lambda _: edited)

    made = edit_start(start)

    assert made.sent is not None
    assert file_store.read(made.file) == edited
    if reason == "no_source":
        assert "small_zoom" not in made.sent["form"]
    else:
        zoom = made.sent["form"]["small_zoom"]
        assert zoom["reason"] == reason and zoom["ran"] is False
    finders = [call for call in handoffs(product_look.BOX_PURPOSE) if call.get("whole")]
    assert len(finders) == int(before is not None)
    assert not handoffs(ZOOM) and not handoffs(PUT_BACK)


@pytest.mark.django_db
@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize(
    ("reason", "after"),
    [("size", {**BEFORE, "right": 0.27}), ("size_unmeasured", EMPTY_BOX), ("failed", None)],
)
def test_edit_keeps_and_checks_the_edited_picture_when_zoom_is_dropped(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    reason: str,
    after: dict[str, float] | None,
) -> None:
    start = recorded_start(Job.objects.get(), colour=False)
    edited = picture(1152, 2048, (20, 40, 60))
    fake_model.draws(EDIT_PURPOSE, lambda _: edited)
    if after is None:
        found(fake_model, BEFORE)
        fake_model.respond(ZOOM, RuntimeError("Picture service failed."))
    else:
        found(fake_model, BEFORE, after)
        fake_model.draws(PUT_BACK, lambda _: picture(1152, 2048, (80, 100, 120)))

    made = edit_start(start)

    assert made.file != start.file and file_store.read(made.file) == edited
    assert made.sent is not None
    zoom = made.sent["form"]["small_zoom"]
    assert zoom["reason"] == reason and zoom["kept"] is False
    assert zoom["first_file"] == made.file
    check = ModelCall.objects.get(job=start.job, purpose=CHECK_PURPOSE)
    assert check.images[0]["key"] == made.file
    assert len(handoffs(ZOOM)) == 1
    assert len(handoffs(PUT_BACK)) == int(after is not None)
    assert len(recorded(api, session_id, kind=notices.SMALL_PRODUCT_ZOOM_DROPPED.name)) == 1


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
@pytest.mark.parametrize(
    "kind", ["named-shop-photo", "saved-customer-photo", "named-customer-photo"]
)
def test_edit_and_end_keep_the_photo_from_the_part_fix(steps: HeldSteps, kind: str) -> None:
    job = Job.objects.get()
    session = job.session
    assert session is not None
    repair_args: dict[str, object] = {"scene": 1, "part": "the handle", "what": "one handle"}
    customer = kind != "named-shop-photo"
    if customer:
        named = customer_photo(job)
        old = recorded_start(
            job, colour=False, photo=named if kind == "saved-customer-photo" else None
        )
    else:
        old = recorded_start(job, colour=True)
        named = add_to_library(
            job,
            file_store.save("other-mug-side.png", MUG_SIDE),
            PictureLabel(kind="side", side="back", alone="yes", colour="green", label="Mug back."),
            PagePhoto(photo=3),
        )
        job.product.photos.create(position=3, file=named.file)
    if kind != "saved-customer-photo":
        repair_args["photo"] = named.number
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
        assert handoffs(purpose)[-1]["pictures"] == [
            repaired.file,
            named.file,
            *([] if customer else [colour]),
        ]
        check = ModelCall.objects.filter(job=job, purpose="check_scene_picture").latest("pk")
        assert [each["key"] for each in check.images][1:] == [named.file]
        repaired = call.scene_steps.get().produced.get()
    repaired.sent = {**(repaired.sent or {}), "redrawn_from": repaired.pk}
    inherited = one_photo(repaired)
    assert inherited is not None and inherited.source.file == named.file
