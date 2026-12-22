"""Product shots drawn and checked from one real photo each, including redos.
Outside services are faked."""

from collections.abc import Callable
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from django.db.models import F
from django.utils import timezone
from PIL import Image
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import one_agent_scenes, product_shots, tasks
from agents.loop import Refused
from agents.models import ToolCall
from agents.one_agent_pictures import CUSTOMER_PHOTO_KEEP_REFUSAL, EditScenePicture, UseShopPhoto
from agents.one_agent_scenes import NONE_IN_VIEW
from agents.producer import PRODUCER
from agents.replan_go import MAKING_A_REPLAN
from agents.scene_agent import page_views, shot_photo
from agents.scene_agent.picture_check import check
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from bench.redo import redo as redo_on_bench
from chat.models import Session
from gateway import catalog
from gateway.fake import FakeModel, turn
from gateway.gateway import charged_to
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, StepFinished
from jobs import frame_words, notices, on_screen_check, product_edges, product_look, real_pictures
from jobs.library import (
    CustomerPhoto,
    FrameWords,
    LibraryEntry,
    LookFrame,
    OwnerPhoto,
    PagePhoto,
    PictureLabel,
    Side,
    WordBlock,
    add_to_library,
)
from jobs.models import (
    Job,
    LibraryItem,
    ProducedItem,
    ReferencePhoto,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.picture_rules import BEFORE_FILM_FACT

from .conftest import (
    MUG_FRONT,
    MUG_SIDE,
    HeldSteps,
    WorkerStopped,
    handoffs,
    picture,
    recorded,
    results_of,
)
from .test_erase_frame_words import OVERLAY, look_with
from .test_one_agent_film import film
from .test_scene_pictures import PICTURE_PASSES
from .test_use_shop_photo_new_place import plain_photo

pytestmark = pytest.mark.django_db(transaction=True)

PEOPLE = "No people. A pale wooden windowsill in soft morning light."
SIZE = "about 10 cm tall, about the height of a hand; the whole mug shows"


@pytest.fixture
def six_scenes(session_id: str, fake_model: FakeModel) -> None:
    """An ad planned with six product scenes and two real photos of the product."""
    job = Job.start(Session.objects.get(pk=session_id))
    job.product.product_name = "Stoneware mug"
    job.product.save(update_fields=["product_name"])
    photos: tuple[tuple[Side, bytes], ...] = (("front", MUG_FRONT), ("side", MUG_SIDE))
    for number, (side, data) in enumerate(photos, 1):
        file = file_store.save(f"mug-{side}.png", data)
        job.product.photos.create(position=number, file=file)
        label = PictureLabel(
            kind="side", side=side, alone="yes", colour="green", label=f"The mug from the {side}."
        )
        add_to_library(job, file, label, PagePhoto(photo=number))
    job.status = Job.Status.PLANNED
    job.product_photos = [1]
    job.save(update_fields=["status", "product_photos"])
    for number in range(1, 7):
        job.scenes.create(
            number=number,
            kind=Scene.Kind.BROLL,
            shows=f"The mug, shot {number}.",
            line="Look at the details.",
            on_screen="product",
            starts_from="drawn",
            photo_this_way="1",
            sound="voice_over",
            seconds=5,
            saved_person_in_shot=False,
        )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    # The drawing and redo reference tests use a close-up whose edge can't be painted around.
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": ["right"], "whole_product": False}
    )


MUG_WORDS = [{"item": "the mug", "words": "STONEWARE"}]


def shot(scene: int, **details: Any) -> dict[str, Any]:
    return {
        "scene": scene,
        "description": f"Shot {scene}: the mug alone on the sill, close, handle to the right.",
        "real_size": SIZE,
        "product_words": NONE_IN_VIEW,
        "on_product": "nothing",
        "photo_this_way": None,
        **details,
    }


def shots(*scenes: int, **details: Any) -> tuple[str, dict[str, Any]]:
    return "draw_product_shots", {
        "people_place_light": PEOPLE,
        "shots": [shot(scene) for scene in scenes],
        **details,
    }


def redo(
    *changes: tuple[int, str], same_picture_reason: str = "The saved photo still fits."
) -> tuple[str, dict[str, Any]]:
    return "draw_product_shots", {
        "people_place_light": PEOPLE,
        "redo": [
            {
                "scene": scene,
                "change": change,
                **({"same_picture_reason": same_picture_reason} if same_picture_reason else {}),
            }
            for scene, change in changes
        ],
    }


def drawn(fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, *calls: Any) -> None:
    fake_model.respond("produce", turn(calls=list(calls)))
    say("Draw the product shots.")
    steps.run_held()


def start_shots(arguments: dict[str, Any]) -> str:
    job = Job.objects.get()
    session = job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="draw_product_shots",
        call_id="test-product-shots",
        arguments=arguments,
    )
    return product_shots.DrawProductShots.model_validate(arguments).run(call)


def add_back_photo() -> str:
    job = Job.objects.get()
    back = file_store.save("mug-back.png", MUG_FRONT)
    job.product.photos.create(position=3, file=back)
    add_to_library(
        job,
        back,
        PictureLabel(kind="side", side="back", alone="yes", colour="green", label="The back."),
        PagePhoto(photo=3),
    )
    return back


def customer_photo(
    job: Job, *, side: Side = "side", option: str = "", face: bool = False
) -> LibraryEntry:
    file = file_store.save("customer-mug.png", MUG_SIDE)
    photo = job.product.photos.create(position=3, file=file, from_customer=True, has_face=face)
    return add_to_library(
        job,
        file,
        PictureLabel(
            kind="side",
            side=side,
            alone="yes",
            colour="green",
            option=option,
            label="A view of the mug.",
            person="none",
        ),
        CustomerPhoto(photo=photo.position),
    )


def sizes(fake_model: FakeModel, purpose: str) -> list[str]:
    return [size for asked, size in fake_model.edits_asked if asked == purpose]


def starting_pictures() -> dict[int, ProducedItem]:
    return {
        item.scene.number: item  # type: ignore[union-attr]
        for item in ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
        .select_related("scene")
        .order_by("pk")
    }


def sent_record(picture: ProducedItem) -> dict[str, Any]:
    assert picture.sent is not None
    return dict(picture.sent)


def form(picture: ProducedItem) -> dict[str, Any]:
    return dict(sent_record(picture)["form"])


def bare_key(picture: ProducedItem) -> str:
    return str(form(picture)["bare_first"]["bare_key"])


HAND = "A hand holds the mug by its handle."
LEMON = "A slice of lemon rests on the rim."


def touched(*on: str) -> tuple[str, dict[str, Any]]:
    """Shots 1, 2, ... with these on_product words."""
    return "draw_product_shots", {
        "people_place_light": PEOPLE,
        "shots": [shot(scene, on_product=words) for scene, words in enumerate(on, 1)],
    }


