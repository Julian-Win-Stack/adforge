"""Source photo preparation through the product-shot tool and its stored evidence."""

from io import BytesIO
from typing import Any

import pytest
from django.conf import LazySettings
from django.db import connection
from PIL import Image
from rest_framework.test import APIClient

from adforge import file_store
from agents import product_shots, tasks
from agents.scene_agent import page_views, shot_photo
from agents.scene_agent.photos import ONE_PHOTO_LINE, SelectedPhoto, one_photo
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ModelRequest
from jobs import photo_quality, product_edges
from jobs.library import (
    CustomerPhoto,
    FrameWords,
    PagePhoto,
    PictureLabel,
    Side,
    add_to_library,
    library_of,
)
from jobs.models import Job, LibraryItem, Scene, SceneStep

from .conftest import HeldSteps, handoffs, picture, recorded
from .test_draw_product_shots import (
    form,
    sent_record,
    shots,
    side_check_call,
    start_shots,
    starting_pictures,
)
from .test_draw_product_shots import (
    six_scenes as six_scenes,
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("six_scenes")]


def _box(*, right: float, worn: bool = False) -> dict[str, Any]:
    return {"box": {"left": 0, "top": 0, "right": right, "bottom": 0.01}, "worn": worn}


def _photo(number: int, width: int, side: Side = "front", *, customer: bool = False) -> str:
    job = Job.objects.get()
    file = file_store.save(f"photo-{number}.png", picture(width, 240, (number, 95, 125)))
    job.product.photos.create(position=number, file=file, from_customer=customer)
    add_to_library(
        job,
        file,
        PictureLabel(kind="side", side=side, alone="yes", colour="green", label="A mug."),
        CustomerPhoto(photo=number) if customer else PagePhoto(photo=number),
        words=None if customer else FrameWords(),
    )
    return file


def _allow_whole(fake: FakeModel, *files: str) -> None:
    def edge_mark(request: ModelRequest[Any]) -> dict[str, Any]:
        whole = request.images[0].key in files
        return {"edges_cut": [] if whole else ["right"], "whole_product": whole}

    fake.answer_unscripted(product_edges.PURPOSE, edge_mark)
    job = Job.objects.get()
    for photo in library_of(job, include_customer_photos=True):
        if photo.file in files:
            assert product_edges.mark(job, photo).whole


@pytest.mark.parametrize("override", [None, 1])
def test_clearer_photo_is_saved_and_used_until_a_redo_explicitly_replaces_it(
    override: int | None,
    steps: HeldSteps,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
) -> None:
    original = LibraryItem.objects.get(number=1).file
    better = _photo(3, 1000, "none")
    _allow_whole(fake_model, better)

    def count(request: ModelRequest[Any]) -> dict[str, Any]:
        assert not connection.in_atomic_block
        assert request.handoff.model_dump()["product"] == "Stoneware mug"
        return _box(right=0.25 if request.images[0].key == original else 0.75)

    def look(request: ModelRequest[Any]) -> dict[str, Any]:
        assert not connection.in_atomic_block
        assert [image.label for image in request.images] == [
            shot_photo.MARKED_PHOTO_LABEL,
            "Library photo 3",
        ]
        marked, candidate = (Image.open(BytesIO(item.data)) for item in request.images)
        red = marked.getchannel("R").getpixel((0, 0))
        assert isinstance(red, int) and red > 200
        assert candidate.width == 768
        return {"numbers": [3], "why": "The same subject is clearer from the same side."}

    fake_model.answer_unscripted(shot_photo.COUNT_PURPOSE, count)
    fake_model.answer_unscripted(shot_photo.LOOK_PURPOSE, look)
    fake_model.respond("shot_side_after_draw", {"side": "back", "second_side": "front"})
    start_shots(shots(1)[1])
    steps.run_held()

    [first_draw] = handoffs(product_shots.SHOT_PURPOSE)
    assert first_draw["pictures"] == [better]
    made = starting_pictures()[1]
    evidence = one_photo(made)
    assert evidence is not None and evidence.source.file == better
    assert ModelCall.objects.get(purpose="check_scene_picture").images[-1]["key"] == better
    assert Scene.objects.get(number=1).photo_this_way == "3"
    assert Scene.objects.get(number=1).planned_product_photo == "1"
    facing = form(made)["side_after_draw"]
    assert (facing["first_photo"], facing["first_label"], facing["side"]) == (3, "none", "back")
    assert not recorded(api, session_id, kind="shot_side_no_match")
    preparation = form(made)["source_preparation"]
    assert (preparation["pixels"], preparation["picked"], preparation["picked_pixels"]) == (
        100,
        3,
        750,
    )
    assert preparation["look_ran"] and preparation["swapped"] and not preparation["cut"]
    assert preparation["listed"] == [3]
    assert (
        shot_photo.SWAP_LINE.format(scene=1, first=1, pixels=100, photo=3, more=750)
        in (sent_record(made)["code_changes"])
    )
    assert len(recorded(api, session_id, kind="shot_source_swapped")) == 1

    arguments = {
        "redo": [
            {
                "scene": 1,
                "change": "Use more room above the mug.",
                "photo_this_way": override,
                "same_picture_reason": "The same source still fits.",
            },
        ],
    }
    call = side_check_call("redo-prepared-photo", arguments)
    product_shots.DrawProductShots.model_validate(arguments).run(call)
    steps.run_held()

    _, redo_draw = handoffs(product_shots.SHOT_PURPOSE)
    redone = starting_pictures()[1]
    redo_preparation = form(redone)["source_preparation"]
    assert len(handoffs(shot_photo.LOOK_PURPOSE)) == 1
    assert redo_preparation["look_ran"] is False
    if override is None:
        assert redo_draw["pictures"] == [better]
        assert form(redone)["start_from"] == 3
    else:
        assert redo_preparation["cut"] is True
        assert redo_draw["pictures"][0] != original
        assert form(redone)["start_from"] == 1


