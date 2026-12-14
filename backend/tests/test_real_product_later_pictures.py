"""The shop's real product stays real in every later picture (spec #1640 part 8): an edit, an
end picture or a closer cut of a picture holding the real product (a pasted picture, or a shop
photo of the product alone fitted to the frame) gets the real product pasted again, and the
model's product redraw never runs on it. When the paste can't be done the model's drawing is
kept and the Producer is told why.

Through the chat, outside services faked. The picture model's edit and end picture are faked by
the picture they are made from, the product a little moved and darkened: the copy the model
draws is close to the product but never its pixels."""

import dataclasses
import io
from collections.abc import Callable, Sequence
from typing import Any

import cv2
import numpy as np
import PIL.Image
import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents import look_check
from agents.models import ToolCall
from agents.scene_agent import (
    new_place_photo,
    product_redraw,
    real_product_again,
    small_in_frame,
)
from agents.scene_agent.picture_check import PICTURE_HEIGHT, PRODUCT_HEIGHT, REAL_PRODUCT
from agents.scene_agent.still_shot import crop_box
from gateway.fake import FakeModel
from jobs import new_place, notices, real_photo
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Job, ProducedItem

from .conftest import ScriptedProducer, StandInCutOut, recorded, results_of
from .test_close_frame_sharpening import _shop_photo_in_chat
from .test_one_agent_scene_pictures import recent_results
from .test_real_product_in_scene import NECK, ON, in_chat, made
from .test_use_shop_photo_new_place import plain_photo

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

EDIT = ("edit_scene_picture", {"scene": 1, "change": "Warmer light.", "keep": ["the product"]})
END = ("make_end_picture", {"scene": 1, "change": "She turns a little.", "keep": ["the product"]})
SHIFT = (24, 16)
RECOLOUR = (0.95, 1.0, 1.05)


def opened(key: str) -> np.ndarray:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return np.asarray(picture.convert("RGB"))


def png(pixels: np.ndarray) -> bytes:
    out = io.BytesIO()
    PIL.Image.fromarray(pixels.astype(np.uint8)).save(out, format="PNG")
    return out.getvalue()


def redrawn_copy(pictures: Sequence[bytes]) -> bytes:
    """The picture model's edit of the first picture: everything moved by SHIFT, softened and
    recoloured, so its product is a copy, close to the real one but not its pixels."""
    with PIL.Image.open(io.BytesIO(pictures[0])) as source:
        pixels = np.asarray(source.convert("RGB").resize((FRAME_WIDTH, FRAME_HEIGHT)), np.float32)
    moved = np.roll(pixels, (SHIFT[1], SHIFT[0]), axis=(0, 1))
    soft = cv2.GaussianBlur(moved, (0, 0), 1.2) * np.array(RECOLOUR, np.float32)
    return png(np.clip(soft, 0, 255))


def without_product(_: Sequence[bytes]) -> bytes:
    """A drawing with no product in it at all."""
    return png(np.full((FRAME_HEIGHT, FRAME_WIDTH, 3), (90, 120, 150), np.uint8))


def drawing(fake_model: FakeModel, draw: Callable[[Sequence[bytes]], bytes]) -> None:
    fake_model.draws("draw_scene_picture", draw)
    fake_model.draws("make_end_picture", draw)


def copy_not_found(fake_model: FakeModel) -> None:
    fake_model.answer_unscripted("find_copy_in_drawing", lambda _: {"found": False})


def pasted_start(producer: ScriptedProducer, fake_model: FakeModel, link: str) -> ProducedItem:
    """Scene 1's starting picture: the real product pasted into a scene with a person."""
    in_chat(producer, fake_model, link, plain_photo())
    made(producer, fake_model, place_and_light=NECK, **ON)
    start = latest(ProducedItem.Kind.STARTING_PICTURE)
    assert new_place_photo.holds_paste(start)
    return start


def latest(kind: ProducedItem.Kind) -> ProducedItem:
    return ProducedItem.objects.filter(kind=kind).latest("pk")