# --- One call: each shot bare first, then what touches it added -------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_each_shot_draws_and_checks_from_its_one_photo(fake_model: FakeModel) -> None:
    small = {"box": {"left": 0.1, "top": 0.1, "right": 0.2, "bottom": 0.2}}
    fake_model.respond(product_look.BOX_PURPOSE, small, small)
    fake_model.draws(product_shots.SHOT_PURPOSE, lambda _: picture(1152, 2048, (30, 50, 70)))
    zoomed = picture(1152, 2048, (80, 100, 120))
    fake_model.draws("zoom_small_put_back", lambda _: zoomed)
    Scene.objects.filter(number=1).update(photo_this_way="1")
    arguments = shots(1)[1]
    arguments["shots"] = [shot(1, photo_this_way=None, on_product=HAND)]
    start_shots(arguments)
    tasks.run_scene_step(SceneStep.objects.get().pk)

    (draw,) = handoffs(product_shots.SHOT_PURPOSE)
    checked = ModelCall.objects.get(purpose="check_scene_picture")
    photo = LibraryItem.objects.get(number=1).file
    [zoom] = handoffs("zoom_small_product")
    [put_back] = handoffs("zoom_small_put_back")
    made = starting_pictures()[1]
    assert zoom["pictures"][1:] == [photo]
    assert len(put_back["pictures"]) == 2
    assert checked.images[0]["key"] == made.file
    assert file_store.read(made.file) == zoomed
    assert form(made)["small_zoom"]["kept"] is True
    assert draw["pictures"] == [photo]
    assert [image["key"] for image in checked.images][1:] == [photo]
    assert draw["prompt"].splitlines()[0] == product_shots.ONE_PHOTO_LINE
    assert product_shots.ON_PRODUCT_LINE.format(on_product=HAND) in draw["prompt"]
    assert PRODUCT_DESIGN_LINE not in draw["prompt"]
    assert draw["prompt"].splitlines()[-3:] == [
        product_shots.ONE_PHOTO_PRODUCT,
        product_shots.ONE_PHOTO_SCENE,
        product_shots.ONE_PHOTO_END,
    ]
    assert not handoffs(product_shots.ADD_PURPOSE)
    assert form(starting_pictures()[1])["start_from"] == 1


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("cut_source", [False, True])
def test_a_draw_from_the_wrong_side_is_retried_once_with_a_matching_whole_photo(
    fake_model: FakeModel, api: APIClient, session_id: str, cut_source: bool
) -> None:
    from django.db import connection

    from agents.scene_agent.photos import one_photo

    job = Job.objects.get()
    photo = LibraryItem.objects.get(number=1).file
    replacement = LibraryItem.objects.get(number=2).file
    LibraryItem.objects.filter(number=2).update(words=FrameWords().model_dump(mode="json"))
    fake_model.respond(product_edges.PURPOSE, {"edges_cut": [], "whole_product": True})
    [candidate] = [item for item in real_pictures.real_pictures(job) if item.number == 2]
    assert product_edges.mark(job, candidate).whole
    if cut_source:
        fake_model.respond(
            "count_shot_source_product",
            {"box": {"left": 0.25, "top": 0.25, "right": 0.5, "bottom": 0.5}, "worn": False},
        )
    fake_model.respond(
        product_look.BOX_PURPOSE,
        {"box": {"left": 0.1, "top": 0.1, "right": 0.2, "bottom": 0.2}},
        {"box": {"left": 0.1, "top": 0.1, "right": 0.2, "bottom": 0.2}},
    )

    def facing(request: Any) -> dict[str, str]:
        assert not connection.in_atomic_block
        assert request.model == catalog.SCENE_PICTURE_VISION_MODEL
        assert len(request.images) == 1
        return {"side": "side", "second_side": "front"}

    fake_model.answer_unscripted("shot_side_after_draw", facing)
    fake_model.draws(product_shots.SHOT_PURPOSE, lambda _: picture(1152, 2048, (30, 50, 70)))
    Scene.objects.filter(number=1).update(photo_this_way="1")
    start_shots(shots(shots=[shot(1, on_product=HAND)])[1])
    tasks.run_scene_step(SceneStep.objects.get().pk)

    first, redraw = handoffs(product_shots.SHOT_PURPOSE)
    [first_source] = first["pictures"]
    assert (first_source != photo) is cut_source
    assert redraw["pictures"] == [replacement]
    assert redraw["prompt"] == first["prompt"]
    [question] = ModelCall.objects.filter(purpose="shot_side_after_draw")
    first_draw = ModelCall.objects.filter(purpose=product_shots.SHOT_PURPOSE).first()
    assert first_draw is not None and isinstance(first_draw.output, dict)
    assert [image["key"] for image in question.images] == [first_draw.output["file"]]
    made = starting_pictures()[1]
    chosen = one_photo(made)
    assert chosen is not None and chosen.source.file == replacement
    assert form(made)["side_after_draw"]["second_side"] == "front"
    assert form(made)["side_after_draw"]["kept"] is True
    assert len(handoffs("count_shot_source_product")) == 1
    assert form(made)["source_preparation"]["cut"] is cut_source
    assert handoffs("zoom_small_product")[0]["pictures"][1:] == [replacement]
    checked = ModelCall.objects.get(purpose="check_scene_picture")
    assert [image["key"] for image in checked.images] == [made.file, replacement]
    assert Scene.objects.get(number=1).photo_this_way == "2"
    assert SceneAgentRun.objects.get().starting_pictures == 1
    assert any(
        "What only library photo 1 shows is guessed" in line and "Ways on:" in line
        for line in sent_record(made)["code_changes"]
    )
    assert all("cut in close" not in line for line in sent_record(made)["code_changes"])
    assert recorded(api, session_id, kind="shot_side_redrawn")


@pytest.mark.usefixtures("six_scenes")
def test_a_small_source_is_cropped_for_the_draw_and_saved_whole_as_evidence(
    fake_model: FakeModel,
    steps: HeldSteps,
) -> None:
    from agents.scene_agent.photos import one_photo

    fake_model.respond(
        "count_shot_source_product",
        {"box": {"left": 0.25, "top": 0.25, "right": 0.5, "bottom": 0.5}, "worn": False},
    )
    small = {"box": {"left": 0.1, "top": 0.1, "right": 0.2, "bottom": 0.2}}
    fake_model.respond(product_look.BOX_PURPOSE, small, small)
    fake_model.draws(product_shots.SHOT_PURPOSE, lambda _: picture(1152, 2048, (30, 50, 70)))
    fake_model.respond("shot_side_after_draw", {"side": "front", "second_side": "none"})
    start_shots(shots(1)[1])
    steps.run_next()

    photo = LibraryItem.objects.get(number=1).file
    [draw] = handoffs(product_shots.SHOT_PURPOSE)
    [cut] = draw["pictures"]
    assert cut != photo
    assert Image.open(BytesIO(file_store.read(cut))).size == (1024, 764)
    made = starting_pictures()[1]
    source = one_photo(made)
    assert source is not None and source.source.file == photo
    checked = ModelCall.objects.get(purpose="check_scene_picture")
    assert [image["key"] for image in checked.images][1:] == [photo]
    [zoom] = handoffs("zoom_small_product")
    assert zoom["pictures"][1:] == [photo]
    preparation = form(made)["source_preparation"]
    assert form(made)["side_after_draw"]["first_label"] == "front"
    assert preparation["pixels"] == 100
    assert preparation["cut_edges"] == [85, 64, 215, 161]
    assert any(shot_photo.GUESSED_LINE in line for line in sent_record(made)["code_changes"])

    arguments = {"scene": 1, "picture": made.pk, "change": "Darken the wall.", "keep": []}
    edit = EditScenePicture.model_validate(arguments)
    call = side_check_call("edit-after-cropped-draw", arguments)
    call.tool = edit.name
    call.save(update_fields=["tool"])
    edit.run(call)
    steps.run_next()
    [sent_edit] = handoffs("draw_scene_picture")
    assert sent_edit["pictures"] == [made.file, photo]
    assert len(handoffs("count_shot_source_product")) == 1