@pytest.mark.parametrize(
    ("answer", "pixels", "cut", "guessed", "unanswered"),
    [
        (_box(right=0.025), 10, True, True, False),
        (_box(right=0.625), 250, True, False, False),
        (_box(right=0.25, worn=True), 100, False, False, False),
        (_box(right=0), 0, False, False, False),
        (BlockedBySafetyFilter("no answer"), None, False, False, True),
    ],
)
def test_a_count_changes_only_the_input_and_explanation_it_warrants(
    answer: Any,
    pixels: int | None,
    cut: bool,
    guessed: bool,
    unanswered: bool,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond(shot_photo.COUNT_PURPOSE, answer)
    start_shots(shots(1)[1])
    tasks.run_scene_step(SceneStep.objects.get().pk)

    photo = LibraryItem.objects.get(number=1).file
    [draw] = handoffs(product_shots.SHOT_PURPOSE)
    made = starting_pictures()[1]
    result = form(made)["source_preparation"]
    assert result["pixels"] == pixels
    assert result["cut"] is cut
    assert bool(result["worn"]) is (isinstance(answer, dict) and answer["worn"])
    assert (draw["pictures"][0] != photo) is cut
    assert (
        any(shot_photo.GUESSED_LINE in line for line in sent_record(made)["code_changes"])
        is guessed
    )
    assert bool(recorded(api, session_id, kind="shot_source_print_guessed")) is guessed
    assert bool(recorded(api, session_id, kind="shot_source_unanswered")) is unanswered
    assert not handoffs(shot_photo.LOOK_PURPOSE)


@pytest.mark.parametrize("look_reply", [[], [3, 4], BlockedBySafetyFilter("no look")])
def test_look_without_a_usable_first_choice_cuts_the_original(
    look_reply: list[int] | BlockedBySafetyFilter,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
) -> None:
    first = _photo(3, 1000)
    later = _photo(4, 700)
    _allow_whole(fake_model, first, later)
    fake_model.respond(shot_photo.COUNT_PURPOSE, _box(right=0.25), _box(right=0.149))
    fake_model.respond(
        shot_photo.LOOK_PURPOSE,
        {"numbers": look_reply, "why": "Roughly ranked."}
        if isinstance(look_reply, list)
        else look_reply,
    )
    start_shots(shots(1)[1])
    tasks.run_scene_step(SceneStep.objects.get().pk)

    made = starting_pictures()[1]
    result = form(made)["source_preparation"]
    assert form(made)["start_from"] == 1
    assert result["look_ran"] and result["cut"] and not result["swapped"]
    assert len(handoffs(shot_photo.COUNT_PURPOSE)) == (2 if look_reply == [3, 4] else 1)
    assert bool(recorded(api, session_id, kind="shot_source_unanswered")) is isinstance(
        look_reply, BlockedBySafetyFilter
    )


def test_look_offers_at_most_twelve_whole_photos_in_real_width_order(fake_model: FakeModel) -> None:
    photos = [_photo(number, 400 + 40 * number) for number in range(3, 17)]
    wrong_side = _photo(17, 2000, "back")
    cut_off = _photo(18, 3000)
    _allow_whole(fake_model, *photos, wrong_side)
    fake_model.respond(shot_photo.COUNT_PURPOSE, _box(right=0.25))
    fake_model.respond(shot_photo.LOOK_PURPOSE, {"numbers": [], "why": "There was no match."})

    start_shots(shots(1)[1])
    tasks.run_scene_step(SceneStep.objects.get().pk)

    [look] = handoffs(shot_photo.LOOK_PURPOSE)
    assert look["photos"] == list(range(16, 4, -1))
    row = ModelCall.objects.get(purpose=shot_photo.LOOK_PURPOSE)
    assert len(row.images) == 13
    assert not any(image["key"] == cut_off for image in row.images)


def test_a_clearer_photo_that_would_overfill_the_request_keeps_the_named_source(
    fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    bigger = _photo(3, 1000)
    customer = _photo(4, 1200, customer=True)
    _allow_whole(fake_model, bigger, customer)
    Job.objects.update(product_colour="green")
    LibraryItem.objects.filter(number=3).update(colour="blue")
    monkeypatch.setattr(page_views, "MOST_PICTURES", 1)
    fake_model.respond(shot_photo.COUNT_PURPOSE, _box(right=0.25), _box(right=0.75))
    fake_model.respond(shot_photo.LOOK_PURPOSE, {"numbers": [3], "why": "The subject is bigger."})

    start_shots(shots(1)[1])
    tasks.run_scene_step(SceneStep.objects.get().pk)

    [draw] = handoffs(product_shots.SHOT_PURPOSE)
    assert len(draw["pictures"]) == 1
    assert [look["photos"] for look in handoffs(shot_photo.LOOK_PURPOSE)] == [[3]]
    result = form(starting_pictures()[1])["source_preparation"]
    assert result["cut"] and not result["swapped"]
    assert Scene.objects.get(number=1).photo_this_way == "1"


def test_same_photo_and_words_reuse_the_count_and_discount_enlargement(
    monkeypatch: pytest.MonkeyPatch, fake_model: FakeModel
) -> None:
    scene = Scene.objects.get(number=1)
    data = BytesIO()
    Image.new("RGBA", (400, 300), (130, 70, 180, 0)).save(data, format="PNG")
    file = file_store.save("transparent-source.png", data.getvalue())
    LibraryItem.objects.filter(number=1).update(file=file)
    source = SelectedPhoto(library_number=1, file=file, line=ONE_PHOTO_LINE)
    fake_model.respond(shot_photo.COUNT_PURPOSE, _box(right=0.625))
    monkeypatch.setattr(
        photo_quality,
        "measure_file",
        lambda *args: photo_quality.PhotoMeasure(400, 300, 400, 300, 1.25),
    )

    def unused(_number: int) -> None:
        pytest.fail("The selected source does not need to be changed")

    _, first, record = shot_photo.prepare(
        scene, source, "The mug.", look=True, drawing_source=unused
    )
    assert record.pixels == 200
    _, again, redo = shot_photo.prepare(
        scene, source, "The mug.", look=False, drawing_source=unused
    )
    assert redo.pixels == 200
    assert len(handoffs(shot_photo.COUNT_PURPOSE)) == 1
    assert first == again
    with Image.open(BytesIO(file_store.read(first))) as cut:
        assert cut.mode == "RGBA"
        assert cut.getchannel("A").getextrema() == (0, 0)


def test_switching_off_source_preparation_keeps_the_whole_named_photo(
    settings: LazySettings,
) -> None:
    settings.BIGGER_PHOTO_BEFORE_DRAW = False
    start_shots(shots(1)[1])
    tasks.run_scene_step(SceneStep.objects.get().pk)

    [draw] = handoffs(product_shots.SHOT_PURPOSE)
    assert draw["pictures"] == [LibraryItem.objects.get(number=1).file]
    assert not handoffs(shot_photo.COUNT_PURPOSE)
    assert "source_preparation" not in form(starting_pictures()[1])


@pytest.mark.parametrize(
    ("picked", "shop_pixels", "customer_pixels", "wanted", "calls", "named_customer", "worn"),
    [
        ([3], 150, 500, 3, [[3]], False, False),
        ([], 0, 150, 4, [[3], [4]], False, False),
        ([3], 149, 150, 4, [[3], [4]], False, False),
        ([3], 149, 149, 1, [[3], [4]], False, False),
        ([3], 150, 500, 3, [[3]], True, False),
        ([], 0, 500, 5, [], True, True),
    ],
)
def test_the_bigger_photo_checks_shop_photos_before_customer_photos(
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    picked: list[int],
    shop_pixels: int,
    customer_pixels: int,
    wanted: int,
    calls: list[list[int]],
    named_customer: bool,
    worn: bool,
) -> None:
    shop = _photo(3, 1000)
    customer = _photo(4, 1000, customer=True)
    _allow_whole(fake_model, shop, customer)
    arguments = shots(1)[1]
    if named_customer:
        _photo(5, 400, customer=True)
        arguments["shots"][0]["photo_this_way"] = 5
    fake_model.respond(
        shot_photo.COUNT_PURPOSE,
        _box(right=0.25, worn=worn),
        *([_box(right=shop_pixels / 1000)] if picked else []),
        *([_box(right=customer_pixels / 1000)] if wanted not in (3, 5) else []),
    )
    fake_model.respond(
        shot_photo.LOOK_PURPOSE,
        {"numbers": picked, "why": ""},
        *([{"numbers": [4], "why": ""}] if wanted not in (3, 5) else []),
    )
    start_shots(arguments)
    tasks.run_scene_step(SceneStep.objects.get().pk)

    made = starting_pictures()[1]
    assert [call["photos"] for call in handoffs(shot_photo.LOOK_PURPOSE)] == calls
    assert form(made)["start_from"] == wanted
    assert form(made)["source_preparation"]["cut"] is (wanted == 1)
    if wanted == 4:
        assert (
            shot_photo.CUSTOMER_SWAP_LINE.format(scene=1, first=1, pixels=100, photo=4, more=150)
            in sent_record(made)["code_changes"]
        )
        assert recorded(api, session_id, kind="customer_photo_bigger_source")