def run(producer: ScriptedProducer, fake_model: FakeModel, call: tuple[str, Any]) -> str:
    """The Producer makes `call` for scene 1 and the worker runs it; the answer it reads."""
    producer.told("Make it.", call, "On it.")
    producer.steps.run_next()
    return recent_results(fake_model)[-1].text


@pytest.fixture
def redraws(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every picture the model's product redraw was asked to look at."""
    asked: list[str] = []
    redraw = product_redraw.on_product_flag

    def spied(job: Job, key: str, *args: Any, **kwargs: Any) -> product_redraw.Redrawn:
        asked.append(key)
        return redraw(job, key, *args, **kwargs)

    monkeypatch.setattr(product_redraw, "on_product_flag", spied)
    return asked


def box_of(item: ProducedItem, key: str = "form") -> list[int]:
    record = (item.sent or {})[key]
    box = record["body_box"]
    assert isinstance(box, list) and len(box) == 4
    return box


def inside(pixels: np.ndarray, box: Sequence[int], margin: int = 8) -> np.ndarray:
    left, top, right, bottom = box
    return pixels[top + margin : bottom - margin, left + margin : right - margin].astype(int)


def detail(pixels: np.ndarray) -> float:
    """How much fine detail a patch holds: the spread of its edges."""
    grey = cv2.cvtColor(np.ascontiguousarray(pixels.astype(np.uint8)), cv2.COLOR_RGB2GRAY)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def holds_the_real_pixels(made: ProducedItem, start: ProducedItem, box: Sequence[int]) -> None:
    """The product in `made`, where the model drew its copy, is as sharp as the real product in
    the picture it was made from: the photo's own pixels, not the model's soft copy."""
    real = detail(inside(opened(start.file), box_of(start)))
    copy = detail(
        inside(
            opened(file_store.save("copy.png", redrawn_copy([file_store.read(start.file)]))), box
        )
    )
    kept = detail(inside(opened(made.file), box))
    assert kept > 0.6 * real
    assert kept > 3 * copy


# --- an edit ------------------------------------------------------------------------------------


def test_an_edit_of_a_pasted_picture_gets_the_real_product_pasted_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, redraws: list[str]
) -> None:
    start = pasted_start(producer, fake_model, product_page_url)
    drawing(fake_model, redrawn_copy)

    answer = run(producer, fake_model, EDIT)

    edit = latest(ProducedItem.Kind.STARTING_PICTURE)
    assert edit.pk != start.pk and (edit.sent or {})["edited_from"] == start.pk
    box = box_of(edit)
    start_box = box_of(start)
    assert box[0] - start_box[0] == pytest.approx(SHIFT[0], abs=2)
    assert box[1] - start_box[1] == pytest.approx(SHIFT[1], abs=2)
    holds_the_real_pixels(edit, start, box)
    # The pasted fact leads the answer.
    assert answer.index(new_place_photo.pasted_fact(2)) < answer.index("Starting picture ")
    ruling = edit.ruling or {}
    assert ruling[REAL_PRODUCT] is True
    assert ruling[PRODUCT_HEIGHT] == box[3] - box[1]
    assert ruling[PICTURE_HEIGHT] == FRAME_HEIGHT
    assert f" {small_in_frame.TURNING_FACT}" in answer
    form = (edit.sent or {})["form"]
    start_form = (start.sent or {})["form"]
    for key in real_product_again.CARRIED:
        assert form[key] == start_form[key]
    for key in ("matrix", "body_mask", "found", "true_scale", "warp", "sized", "relit"):
        assert key in form
    assert form["pasted_photo"] == start_form["pasted_photo"]
    assert form["change"] == "Warmer light."
    assert new_place_photo.holds_paste(edit)
    assert redraws == []