@pytest.mark.usefixtures("six_scenes")
def test_a_planned_shop_person_is_drawn_from_the_cleaned_photo_with_the_ads_cast(
    fake_model: FakeModel, steps: HeldSteps
) -> None:
    scene = Scene.objects.get(number=1)
    job = scene.job
    job.cast = [{"name": "Mia", "looks": "Short dark hair.", "gender": "woman", "voice": ""}]
    job.save(update_fields=["cast"])
    scene.people = ["Mia"]
    scene.photo_this_way = "2"
    scene.photo_showing_shot = "2"
    scene.save(update_fields=["people", "photo_this_way", "photo_showing_shot"])
    portrait = file_store.save("cast-mia.png", MUG_SIDE)
    job.produced.create(kind=ProducedItem.Kind.PORTRAIT, cast_name="Mia", file=portrait)
    cleaned = file_store.save("shop-photo-without-caption.png", MUG_SIDE)
    words = FrameWords(
        blocks=[WordBlock(left=10, top=90, right=70, bottom=98, on_product=False)], erased=cleaned
    )
    LibraryItem.objects.filter(number=2).update(person="body", words=words.model_dump(mode="json"))
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )

    # No drawn_because: the shop's own person is the reason the plan's photo is drawn from.
    start_shots(shots(shots=[shot(1)])[1])
    steps.run_held()

    assert not handoffs("draw_around_real_photo")
    (draw,) = handoffs(product_shots.SHOT_PURPOSE)
    assert draw["pictures"] == [cleaned, portrait]
    original = LibraryItem.objects.get(number=2).file
    side = ModelCall.objects.get(purpose="shot_side_check")
    assert [image["key"] for image in side.images] == [original]
    child = ToolCall.objects.get(tool=product_shots.SHOT_TOOL)
    assert child.arguments["side_source_file"] == original
    assert "source_file" not in child.arguments
    checked = ModelCall.objects.get(purpose="check_scene_picture")
    assert [image["key"] for image in checked.images][1:] == [cleaned]
    picture = starting_pictures()[1]
    assert form(picture)["start_from"] == 2
    sent = sent_record(picture)["photos"][0]
    assert sent["file"] == cleaned
    assert sent["original_file"] == original


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("customer", [False, True], ids=["shop", "customer"])
def test_an_unchecked_page_photo_is_checked_and_cleaned_before_the_draw(
    fake_model: FakeModel, customer: bool
) -> None:
    scene = Scene.objects.get(number=1)
    number = customer_photo(scene.job).number if customer else 2
    photo = scene.job.product.library.get(number=number)
    assert photo.words is None
    fake_model.respond(frame_words.PHOTO_PURPOSE, look_with(OVERLAY))
    fake_model.draws(frame_words.ERASE_PURPOSE, lambda _: MUG_SIDE)
    fake_model.respond(frame_words.PHOTO_ERASE_CHECK_PURPOSE, look_with())

    selected, reason = product_shots._starting_photo(scene, number, clean=True)

    assert not reason and selected is not None
    photo.refresh_from_db()
    assert photo.words is not None
    assert selected.file == photo.words["erased"] != photo.file
    assert selected.original_file == photo.file
    assert selected.customer_photo is customer
    assert len(handoffs(frame_words.PHOTO_PURPOSE)) == len(handoffs(frame_words.ERASE_PURPOSE)) == 1


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("over_product", [True, False])
def test_a_known_caption_never_falls_through_to_the_draw(
    fake_model: FakeModel, api: APIClient, session_id: str, over_product: bool
) -> None:
    scene = Scene.objects.get(number=1)
    overlay = OVERLAY.model_copy(update={"on_product": over_product})
    LibraryItem.objects.filter(number=2).update(
        words=FrameWords(blocks=[overlay]).model_dump(mode="json")
    )

    def refuse(_pictures: Any) -> bytes:
        raise BlockedBySafetyFilter("The edit was refused.")

    fake_model.draws(frame_words.ERASE_PURPOSE, refuse)
    selected, reason = product_shots._starting_photo(scene, 2, clean=True)

    assert selected is None
    expected = (
        product_shots.PHOTO_CAPTIONS_ON_PRODUCT
        if over_product
        else product_shots.PHOTO_CAPTIONS_NOT_ERASED
    )
    assert reason == expected
    assert recorded(api, session_id, kind=notices.SHOT_PHOTO_CAPTIONS_UNAVAILABLE.name) == [
        ("info", product_shots.PHOTO_CAPTION_FAILURE.format(scene=1, photo=2, why=expected))
    ]


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize(
    ("person", "cast_members", "worn", "customer", "kept"),
    [
        ("body", False, False, False, True),
        ("body", True, True, False, True),
        ("hands only", True, False, False, True),
        ("none", True, False, False, True),
        ("", True, False, False, True),
        ("body", True, False, True, False),
    ],
)
def test_matching_the_cast_preserves_keepable_photos_and_customer_face_handling(
    fake_model: FakeModel, person: str, cast_members: bool, worn: bool, customer: bool, kept: bool
) -> None:
    scene = Scene.objects.get(number=1)
    row = scene.job.product.library.get(number=2)
    row.person = person
    if customer:
        row.source = LookFrame(video=1, second=1, customer=True).model_dump()
    row.save(update_fields=["person", "source"])
    if cast_members:
        scene.job.cast = [
            {
                "name": "Mia",
                "looks": "Dark hair.",
                "gender": "woman",
                "voice": "",
                "worn_photo": 2 if worn else None,
            }
        ]
        scene.job.save(update_fields=["cast"])
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )

    item, why = one_agent_scenes.around_picture(scene, 2, None, polish=False, match_cast=True)

    assert (item is not None) is kept
    assert why == (
        "a customer's face, and no cast member with a portrait to give it" if customer else ""
    )


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize(
    ("asked", "saved", "shows_product", "number"),
    [(2, "1", True, 2), (None, "1", True, 1), (None, "2", False, 2), (999, "1", True, 1)],
)
def test_the_source_is_resolved_before_any_picture_request(
    api: APIClient,
    session_id: str,
    steps: HeldSteps,
    asked: int | None,
    saved: str,
    shows_product: bool,
    number: int,
) -> None:
    scene = Scene.objects.get(number=1)
    scene.photo_this_way = saved
    if not shows_product:
        scene.product_motion = "not shown"
    scene.save(update_fields=["photo_this_way", "product_motion"])

    answer = start_shots(shots(shots=[shot(1, photo_this_way=asked)])[1])

    scene.refresh_from_db()
    assert scene.photo_this_way == str(number)
    assert scene.steps.get().tool_call.arguments["photo_this_way"] == number
    assert len(steps.held) == 1
    assert not handoffs(product_shots.SHOT_PURPOSE)
    if asked == 999:
        assert "Code ignored library photo 999 for scene 1's photo_this_way." in answer
        assert recorded(api, session_id, kind=notices.SHOT_START_PHOTO_LEFT_OUT.name) == [
            (
                "info",
                "Code ignored library photo 999 for scene 1's photo_this_way. "
                "It is not among the ad's original library items.",
            )
        ]


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("asked", [None, 999])
def test_no_usable_source_refuses_before_any_picture_request(asked: int | None) -> None:
    Scene.objects.filter(number=1).update(photo_this_way="")
    with pytest.raises(Refused, match="Nothing was drawn") as refused:
        start_shots(shots(shots=[shot(1, photo_this_way=asked)])[1])
    assert ("photo_this_way is blank" if asked is None else "library photo 999") in str(
        refused.value
    )
    assert not SceneStep.objects.exists()
    assert not handoffs(product_shots.SHOT_PURPOSE)


def test_a_saved_shot_before_the_required_photo_box_still_loads() -> None:
    old = shot(1)
    del old["photo_this_way"]
    arguments = shots(shots=[old])[1]
    tool = product_shots.DrawProductShots.model_validate(
        arguments, context={"restarted": True, "form_version": 2}
    )
    assert tool.shots[0].photo_this_way is None
    assert "photo_this_way" not in arguments["shots"][0]


@pytest.mark.usefixtures("six_scenes")
def test_a_different_planned_colour_sends_one_colour_only_photo() -> None:
    Job.objects.update(product_colour="blue")
    LibraryItem.objects.filter(number=2).update(colour="blue")
    start_shots(shots(1)[1])
    tasks.run_scene_step(SceneStep.objects.get().pk)

    (draw,) = handoffs(product_shots.SHOT_PURPOSE)
    source, colour = LibraryItem.objects.order_by("number").values_list("file", flat=True)
    assert draw["pictures"] == [source, colour]
    lines = draw["prompt"].splitlines()
    assert lines[1] == f"Image 2: {product_shots.COLOUR_PHOTO_LINE.format(colour='blue')}"
    assert lines[-3] == product_shots.ONE_PHOTO_COLOUR.format(colour="blue")
    checked = ModelCall.objects.get(purpose="check_scene_picture")
    assert [image["key"] for image in checked.images][1:] == [source]


@pytest.mark.usefixtures("six_scenes")
def test_product_sources_cannot_return_as_extra_scene_references() -> None:
    scene = Scene.objects.get(number=1)
    label = PictureLabel(kind="side", side="front", alone="yes", colour="green", label="A photo.")
    own = file_store.save("owner-product.png", MUG_FRONT)
    owner_product = add_to_library(scene.job, own, label, OwnerPhoto(original=own)).number
    prop = file_store.save("owner-prop.png", MUG_SIDE)
    ReferencePhoto.objects.create(scene=scene, file=prop, thing="A table", use="picture")
    owner_prop = add_to_library(scene.job, prop, label, OwnerPhoto(original=prop)).number
    frame = file_store.save("rejected-frame.png", MUG_SIDE)
    rejected = add_to_library(scene.job, frame, label, LookFrame(video=1, second=1)).number
    LibraryItem.objects.filter(number=rejected).update(on_screen=on_screen_check.FAILS)
    scene.scene_pictures = [
        {"number": number, "for": "content"} for number in (owner_product, owner_prop, rejected)
    ]
    scene.save(update_fields=["scene_pictures"])

    start_shots(shots(1)[1])
    tasks.run_scene_step(SceneStep.objects.get().pk)

    (draw,) = handoffs(product_shots.SHOT_PURPOSE)
    assert draw["pictures"] == [LibraryItem.objects.get(number=1).file, prop]


@pytest.mark.usefixtures("six_scenes")
def test_a_sourced_shot_reserves_space_for_the_owners_part(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_views, "MOST_PICTURES", 1)
    Scene.objects.filter(number=1).update(
        owner_part={"what": "Lid", "source": "invented", "looks": "A flat green lid."},
    )
    with pytest.raises(Refused, match="The picture model takes at most 1 reference photos"):
        start_shots(shots(1)[1])
    assert not SceneStep.objects.exists()
    assert not handoffs(product_shots.SHOT_PURPOSE)


@pytest.mark.usefixtures("six_scenes")
def test_six_shots_are_one_group_each_drawn_on_its_own(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2, 3, 4, 5, 6))

    firsts = handoffs(product_shots.SHOT_PURPOSE)
    assert len(firsts) == 6
    assert len({request["details"]["group"] for request in firsts}) == 1
    pictures = starting_pictures()
    assert sorted(pictures) == [1, 2, 3, 4, 5, 6]
    assert [form(pictures[n])["wide"]["index"] for n in range(1, 7)] == [0, 1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    "words",
    [
        '"nothing"',
        "'Nothing.'",
        "\u201cnone\u201d.",
        "\u2018n/a.\u2019",
        '"Nothing touches it".',
        "nothing",
        "Nothing.",
        "  NONE ",
        "no",
        "N/A",
        "Nothing touches it.",
        "nothing on it",
        "",
    ],
)
def test_nothing_on_the_product_makes_no_second_call(words: str) -> None:
    assert not product_shots.adds_on_product(words)


@pytest.mark.parametrize(
    "words", [HAND, "Nothing touches the box. A hand holds a slice.", "nothing..", "a lid"]
)
def test_anything_else_on_the_product_is_added(words: str) -> None:
    assert product_shots.adds_on_product(words)


# --- The Producer gets each shot as a drawn picture -------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_the_producer_sees_each_shot_with_its_findings_and_films_it(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    keepable = LibraryItem.objects.get(number=2).file
    customer = customer_photo(Job.objects.get())
    counted = {"box": {"left": 0, "top": 0, "right": 1, "bottom": 1}, "worn": False}
    fake_model.respond("count_shot_source_product", counted, counted)
    side_seen = {"side": "side", "second_side": "none"}
    fake_model.respond("shot_side_after_draw", side_seen, side_seen)
    fake_model.answer_unscripted(
        product_edges.PURPOSE,
        lambda request: (
            {"edges_cut": [], "whole_product": True}
            if request.images[0].key in (keepable, customer.file)
            else {"edges_cut": ["right"], "whole_product": False}
        ),
    )
    Scene.objects.filter(number=1).update(photo_this_way="2")
    Scene.objects.filter(number=2).update(photo_this_way=str(customer.number))
    drawn(
        fake_model,
        say,
        steps,
        shots(shots=[shot(1, on_product=HAND, product_words=MUG_WORDS), shot(2)]),
    )
    first = starting_pictures()[1]
    # The plan's keepable photo 2 starts a new drawing with every box the shot gave.
    assert not handoffs("draw_around_real_photo")
    assert form(first)["start_from"] == 2
    [drawn_first, second] = handoffs(product_shots.SHOT_PURPOSE)
    for words in (shot(1)["description"], PEOPLE, SIZE, HAND, "STONEWARE"):
        assert words in drawn_first["prompt"]
    side_questions = handoffs("shot_side_check")
    assert [each["shot"] for each in side_questions] == [
        shot(1)["description"],
        shot(2)["description"],
    ]
    assert form(starting_pictures()[2])["source_preparation"]["pixels"] >= 500
    assert form(starting_pictures()[2])["side_after_draw"]["side"] == "side"
    assert second["pictures"] == [customer.file, first.file]
    checks = ModelCall.objects.filter(
        purpose="check_scene_picture", tool_call__scene_steps__scene__number=2
    )
    [check] = checks
    assert [image["key"] for image in check.images][1:] == [customer.file]
    assert Scene.objects.get(number=1).photo_this_way == "2"
    fake_model.respond("produce", turn(calls=[film(1, product_words_shot="action shot")]))
    say("Film the first shot.")

    seen = [
        event
        for event in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(event, StepFinished) and "starting picture is ready" in event.text
    ]
    assert len(seen) == 2
    assert one_agent_scenes.KEPT_AROUND.format(scene=1, photo=2) not in seen[0].text
    assert all("Starting picture" in event.text and event.pictures for event in seen)
    assert SIZE in seen[1].text
    assert (
        seen[1].text.count(
            product_shots.STARTED_FROM_CUSTOMER_PHOTO.format(scene=2, photo=customer.number)
        )
        == 1
    )
    [(_, use)] = recorded(api, session_id, kind=notices.CUSTOMER_PHOTO_DRAWN_FROM.name)
    assert use.endswith("exists: yes.")
    assert all(event.text.endswith(BEFORE_FILM_FACT) for event in seen)
    [answer] = results_of("film")
    assert answer.startswith("Started"), answer
    [call] = results_of("draw_product_shots")
    assert "Started scenes 1, 2" in call

    Scene.objects.filter(number=2).update(photo_this_way="2", plan_photo_this_way=None)
    fake_model.respond("produce", turn(calls=[redo((2, "Leave more space above the mug."))]))
    say("Redo the second shot.")
    # Run only the redo while the first shot's clip is still queued.
    [_, redo_step] = steps.held
    steps.held.remove(redo_step)
    tasks.run_scene_step(redo_step)
    assert form(starting_pictures()[2])["start_from"] == 2
    assert not handoffs("draw_around_real_photo")
    assert "Leave more space above the mug." in handoffs(product_shots.SHOT_PURPOSE)[-1]["prompt"]