def test_an_edit_whose_copy_is_not_found_keeps_the_drawing_and_says_why(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    redraws: list[str],
    api: APIClient,
    session_id: str,
) -> None:
    pasted_start(producer, fake_model, product_page_url)
    drawing(fake_model, without_product)
    copy_not_found(fake_model)

    answer = run(producer, fake_model, EDIT)

    edit = latest(ProducedItem.Kind.STARTING_PICTURE)
    told = (edit.sent or {})["code_changes"]
    [line] = [each for each in told if each.startswith(real_product_again.EDIT_COPY[:40])]
    why = line.removeprefix(real_product_again.EDIT_COPY.split("{why}")[0]).removesuffix(").")
    assert line == real_product_again.EDIT_COPY.format(why=why)
    assert line in answer
    [(_, text)] = recorded(api, session_id, kind=notices.REAL_PRODUCT_NOT_PASTED_AGAIN.name)
    assert "edited-real.png" in text and why in text
    assert new_place_photo.pasted_fact(2) not in answer
    assert opened(edit.file)[960, 540].tolist() == [90, 120, 150]
    assert REAL_PRODUCT not in (edit.ruling or {})
    form = (edit.sent or {})["form"]
    assert not {"matrix", "body_mask", "pasted_photo", "body_box"} & set(form)
    # Any drawn picture's product redraw step runs on it.
    assert redraws == [edit.file]


def test_the_true_scale_is_carried_from_the_picture_to_its_edit(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = pasted_start(producer, fake_model, product_page_url)
    form = (start.sent or {})["form"]
    start.sent = {**(start.sent or {}), "form": {**form, "true_scale": 0.75}}
    start.save(update_fields=["sent"])
    given: dict[str, Any] = {}
    find = new_place.find_and_paste

    def spied(*args: Any, **kwargs: Any) -> new_place.Repasted | str:
        given.update(kwargs)
        return find(*args, **kwargs)

    monkeypatch.setattr(new_place, "find_and_paste", spied)
    drawing(fake_model, redrawn_copy)

    run(producer, fake_model, EDIT)

    assert given["true_scale"] == 0.75
    assert given["mm"] is None
    assert given["measure_person"] is not None  # the start has people in it
    edit = latest(ProducedItem.Kind.STARTING_PICTURE)
    assert (edit.sent or {})["form"]["true_scale"] == 0.75


SIZED = "code brought the product to the true size of the picture it was made from"
RELIT = "code matched the product to the picture's light"


@pytest.mark.parametrize("call", [EDIT, END], ids=["edit", "end picture"])
def test_what_was_done_about_size_and_light_is_told_after_the_pasted_fact(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
    call: tuple[str, Any],
) -> None:
    pasted_start(producer, fake_model, product_page_url)
    find = new_place.find_and_paste

    def sized_and_relit(*args: Any, **kwargs: Any) -> new_place.Repasted | str:
        found = find(*args, **kwargs)
        assert isinstance(found, new_place.Repasted)
        return dataclasses.replace(found, sized=SIZED, relit=RELIT)

    monkeypatch.setattr(new_place, "find_and_paste", sized_and_relit)
    drawing(fake_model, redrawn_copy)

    answer = run(producer, fake_model, call)

    # In a starting picture's answer the pasted fact leads (which product it holds is read
    # first); the size and light lines stay with the other changes code made.
    assert new_place_photo.pasted_fact(2) in answer
    assert f" In this picture {SIZED}. In this picture {RELIT}." in answer
    assert answer.index(new_place_photo.pasted_fact(2)) < answer.index(SIZED)


# --- an end picture -----------------------------------------------------------------------------


def test_an_end_picture_of_a_pasted_picture_gets_the_real_product_pasted_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, redraws: list[str]
) -> None:
    start = pasted_start(producer, fake_model, product_page_url)
    drawing(fake_model, redrawn_copy)

    answer = run(producer, fake_model, END)

    end = latest(ProducedItem.Kind.END_PICTURE)
    record = (end.sent or {})["real_product_pasted"]
    for key in ("body_box", "matrix", "body_mask", "pasted_photo", "found", "true_scale"):
        assert key in record
    holds_the_real_pixels(end, start, box_of(end, "real_product_pasted"))
    assert f" {new_place_photo.pasted_fact(2)}" in answer
    assert f"End picture {end.pk}: " in answer
    assert redraws == []