@pytest.mark.usefixtures("six_scenes")
def test_the_producers_conversation_holds_only_its_own_call(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    fake_model.respond("produce", turn(says="Both shots are drawn."))
    say("How are they?")

    used = [
        getattr(event, "tool", None) for event in fake_model.turns_taken[-1].handoff.conversation
    ]
    assert used.count("draw_product_shots") == 1
    assert product_shots.SHOT_TOOL not in used


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("method", ["crop", "extend", "draw_around", "real_product_in_scene"])
def test_a_customer_photo_can_start_a_draw_but_cannot_be_kept_or_pasted(
    method: str, api: APIClient, session_id: str, settings: Settings
) -> None:
    job = Job.objects.get()
    photo = customer_photo(job)
    settings.CUSTOMER_PHOTOS = False
    arguments: dict[str, Any] = {"scene": 1, "library_item": photo.number, "method": method}
    if method == "real_product_in_scene":
        arguments.update(method="crop", real_product_in_scene=True)
    call = ToolCall.objects.create(
        session_id=session_id,
        job=job,
        agent="producer",
        tool="use_shop_photo",
        call_id="customer-photo-fit",
        arguments=arguments,
    )
    with pytest.raises(Refused) as refused:
        UseShopPhoto.model_validate(arguments).run(call)
    assert str(refused.value) == CUSTOMER_PHOTO_KEEP_REFUSAL.format(photo=photo.number)
    assert not call.scene_steps.exists()
    assert not call.model_calls.exists()
    assert recorded(api, session_id, kind="customer_photo_keep_refused")


@pytest.mark.usefixtures("six_scenes")
def test_a_plan_accepts_a_customer_photo_only_as_a_drawing_source() -> None:
    from jobs import plan_edits
    from jobs.plan_checks import normalize_photo_this_way

    scene = Scene.objects.get(number=1)
    photo = customer_photo(scene.job)
    scene.photo_this_way = str(photo.number)
    plan = plan_edits.scene_plan(scene)

    normalized, changed = normalize_photo_this_way(scene.job, plan, 1)

    assert normalized == plan and not changed
    assert real_pictures.CUSTOMER_SHOT.format(number=photo.number) in real_pictures.before_pictures(
        scene.job, [scene]
    )
    assert one_agent_scenes.around_picture(scene, photo.number, None)[0] is None


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("off", [False, True], ids=["another-option", "feature-off"])
def test_an_unavailable_customer_photo_is_left_out(
    steps: HeldSteps, off: bool, settings: Settings
) -> None:
    job = Job.objects.get()
    job.product.product_options = ["Green", "Blue"]
    job.product.save(update_fields=["product_options"])
    job.product_option = "Green"
    job.save(update_fields=["product_option"])
    photo = customer_photo(job, option="Green" if off else "Blue")
    settings.CUSTOMER_PHOTOS = not off

    answer = start_shots(shots(shots=[shot(1, photo_this_way=photo.number)])[1])

    assert (
        product_shots.START_PHOTO_LEFT_OUT.format(
            scene=1, photo=photo.number, why=product_shots.START_PHOTO_UNAVAILABLE
        )
        in answer
    )
    assert len(steps.held) == 1
    assert Scene.objects.get(number=1).photo_this_way == "1"


@pytest.mark.usefixtures("six_scenes")
def test_a_customer_face_goes_through_the_saved_presenter_swap_before_drawing(
    fake_model: FakeModel, steps: HeldSteps, api: APIClient, session_id: str
) -> None:
    job = Job.objects.get()
    photo = customer_photo(job, side="top", face=True)
    portrait = file_store.save("ad-presenter.png", MUG_FRONT)
    job.produced.create(kind=ProducedItem.Kind.PORTRAIT, file=portrait)
    Scene.objects.filter(number=1).update(saved_person_in_shot=True)
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )
    fake_model.draws("swap_face", lambda _: MUG_SIDE)
    fake_model.respond(
        "check_face_swap", {"features": "Different nose.", "verdict": "pass", "problem": None}
    )
    facing = {"side": "top", "second_side": "none"}
    fake_model.respond("shot_side_after_draw", facing, facing)

    start_shots(shots(shots=[shot(1, photo_this_way=photo.number)])[1])
    steps.run_next()

    [swap] = handoffs("swap_face")
    assert swap["pictures"] == [photo.file, portrait]
    check = ModelCall.objects.get(purpose="check_face_swap")
    replaced = check.images[1]["key"]
    assert replaced != photo.file
    [draw] = handoffs(product_shots.SHOT_PURPOSE)
    assert draw["pictures"] == [replaced, portrait]
    assert not job.product.library.filter(file=replaced).exists()
    [(_, use)] = recorded(api, session_id, kind=notices.CUSTOMER_PHOTO_DRAWN_FROM.name)
    assert use.endswith("exists: no.")

    _, arguments = redo((1, "Leave more space above the mug."))
    call = side_check_call("redo-customer-draw", arguments)
    product_shots.DrawProductShots.model_validate(arguments).run(call)
    steps.run_next()
    second = starting_pictures()[1]
    assert form(second)["start_from"] == photo.number
    assert handoffs(product_shots.SHOT_PURPOSE)[-1]["pictures"] == [replaced, portrait]
    assert len(handoffs("swap_face")) == 1


@pytest.mark.usefixtures("six_scenes")
def test_a_customer_reference_does_not_need_the_old_real_photos_presenter() -> None:
    scene = Scene.objects.get(number=1)
    photo = customer_photo(scene.job)
    scene.starts_from = "real_photo"
    scene.saved_person_in_shot = True

    selected, reason = product_shots._starting_photo(scene, photo.number, clean=True)

    assert not reason and selected is not None
    assert selected.file == photo.file and selected.customer_photo
    assert not handoffs("swap_face")


# --- A bad shot redone alone ------------------------------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_draws_only_that_shot_again_with_its_photo_and_change(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, touched("nothing", HAND))
    before = starting_pictures()
    photo = LibraryItem.objects.get(number=2).file
    fake_model.answer_unscripted(
        product_edges.PURPOSE,
        lambda request: (
            {"edges_cut": [], "whole_product": True}
            if request.images[0].key == photo
            else {"edges_cut": ["right"], "whole_product": False}
        ),
    )
    drawn(
        fake_model,
        say,
        steps,
        ("draw_product_shots", {"redo": [{"scene": 2, "change": "Lift it.", "photo_this_way": 2}]}),
    )
    drawn(
        fake_model,
        say,
        steps,
        (
            "draw_product_shots",
            {
                "redo": [
                    {
                        "scene": 2,
                        "change": "Turn it.",
                        "photo_this_way": None,
                        "same_picture_reason": "Same side.",
                    },
                ]
            },
        ),
    )
    *_, replacement, again = handoffs(product_shots.SHOT_PURPOSE)
    assert replacement["pictures"][0] == again["pictures"][0] == photo
    assert replacement["details"]["scene"] == again["details"]["scene"] == 2
    assert "Change: Turn it." in again["prompt"].splitlines()
    assert product_shots.ON_PRODUCT_LINE.format(on_product=HAND) in again["prompt"]
    assert not handoffs(product_shots.ADD_PURPOSE)
    assert starting_pictures()[1].pk == before[1].pk
    assert form(starting_pictures()[2])["start_from"] == 2
    checks = ModelCall.objects.filter(purpose="shot_side_check")
    again_check = checks.get(handoff__shot=shot(2)["description"] + "\nChange: Turn it.")
    assert [image["key"] for image in again_check.images] == [photo]
    scene = Scene.objects.get(number=2)
    assert scene.photo_this_way == "2"
    assert scene.planned_product_photo == "1"
    assert not handoffs("draw_around_real_photo")

    drawn(
        fake_model,
        say,
        steps,
        (
            "draw_product_shots",
            {
                "redo": [
                    {"scene": 2, "change": "Put it down.", "photo_this_way": 1},
                ]
            },
        ),
    )
    assert form(starting_pictures()[2])["start_from"] == 1
    assert Scene.objects.get(number=2).planned_product_photo == "1"


@pytest.mark.usefixtures("six_scenes")
def test_the_bench_can_redo_a_saved_product_shot(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    session_id: str,
    tmp_path: Path,
) -> None:
    drawn(fake_model, say, steps, shots(shots=[shot(1, photo_this_way=2, on_product=HAND)]))

    _, run, _ = redo_on_bench(
        session_id, ad=1, scene=1, what="picture", label="from-photo", times=1, out=tmp_path
    )

    [item] = run.items
    assert item.error is None
    assert item.same_as_saved is True


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_straight_after_the_call_is_not_refused_for_a_wide_picture(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    fake_model.respond("produce", turn(calls=[redo((1, "Lift it."))]))
    say("Redo the first.")

    *_, answer = results_of("draw_product_shots")
    # Refused only because scene 1's first draw is still running, never for a wide picture.
    assert "wide picture" not in answer and "isn't drawn yet" not in answer
    assert "already has work in progress" in answer
    steps.run_held()
    drawn(fake_model, say, steps, redo((1, "Lift it.")))
    assert results_of("draw_product_shots")[-1].startswith("Started scenes 1")


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_naming_scenes_of_two_calls_is_refused(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    drawn(fake_model, say, steps, shots(3))
    drawn(fake_model, say, steps, redo((1, "Lift it."), (3, "Lift it.")))

    *_, answer = results_of("draw_product_shots")
    assert product_shots.NO_WIDE.format(scenes="1, 3") in answer
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 3


@pytest.mark.usefixtures("six_scenes")
def test_restarting_an_old_product_shot_call_keeps_its_saved_source_choice(
    fake_model: FakeModel, steps: HeldSteps
) -> None:
    job = Job.objects.get()
    job.scenes.filter(number=1).update(photo_this_way="2")
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )
    _, arguments = shots(shots=[shot(1, photo_this_way=1)])
    assert job.session is not None
    call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        tool="draw_product_shots",
        call_id="pre-draw-around-call",
        arguments=arguments,
        form_version=product_shots.SAME_PICTURE_REASON_FORM_VERSION,
    )
    product_shots.DrawProductShots.model_validate(arguments, context={"restarted": True}).run(call)
    steps.run_held()

    [ordinary] = handoffs(product_shots.SHOT_PURPOSE)
    assert ordinary["details"]["start_from"] == 1
    assert not handoffs("draw_around_real_photo")


# --- Call 2 refused, or picked up after a restart ----------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_a_run_picked_up_after_the_draw_checks_the_paid_picture_once(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stops = [WorkerStopped()]

    def stopping(*args: Any, **kwargs: Any) -> dict[str, object]:
        if stops:
            raise stops.pop()
        return check(*args, **kwargs)

    monkeypatch.setattr(product_shots, "check", stopping)
    fake_model.respond("produce", turn(calls=[touched(HAND)]))
    say("Draw the product shots.")
    with pytest.raises(WorkerStopped):
        steps.run_next()
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 1

    tasks.carry_on_after_the_worker_starts()
    steps.run_held()

    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 1
    assert len(handoffs("check_scene_picture")) == 1
    assert not handoffs(product_shots.ADD_PURPOSE)
    assert form(starting_pictures()[1])["start_from"] == 1


@pytest.mark.usefixtures("six_scenes")
def test_a_paid_legacy_bare_draw_resumes_with_its_saved_references(
    steps: HeldSteps, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_shots(shots(shots=[shot(1, on_product=HAND)])[1])
    step = SceneStep.objects.get()
    paid = file_store.save("legacy-bare.png", MUG_FRONT)
    refs = list(LibraryItem.objects.order_by("number").values_list("file", flat=True))
    ModelCall.objects.create(
        job=step.scene.job,
        tool_call=step.tool_call,
        purpose=product_shots.SHOT_PURPOSE,
        provider="fake",
        model="fake",
        attempt=1,
        duration_ms=1,
        outcome=ModelCall.Outcome.SUCCEEDED,
        handoff={
            "pictures": refs,
            "prompt": (
                "Image 1: The ad's product, a real photo of it.\n"
                "Image 2: The ad's product, a real photo of it.\n"
                "Draw this one shot as one complete, sharp vertical phone photo."
            ),
        },
        output={"file": paid},
    )
    Job.objects.update(product_photos=[2])
    LibraryItem.objects.filter(number=1).update(file=refs[1])
    monkeypatch.setattr(page_views, "MOST_PICTURES", 1)

    steps.run_held()

    (added,) = handoffs(product_shots.ADD_PURPOSE)
    assert added["pictures"] == [paid, *refs]
    checked = ModelCall.objects.get(purpose="check_scene_picture")
    assert [image["key"] for image in checked.images][1:] == refs


@pytest.mark.usefixtures("six_scenes")
def test_one_draw_counts_as_one_starting_picture_try(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, touched(HAND))

    [step] = SceneStep.objects.filter(tool_call__tool=product_shots.SHOT_TOOL)
    run = step.tool_call.scene_run
    assert run is not None and run.starting_pictures == 1


# --- What is refused, with a plain line -------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        ({"people_place_light": PEOPLE}, "either shots"),
        (
            {
                "people_place_light": PEOPLE,
                "shots": [shot(1)],
                "redo": [{"scene": 1, "change": "x"}],
            },
            "either shots",
        ),
        ({"people_place_light": " ", "shots": [shot(1), shot(2)]}, "people_place_light"),
        ({"people_place_light": PEOPLE, "shots": [shot(1, description=" "), shot(2)]}, "Scene 1"),
        ({"people_place_light": PEOPLE, "shots": [shot(1), shot(2, real_size="")]}, "Scene 2"),
        ({"people_place_light": PEOPLE, "shots": [shot(1), shot(1)]}, "once"),
        (
            {"people_place_light": PEOPLE, "redo": [{"scene": 1, "change": "Lift it."}]},
            product_shots.NO_WIDE.format(scenes="1"),
        ),
        (
            {
                "people_place_light": PEOPLE,
                "shots": [shot(1), shot(2, on_product="  "), shot(3)],
            },
            product_shots.BLANK_ON_PRODUCT.format(scene=2),
        ),
        (
            {
                "people_place_light": PEOPLE,
                "shots": [shot(1), {k: v for k, v in shot(2).items() if k != "on_product"}],
            },
            product_shots.BLANK_ON_PRODUCT.format(scene=2),
        ),
    ],
)
@pytest.mark.usefixtures("six_scenes")
def test_a_contradictory_or_blank_call_is_refused_with_a_plain_line(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    arguments: dict[str, Any],
    says: str,
) -> None:
    drawn(fake_model, say, steps, ("draw_product_shots", arguments))

    [answer] = results_of("draw_product_shots")
    assert says in answer
    assert not steps.held
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()
    assert not ToolCall.objects.filter(tool=product_shots.SHOT_TOOL).exists()
    assert not fake_model.edits_asked