def test_an_end_picture_whose_copy_is_not_found_says_it_is_the_models_copy(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, redraws: list[str]
) -> None:
    pasted_start(producer, fake_model, product_page_url)
    drawing(fake_model, without_product)
    copy_not_found(fake_model)

    answer = run(producer, fake_model, END)

    end = latest(ProducedItem.Kind.END_PICTURE)
    why = (end.sent or {})["real_product_pasted"]
    assert isinstance(why, str) and why
    assert f" {real_product_again.END_COPY.format(why=why)}" in answer
    assert new_place_photo.pasted_fact(2) not in answer
    assert redraws == [end.file]


def test_an_end_picture_of_an_edit_of_a_pasted_picture_gets_the_real_product(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    pasted_start(producer, fake_model, product_page_url)
    drawing(fake_model, redrawn_copy)
    run(producer, fake_model, EDIT)
    edit = latest(ProducedItem.Kind.STARTING_PICTURE)

    answer = run(producer, fake_model, END)

    end = latest(ProducedItem.Kind.END_PICTURE)
    assert end.made_from_id == edit.pk
    box = box_of(end, "real_product_pasted")
    edit_box = box_of(edit)
    assert box[0] - edit_box[0] == pytest.approx(SHIFT[0], abs=2)
    holds_the_real_pixels(end, edit, box)
    assert new_place_photo.pasted_fact(2) in answer


# --- a shop photo of the product alone, fitted to the frame -------------------------------------

CROP = ("use_shop_photo", {"scene": 1, "library_item": 2, "method": "crop"})


def centre(picture: PIL.Image.Image) -> np.ndarray:
    """The cut-out of the fitted picture: one product in the middle of the frame."""
    width, height = picture.size
    mask = np.zeros((height, width), np.uint8)
    mask[height * 2 // 5 : height * 3 // 5, width // 3 : width * 2 // 3] = 255
    return mask


def fitted_start(
    producer: ScriptedProducer, fake_model: FakeModel, link: str, cut_out: StandInCutOut
) -> ProducedItem:
    """Scene 1 started from a shop photo of the product alone, cropped to the frame (its
    product reaches the photo's top and bottom, so it is not put in a new place)."""
    _shop_photo_in_chat(producer, fake_model, link, plain_photo(tall=True), alone="yes")
    run(producer, fake_model, CROP)
    start = latest(ProducedItem.Kind.STARTING_PICTURE)
    assert (start.sent or {})["form"]["how"] == "cropped"
    assert real_product_again.holds_own_photo(start)
    cut_out.answer = centre
    return start


@pytest.mark.parametrize("call", [EDIT, END], ids=["edit", "end picture"])
def test_a_fitted_shop_photo_is_pasted_from_where_it_lies(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    call: tuple[str, Any],
    redraws: list[str],
    monkeypatch: pytest.MonkeyPatch,
    cut_out: StandInCutOut,
    re_laid: list[str],
) -> None:
    fitted_start(producer, fake_model, product_page_url, cut_out)
    drawing(fake_model, redrawn_copy)
    given: dict[str, Any] = {}
    find = new_place.find_and_paste

    def spied(*args: Any, **kwargs: Any) -> new_place.Repasted | str:
        given["near"] = args[3]
        return find(*args, **kwargs)

    monkeypatch.setattr(new_place, "find_and_paste", spied)

    answer = run(producer, fake_model, call)

    assert np.allclose(given["near"], real_product_again.NO_MOVE)
    made = latest(
        ProducedItem.Kind.END_PICTURE if call is END else ProducedItem.Kind.STARTING_PICTURE
    )
    record = (made.sent or {})["real_product_pasted" if call is END else "form"]
    assert isinstance(record, dict) and record["pasted_photo"]
    left, top, right, bottom = record["body_box"]
    assert right - left > 0 and bottom - top > 0
    assert new_place_photo.pasted_fact(2) in answer
    assert redraws == []
    if call is EDIT:
        assert record["how"] == "cropped" and record["real_photo"] == 2
    # One thing: nothing is placed by itself (spec #1688 part 15.2).
    assert re_laid == []


def test_a_fitted_photo_whose_cut_out_covers_most_of_the_frame_is_not_pasted_from(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    cut_out: StandInCutOut,
) -> None:
    fitted_start(producer, fake_model, product_page_url, cut_out)

    def most(picture: PIL.Image.Image) -> np.ndarray:
        width, height = picture.size
        mask = np.zeros((height, width), np.uint8)
        mask[: height * 6 // 10] = 255
        return mask

    cut_out.answer = most
    drawing(fake_model, redrawn_copy)

    answer = run(producer, fake_model, EDIT)

    assert real_product_again.EDIT_COPY.format(why=real_product_again.TOO_BIG) in answer
    assert "matrix" not in (latest(ProducedItem.Kind.STARTING_PICTURE).sent or {})["form"]


# --- a closer cut -------------------------------------------------------------------------------


def test_a_closer_cut_of_a_pasted_picture_is_pasted_again_sharp(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    start = pasted_start(producer, fake_model, product_page_url)
    left, top, right, bottom = box_of(start)
    middle_x = round((left + right) / 2 / FRAME_WIDTH * 100)
    middle_y = round((top + bottom) / 2 / FRAME_HEIGHT * 100)

    producer.told(
        "Show me closer.",
        ("show_close_frame", {"scene": 1, "crop_x": middle_x, "crop_y": middle_y, "closeness": 2}),
        "Here.",
    )

    preview = ToolCall.objects.filter(tool="show_close_frame").latest("pk")
    _, close = preview.pictures
    assert "close-frame-real" in close["key"]
    cut = opened(close["key"])
    # The same crop, only enlarged, for comparison.
    whole = PIL.Image.fromarray(opened(start.file))
    box = crop_box(whole.size, middle_x * FRAME_WIDTH // 100, middle_y * FRAME_HEIGHT // 100, 2)
    enlarged = np.asarray(whole.crop(box).resize(whole.size, PIL.Image.Resampling.LANCZOS))
    centre = (FRAME_HEIGHT // 2 - 150, FRAME_HEIGHT // 2 + 150)
    patch = (slice(*centre), slice(FRAME_WIDTH // 2 - 150, FRAME_WIDTH // 2 + 150))
    assert detail(cut[patch]) > 1.5 * detail(enlarged[patch])


# --- "fix only the product" ---------------------------------------------------------------------


FILED = (
    "file_scene_change",
    {
        "scene": 1,
        "instruction": "Draw the pendant with its one loop.",
        "quotes": ["The pendant has two loops."],
        "new_asked_change": "The pendant shows its one loop.",
        "product_looks_wrong": True,
    },
)


def look_checked(fix: str) -> tuple[str, dict[str, Any]]:
    return "check_product_look", {
        "scene": 1,
        "look_line": "right",
        "picture_change": "The pendant has one loop.",
        "fix": fix,
    }


@pytest.mark.parametrize("edited", [False, True], ids=["pasted", "edit of a pasted one"])
def test_a_pasted_picture_is_answered_as_a_picture_not_drawn(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    edited: bool,
    api: APIClient,
    session_id: str,
) -> None:
    pasted_start(producer, fake_model, product_page_url)
    if edited:
        drawing(fake_model, redrawn_copy)
        run(producer, fake_model, EDIT)
    picture = latest(ProducedItem.Kind.STARTING_PICTURE)
    producer.told("The pendant has two loops. It has one.", FILED, "Filed.")

    producer.told("Fix it.", look_checked(look_check.PRODUCT_ONLY), "Checked.")
    producer.told("Fix it.", look_checked(look_check.WHOLE), "Checked.")

    product_only, whole = results_of("check_product_look")[-2:]
    why = look_check.NOT_DRAWN.format(scene=1)
    assert look_check.NOT_FIXED.format(scene=1, why=why, saved="") in product_only
    # "Draw the picture again" redoes nothing for a picture not drawn, and records it.
    [(_, text)] = recorded(api, session_id, kind=notices.LOOK_CHECK_REDO_NOT_STARTED.name)
    assert text in whole
    assert latest(ProducedItem.Kind.STARTING_PICTURE).pk == picture.pk


def test_a_closer_cut_of_an_edited_fitted_photo_is_pasted_again_with_no_failure(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    cut_out: StandInCutOut,
    api: APIClient,
    session_id: str,
) -> None:
    fitted_start(producer, fake_model, product_page_url, cut_out)
    drawing(fake_model, redrawn_copy)
    run(producer, fake_model, EDIT)
    edit = latest(ProducedItem.Kind.STARTING_PICTURE)
    assert new_place_photo.holds_paste(edit)

    producer.told(
        "Show me closer.",
        ("show_close_frame", {"scene": 1, "crop_x": 50, "crop_y": 50, "closeness": 2}),
        "Here.",
    )

    _, close = ToolCall.objects.filter(tool="show_close_frame").latest("pk").pictures
    assert "close-frame-real" in close["key"]
    assert not recorded(api, session_id, kind=notices.REAL_PHOTO_DETAIL_FELL_BACK.name)


# --- a fitted shop photo that shows more than the product (spec #1688 part 10) ------------------

# Three jars on a white ledge, each a busy print, clear of each other; all inside the middle of
# the photo, so a crop to the frame keeps every one.
JARS = ((330, 380, 480, 820), (525, 360, 675, 840), (720, 380, 870, 820))


def three_jars() -> bytes:
    photo = np.full((1200, 1200, 3), 255, np.uint8)
    rng = np.random.default_rng(11)
    for left, top, right, bottom in JARS:
        photo[top:bottom, left:right] = rng.integers(40, 200, (bottom - top, right - left, 3))
    return png(photo)


def not_white(picture: PIL.Image.Image) -> np.ndarray:
    """The faked cut-out: every thing that is not the white ledge, so three separate blobs."""
    pixels = np.asarray(picture.convert("RGB"))
    return np.where(pixels.min(axis=2) < 235, 255, 0).astype(np.uint8)


def jar_boxes(pixels: np.ndarray) -> list[tuple[int, int, int, int]]:
    """The box of each jar in a fitted picture, left to right."""
    count, _, stats, _ = cv2.connectedComponentsWithStats(
        (pixels.min(axis=2) < 235).astype(np.uint8)
    )
    boxes = [
        (int(x), int(y), int(x + w), int(y + h))
        for x, y, w, h, area in stats[1:count]
        if area > 1000
    ]
    return sorted(boxes)


def three_jars_start(
    producer: ScriptedProducer, fake_model: FakeModel, link: str, cut_out: StandInCutOut
) -> ProducedItem:
    """Scene 1 started from a shop photo of three jars, labelled not alone, cropped to the
    frame."""
    _shop_photo_in_chat(producer, fake_model, link, three_jars(), alone="no")
    run(producer, fake_model, CROP)
    start = latest(ProducedItem.Kind.STARTING_PICTURE)
    assert (start.sent or {})["form"]["how"] == "cropped"
    cut_out.answer = not_white
    return start


@pytest.mark.parametrize("call", [EDIT, END], ids=["edit", "end picture"])
def test_every_thing_of_a_fitted_photo_not_alone_is_pasted_again(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    call: tuple[str, Any],
    redraws: list[str],
    cut_out: StandInCutOut,
) -> None:
    start = three_jars_start(producer, fake_model, product_page_url, cut_out)
    assert real_product_again.holds_own_photo(start)
    jars = jar_boxes(opened(start.file))
    assert len(jars) == 3
    drawing(fake_model, redrawn_copy)

    answer = run(producer, fake_model, call)

    made = latest(
        ProducedItem.Kind.END_PICTURE if call is END else ProducedItem.Kind.STARTING_PICTURE
    )
    record = (made.sent or {})["real_product_pasted" if call is END else "form"]
    assert isinstance(record, dict) and record["pasted_photo"] and record["body_mask"]
    assert new_place_photo.pasted_fact(2) in answer
    assert redraws == []
    real = opened(start.file)
    copy = opened(file_store.save("copy.png", redrawn_copy([file_store.read(start.file)])))
    kept = opened(made.file)
    for left, top, right, bottom in jars:
        # Each jar lies where the model drew its copy (moved by SHIFT), with the photo's pixels.
        moved = (left + SHIFT[0], top + SHIFT[1], right + SHIFT[0], bottom + SHIFT[1])
        assert detail(inside(kept, moved)) > 0.6 * detail(inside(real, (left, top, right, bottom)))
        assert detail(inside(kept, moved)) > 3 * detail(inside(copy, moved))
    if call is EDIT:
        assert record["how"] == "cropped" and record["real_photo"] == 2


def test_an_edit_of_a_fitted_photo_not_alone_whose_copy_is_not_found_says_why(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    cut_out: StandInCutOut,
    api: APIClient,
    session_id: str,
) -> None:
    three_jars_start(producer, fake_model, product_page_url, cut_out)
    drawing(fake_model, without_product)
    copy_not_found(fake_model)

    answer = run(producer, fake_model, EDIT)

    edit = latest(ProducedItem.Kind.STARTING_PICTURE)
    told = (edit.sent or {})["code_changes"]
    opening = real_product_again.EDIT_COPY.split("{why}")[0]
    assert opening == (
        "The product in this picture is now the picture model's copy, because code couldn't "
        "find it to paste the real product again ("
    )
    [line] = [each for each in told if each.startswith(opening)]
    why = line.removeprefix(opening).removesuffix(").")
    assert why != real_product_again.NOT_HELD
    assert line in answer
    [(_, text)] = recorded(api, session_id, kind=notices.REAL_PRODUCT_NOT_PASTED_AGAIN.name)
    assert why in text
    assert opened(edit.file)[960, 540].tolist() == [90, 120, 150]
    assert new_place_photo.pasted_fact(2) not in answer


def test_the_reason_for_a_picture_with_no_fitted_shop_photo_is_worded_as_the_spec_says() -> None:
    assert real_product_again.NOT_HELD == "the picture it was made from holds no fitted shop photo"


# --- each thing of a fitted photo placed by itself (spec #1688 part 15) -------------------------


def each_moved(*shifts: int | None) -> Callable[[Sequence[bytes]], bytes]:
    """The picture model's edit of a picture of separate things: each thing redrawn moved
    sideways by its own shift (left to right), on the plain ledge, softened and recoloured. A
    shift of None leaves that thing out: flat grey where it was."""

    def draw(pictures: Sequence[bytes]) -> bytes:
        with PIL.Image.open(io.BytesIO(pictures[0])) as source:
            pixels = np.asarray(source.convert("RGB").resize((FRAME_WIDTH, FRAME_HEIGHT)))
        out = np.full_like(pixels, 255)
        for (left, top, right, bottom), shift in zip(jar_boxes(pixels), shifts, strict=True):
            if shift is None:
                out[top:bottom, left:right] = 150
                continue
            out[top:bottom, left + shift : right + shift] = pixels[top:bottom, left:right]
        soft = cv2.GaussianBlur(out.astype(np.float32), (0, 0), 1.2) * np.array(RECOLOUR)
        return png(np.clip(soft, 0, 255))

    return draw


def likeness(made: np.ndarray, real: np.ndarray) -> float:
    """How alike two patches of the same size are, whatever their light: 1 is the same."""
    grey = [
        cv2.cvtColor(np.ascontiguousarray(each.astype(np.uint8)), cv2.COLOR_RGB2GRAY).astype(
            np.float32
        )
        for each in (made, real)
    ]
    return float(cv2.matchTemplate(grey[0], grey[1], cv2.TM_CCOEFF_NORMED).max())


def at(box: Sequence[int], shift: int) -> tuple[int, int, int, int]:
    left, top, right, bottom = box
    return left + shift, top, right + shift, bottom


def holds_each_jar_where_drawn(
    made: ProducedItem, real: np.ndarray, jars: Sequence[Sequence[int]], shifts: Sequence[int]
) -> None:
    """Each jar in `made` is the photo's own pixels, lying where the drawing has it."""
    kept = opened(made.file)
    for jar, shift in zip(jars, shifts, strict=True):
        assert likeness(inside(kept, at(jar, shift)), inside(real, jar)) > 0.8
        # Under a fit off by the shift of another jar the pixels would not match.
        assert likeness(inside(kept, at(jar, shift + 8)), inside(real, jar)) < 0.5


@pytest.fixture
def re_laid(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The key of every re-laid photo saved."""
    keys: list[str] = []
    save = real_photo.save_picture

    def spied(picture: PIL.Image.Image, name: str, **kwargs: Any) -> str:
        key = save(picture, name, **kwargs)
        if name == real_product_again.RE_LAID:
            keys.append(key)
        return key

    monkeypatch.setattr(real_photo, "save_picture", spied)
    return keys


def test_each_thing_of_a_fitted_photo_is_placed_where_the_edit_drew_it(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    cut_out: StandInCutOut,
    re_laid: list[str],
) -> None:
    start = three_jars_start(producer, fake_model, product_page_url, cut_out)
    real = opened(start.file)
    jars = jar_boxes(real)
    looked_at: list[np.ndarray] = []

    def spied(picture: PIL.Image.Image) -> np.ndarray:
        looked_at.append(np.asarray(picture.convert("RGB")))
        return not_white(picture)

    cut_out.answer = spied
    shifts = (-8, 0, 8)
    drawing(fake_model, each_moved(*shifts))

    answer = run(producer, fake_model, EDIT)

    edit = latest(ProducedItem.Kind.STARTING_PICTURE)
    holds_each_jar_where_drawn(edit, real, jars, shifts)
    form = (edit.sent or {})["form"]
    [key] = re_laid
    assert form["pasted_photo"] == key
    assert form["how"] == "cropped" and form["real_photo"] == 2
    assert form["true_scale"] is None
    assert new_place_photo.pasted_fact(2) in answer
    # The cut-out model looked at the fitted picture, never at the re-laid photo.
    photo = opened(key)
    assert looked_at
    assert not any(each.shape == photo.shape and np.array_equal(each, photo) for each in looked_at)


def test_each_thing_is_placed_by_itself_again_in_an_edit_of_the_edit(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    cut_out: StandInCutOut,
    re_laid: list[str],
) -> None:
    start = three_jars_start(producer, fake_model, product_page_url, cut_out)
    real = opened(start.file)
    jars = jar_boxes(real)
    drawing(fake_model, each_moved(-8, 0, 8))
    run(producer, fake_model, EDIT)
    first = latest(ProducedItem.Kind.STARTING_PICTURE)
    drawing(fake_model, each_moved(8, -8, 0))

    run(producer, fake_model, ("edit_scene_picture", {**EDIT[1], "change": "Softer light."}))

    second = latest(ProducedItem.Kind.STARTING_PICTURE)
    assert second.pk != first.pk and (second.sent or {})["edited_from"] == first.pk
    holds_each_jar_where_drawn(second, real, jars, (0, -8, 8))
    assert len(re_laid) == 2
    assert (second.sent or {})["form"]["pasted_photo"] == re_laid[1]


def test_a_thing_the_edit_left_out_places_no_thing_by_itself(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    cut_out: StandInCutOut,
    re_laid: list[str],
) -> None:
    three_jars_start(producer, fake_model, product_page_url, cut_out)
    drawing(fake_model, each_moved(-8, None, 8))

    run(producer, fake_model, EDIT)

    assert re_laid == []
    form = (latest(ProducedItem.Kind.STARTING_PICTURE).sent or {})["form"]
    assert form.get("pasted_photo") is None or real_product_again.RE_LAID not in str(
        form["pasted_photo"]
    )