@pytest.mark.usefixtures("six_scenes")
def test_a_blank_change_is_refused(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    fake_model.respond("produce", turn(calls=[redo((1, " "))]))
    say("Redo the first.")

    [blank] = results_of("draw_product_shots")[1:]
    assert "change" in blank


@pytest.mark.usefixtures("six_scenes")
def test_a_scene_whose_starting_picture_tries_are_used_up_is_refused_as_a_drawing_is(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    SceneAgentRun.objects.update(starting_pictures=F("starting_picture_limit"))

    drawn(fake_model, say, steps, redo((1, "Lift it.")))

    *_, answer = results_of("draw_product_shots")
    assert "starting-picture tries of this run have been used" in answer
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 2


# --- A set of different pieces; the look line --------------------------------------------------


# --- What the Producer is told ----------------------------------------------------------------


def test_the_producer_has_the_tool_and_is_told_the_facts_with_their_reasons() -> None:
    tools = {tool.name: tool for tool in PRODUCER.tools}
    told = " ".join(str(tools["draw_product_shots"].__doc__).split())

    assert "draw_product_shots" in MAKING_A_REPLAN
    assert told == " ".join(product_shots.TOLD.split())
    assert "wide picture" not in told.replace("no wide guide picture", "")


def test_the_catalog_has_the_add_call_and_no_wide_picture_purpose() -> None:
    assert (
        catalog.MODEL_FOR_PURPOSE[product_shots.ADD_PURPOSE]
        == (catalog.MODEL_FOR_PURPOSE[product_shots.SHOT_PURPOSE])
    )
    assert catalog.MODEL_FOR_PURPOSE[product_shots.SHOT_PURPOSE] == "gpt-image-2.6-sunburst"
    assert "draw_product_shots" not in catalog.MODEL_FOR_PURPOSE


@pytest.mark.usefixtures("six_scenes")
def test_the_started_answer_says_each_draw_is_checked_against_its_photo(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))

    [answer] = results_of("draw_product_shots")
    assert answer.startswith(product_shots.STARTED.format(scenes="1, 2"))


@pytest.mark.usefixtures("six_scenes")
def test_a_pause_cancels_shots_not_yet_taken(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    fake_model.respond("produce", turn(calls=[shots(1, 2)]))
    say("Draw the product shots.")
    assert len(steps.held) == 2

    api.post(f"/api/sessions/{session_id}/pause/")

    assert set(
        SceneStep.objects.filter(tool_call__tool=product_shots.SHOT_TOOL).values_list(
            "status", flat=True
        )
    ) == {SceneStep.Status.CANCELLED}


# --- A shot whose plan names the photo its real product comes from (#1656) ---------------------


@pytest.mark.usefixtures("six_scenes")
def test_one_shot_of_three_without_its_reason_refuses_the_whole_call_naming_that_scene(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    Scene.objects.filter(number=2).update(photo_showing_shot="1", draw_reason="")

    drawn(fake_model, say, steps, shots(1, 2, 3))

    (answer,) = results_of("draw_product_shots")
    assert answer.startswith(
        "Refused: Scene 2's plan puts the shop's real product in from library photo 1. Make it "
        "with use_shop_photo, library_item 1 and real_product_in_scene, or fill drawn_because "
        "with why this picture is drawn instead."
    )
    assert sizes(fake_model, product_shots.SHOT_PURPOSE) == []
    assert not ToolCall.objects.filter(tool=product_shots.SHOT_TOOL).exists()

    reason = "The shot sees the back of the mug."
    drawn(
        fake_model,
        say,
        steps,
        (
            "draw_product_shots",
            {
                "people_place_light": PEOPLE,
                "shots": [shot(1), shot(2, drawn_because=reason), shot(3)],
            },
        ),
    )

    assert set(starting_pictures()) == {1, 2, 3}


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_of_a_shot_whose_plan_names_a_photo_needs_its_reason_too(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2, 3))
    before = starting_pictures()
    Scene.objects.filter(number=2).update(photo_showing_shot="1", draw_reason="")

    drawn(fake_model, say, steps, redo((2, "Turn the handle to the left.")))

    *_, refused = results_of("draw_product_shots")
    assert refused.startswith("Refused: Scene 2's plan puts the shop's real product in")
    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 3

    drawn(
        fake_model,
        say,
        steps,
        (
            "draw_product_shots",
            {
                "people_place_light": PEOPLE,
                "redo": [
                    {
                        "scene": 2,
                        "change": "Turn the handle to the left.",
                        "drawn_because": "The handle side is not in any photo.",
                        "same_picture_reason": "The saved photo shows the handle.",
                    }
                ],
            },
        ),
    )

    assert starting_pictures()[2].pk != before[2].pk


def test_the_shots_tool_tells_how_shots_stay_matched_and_asks_why_a_named_photo_is_drawn() -> None:
    tools = {tool.name: tool for tool in PRODUCER.tools}
    told = str(tools["draw_product_shots"].__doc__)
    assert one_agent_scenes.MATCH_FACT in told
    assert "leave what it looks like to the photo" in told
    schema = product_shots.DrawProductShots.model_json_schema()["$defs"]
    for model in ("Shot", "Redo"):
        because = schema[model]["properties"]["drawn_because"]["description"]
        assert because == one_agent_scenes.DRAWN_BECAUSE_BOX


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize(
    ("method", "cast_members", "fit_refused"),
    [
        ("crop", True, False),
        ("extend", True, False),
        ("draw_around", True, False),
        ("crop", False, False),
        ("draw_around", True, True),
    ],
)
def test_explicitly_keeping_the_shops_person_reports_the_cast_difference(
    fake_model: FakeModel,
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
    method: str,
    cast_members: bool,
    fit_refused: bool,
) -> None:
    job = Job.objects.get()
    job.product.library.filter(number=2).update(person="body", alone="no", on_screen="yes")
    if cast_members:
        job.cast = [{"name": "Mia", "looks": "Dark hair.", "gender": "woman", "voice": ""}]
        job.save(update_fields=["cast"])
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )
    args = {"scene": 1, "library_item": 2, "method": method}
    if method == "draw_around":
        args["around"] = PEOPLE
    if fit_refused:

        def refuse(_pictures: Any) -> bytes:
            raise BlockedBySafetyFilter("The picture was refused.")

        fake_model.draws("draw_around_real_photo", refuse)
    elif method == "draw_around":
        kept = file_store.save("textured-shop-photo.png", plain_photo())
        job.product.library.filter(number=2).update(file=kept)
        fake_model.draws("draw_around_real_photo", lambda images: images[0])
    session = job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool=UseShopPhoto.name,
        call_id="keep-shop-person",
        arguments=args,
    )

    answer = UseShopPhoto.model_validate(args).run(call)

    assert isinstance(answer, str) and answer.startswith("Started fitting")
    assert len(steps.held) == 1
    advice = real_pictures.SHOP_PERSON_KEPT.format(number=2)
    assert advice not in answer
    assert not recorded(api, session_id, kind=notices.SHOP_PERSON_KEPT.name)
    steps.run_held()
    if fit_refused:
        assert not starting_pictures()
        assert not recorded(api, session_id, kind=notices.SHOP_PERSON_KEPT.name)
        return
    assert (advice in sent_record(starting_pictures()[1]).get("code_changes", [])) is cast_members
    assert recorded(api, session_id, kind=notices.SHOP_PERSON_KEPT.name) == (
        [("info", advice)] if cast_members else []
    )


@pytest.mark.usefixtures("six_scenes")
def test_an_unseen_side_refuses_the_group_outside_the_ad_lock(
    fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    from django.db import connection

    def answer(request: Any) -> dict[str, object]:
        assert not connection.in_atomic_block
        sees_back = "back" in request.handoff.shot
        return {
            "photo_shows": "the front",
            "shot_needs": "the back" if sees_back else "the front",
            "unseen_side": sees_back,
            "why": "The camera is on the opposite side.",
        }

    fake_model.answer_unscripted("shot_side_check", answer)
    arguments = shots(shots=[shot(1), shot(2, description="Look directly at its back.")])[1]
    call = side_check_call("initial-side-check", arguments)
    with charged_to(call), pytest.raises(Refused) as refused:
        product_shots.DrawProductShots.model_validate(arguments).run(call)
    assert not ModelCall.objects.filter(purpose="shot_side_check", tool_call__isnull=False).exists()

    assert "Scene 2:" in str(refused.value) and "Scene 1:" not in str(refused.value)
    assert "front: 1; side: 2" in str(refused.value)
    assert not SceneStep.objects.exists()
    assert not handoffs(product_shots.SHOT_PURPOSE)
    assert len(recorded(api, session_id, kind="shot_side_not_in_photo")) == 1
    assert len(handoffs("shot_side_check")) == 2

    call = side_check_call("retry-side-check", arguments)
    with pytest.raises(Refused):
        product_shots.DrawProductShots.model_validate(arguments).run(call)
    assert len(handoffs("shot_side_check")) == 2


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("bypass", ["disabled", "restarted", "archived"])
def test_the_side_question_is_only_asked_for_new_draws(
    bypass: str, fake_model: FakeModel, settings: Any, steps: HeldSteps
) -> None:
    from contextlib import nullcontext

    from jobs.key_moment import replay_archived_clip

    arguments = shots(1)[1]
    if bypass == "disabled":
        settings.SIDE_CHECK_BEFORE_DRAW = False
    call = side_check_call("side-check-bypass", arguments)
    tool = product_shots.DrawProductShots.model_validate(
        arguments, context={"restarted": bypass == "restarted", "form_version": call.form_version}
    )
    with replay_archived_clip() if bypass == "archived" else nullcontext():
        tool.run(call)
    assert SceneStep.objects.exists()
    assert not handoffs("shot_side_check")


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("failure", ["filter", "timeout", "down", "unusable", "schema"])
def test_an_unanswered_side_check_records_the_failure_and_draws(
    failure: str, fake_model: FakeModel, api: APIClient, session_id: str, steps: HeldSteps
) -> None:
    from adforge.retry import OutsideServiceDown
    from gateway.types import AnswerTookTooLong, BlockedBySafetyFilter, UnusableReply

    answers: dict[str, dict[str, object] | Exception] = {
        "filter": BlockedBySafetyFilter("input refused"),
        "timeout": AnswerTookTooLong("no answer"),
        "down": OutsideServiceDown("service unavailable"),
        "unusable": UnusableReply("bad reply", input_tokens=0, output_tokens=0),
        "schema": {"unseen_side": True},
    }
    fake_model.respond("shot_side_check", answers[failure])
    start_shots(shots(1)[1])
    steps.run_held()

    assert len(handoffs(product_shots.SHOT_PURPOSE)) == 1
    assert len(recorded(api, session_id, kind="side_check_unanswered")) == 1


@pytest.mark.usefixtures("six_scenes")
def test_a_missing_side_check_image_records_the_failure_without_refusing(
    fake_model: FakeModel, api: APIClient, session_id: str
) -> None:
    from jobs import side_check

    job = Job.objects.get()
    assert side_check.ask(job, "missing.png", "The camera sees the front.", scene=1) is None
    assert not handoffs("shot_side_check")
    assert len(recorded(api, session_id, kind="side_check_unanswered")) == 1


@pytest.mark.usefixtures("six_scenes")
def test_a_source_changed_during_the_side_question_is_checked_before_admission(
    fake_model: FakeModel,
    steps: HeldSteps,
) -> None:
    seen: list[str] = []

    def answer(request: Any) -> dict[str, object]:
        seen.append(request.images[0].key)
        if len(seen) == 1:
            Scene.objects.filter(number=1).update(photo_this_way="2")
        return {
            "photo_shows": "the front",
            "shot_needs": "the front",
            "unseen_side": False,
            "why": "The shot uses the side shown.",
        }

    fake_model.answer_unscripted("shot_side_check", answer)
    start_shots(shots(1)[1])

    assert seen == list(LibraryItem.objects.order_by("number").values_list("file", flat=True))
    assert SceneStep.objects.get().tool_call.arguments["photo_this_way"] == 2


def side_check_call(call_id: str, arguments: dict[str, Any]) -> ToolCall:
    job = Job.objects.get()
    session = job.session
    assert session is not None
    return ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="draw_product_shots",
        call_id=call_id,
        arguments=arguments,
        form_version=product_shots.DrawProductShots.form_version,
    )


@pytest.mark.usefixtures("six_scenes")
def test_drawing_from_the_plans_keepable_photo_needs_no_drawn_because(
    fake_model: FakeModel, settings: Any
) -> None:
    settings.SIDE_CHECK_BEFORE_DRAW = False
    Scene.objects.filter(number=1).update(
        photo_this_way="2", photo_showing_shot="2", draw_reason=""
    )
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )

    assert start_shots(shots(1)[1]).startswith("Started scenes 1")
    assert ToolCall.objects.get(tool=product_shots.SHOT_TOOL).arguments["photo_this_way"] == 2


@pytest.mark.usefixtures("six_scenes")
def test_a_shot_saved_with_a_photo_to_draw_around_still_draws_around_it(
    settings: Any, fake_model: FakeModel, steps: HeldSteps
) -> None:
    Scene.objects.filter(number=1).update(photo_this_way="2")
    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )
    settings.SIDE_CHECK_BEFORE_DRAW = False
    start_shots(shots(1)[1])
    # A shot started before Dec 22 2026, when code chose to draw around the plan's photo.
    child = ToolCall.objects.get(tool=product_shots.SHOT_TOOL)
    child.arguments = {**child.arguments, "around_photo": 2}
    child.save(update_fields=["arguments"])
    steps.run_held()

    assert form(starting_pictures()[1])["how"] == "drawn_around"
    assert len(handoffs("draw_around_real_photo")) == 1
    assert not handoffs(product_shots.SHOT_PURPOSE)


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("resumed", [False, True])
def test_a_saved_draw_around_fallback_checks_the_side_only_on_a_fresh_step(
    resumed: bool,
    settings: Any,
    fake_model: FakeModel,
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    session_id: str,
) -> None:
    from django.db import connection

    fake_model.answer_unscripted(
        product_edges.PURPOSE, lambda _: {"edges_cut": [], "whole_product": True}
    )

    def unseen(_: Any) -> dict[str, object]:
        assert not connection.in_atomic_block
        return {
            "photo_shows": "its front",
            "shot_needs": "its back",
            "unseen_side": True,
            "why": "The source only shows its front.",
        }

    fake_model.answer_unscripted("shot_side_check", unseen)

    def keep_failed(*_args: object, match_cast: bool) -> str:
        assert match_cast
        return "Could not keep it."

    monkeypatch.setattr(one_agent_scenes, "draw_around_by_default", keep_failed)
    # A shot started before Dec 22 2026, when code chose to draw around the plan's photo.
    settings.SIDE_CHECK_BEFORE_DRAW = False
    start_shots(shots(shots=[shot(1, description="See only the back.")])[1])
    settings.SIDE_CHECK_BEFORE_DRAW = True
    child = ToolCall.objects.get(tool=product_shots.SHOT_TOOL)
    child.arguments = {**child.arguments, "around_photo": 2, "check_side_on_fallback": True}
    child.save(update_fields=["arguments"])
    assert not handoffs("shot_side_check")
    step = SceneStep.objects.get()
    if resumed:
        SceneStep.objects.filter(pk=step.pk).update(
            taken_at=timezone.now(), seen_at=timezone.now() - timedelta(days=1)
        )
    steps.run_held()
    step.refresh_from_db()

    assert bool(handoffs(product_shots.SHOT_PURPOSE)) is resumed
    assert bool(handoffs("shot_side_check")) is not resumed
    assert bool(recorded(api, session_id, kind="shot_side_not_in_photo")) is not resumed
    if not resumed:
        assert "The fallback was not drawn." in step.result


@pytest.mark.usefixtures("six_scenes")
def test_a_redo_group_changed_during_the_question_is_checked_again(
    fake_model: FakeModel,
    steps: HeldSteps,
) -> None:
    start_shots(shots(1)[1])
    steps.run_held()
    previous = ToolCall.objects.get(tool=product_shots.SHOT_TOOL)
    checked: list[str] = []

    def answer(request: Any) -> dict[str, object]:
        checked.append(request.handoff.shot)
        if len(checked) == 1:
            arguments = dict(previous.arguments)
            group = dict(arguments["wide"])
            group["group"] = "newer-group"
            group["shots"] = [{**group["shots"][0], "description": "Show the front close up."}]
            arguments["wide"] = group
            ToolCall.objects.create(
                session=previous.session,
                job=previous.job,
                agent=previous.agent,
                tool=previous.tool,
                call_id="newer-product-shot",
                arguments=arguments,
            )
        return {
            "photo_shows": "the front",
            "shot_needs": "the front",
            "unseen_side": False,
            "why": "The shot uses the front.",
        }

    fake_model.answer_unscripted("shot_side_check", answer)
    arguments = redo((1, "Move the camera closer."))[1]
    call = side_check_call("redo-after-newer-group", arguments)
    product_shots.DrawProductShots.model_validate(arguments).run(call)

    assert checked == [
        shot(1)["description"] + "\nChange: Move the camera closer.",
        "Show the front close up.\nChange: Move the camera closer.",
    ]
    assert ToolCall.objects.get(call_id="redo-after-newer-group~1").arguments["wide"]["group"] == (
        "newer-group"
    )
