"""The whole real-product flow end to end (spec #1640, ticket #1657).

Each earlier ticket tested its own slice, with the other slices faked at their seams. These chat
tests drive the main flows through the Producer's tool calls with every seam real (the copy
search, the loose paste, the stand-in, the size step, the relight) and only outside services
faked at the gateway: the picture model draws its copy of the laid product as the test says,
the copy finder and the person measure answer as the test says, the relight model gives the
crop back as it was sent, and the cut-out model is the suite's colour stand-in."""

import io
import math
import re
from collections.abc import Callable, Sequence
from typing import Any

import cv2
import numpy as np
import PIL.Image
import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import show_pictures
from agents.models import ToolCall
from agents.scene_agent import new_place_photo, small_in_frame
from agents.scene_agent.draw_starting_picture import WHICH_PRODUCT
from agents.scene_agent.picture_check import REAL_PRODUCT
from agents.scene_agent.still_shot import crop_box
from gateway.fake import RELIGHT, FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import (
    body_measure,
    copy_finder,
    new_place,
    notices,
    paste_over_copy,
    paste_relight,
    product_cut_out,
)
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import ProducedItem, SceneStep
from jobs.picture_rules import BEFORE_FILM_FACT
from jobs.true_size import beside_person, cannot_line, resized_line

from .conftest import ScriptedProducer, recorded, results_of
from .test_new_place import drawing, photo_with, scene
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import recent_results
from .test_real_product_in_scene import NECK, ON, in_chat, picture_of, used
from .test_real_product_later_pictures import EDIT, SHIFT, detail, png, redrawn_copy
from .test_scene_end_pictures import end_picture

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

# The product: a printed box 260 px wide and 320 px tall in a 600 px photo on white, its real
# longest side 60 mm. In a frame showing 24 cm it is laid 270 px long.
PHOTO, PRODUCT = photo_with()
# The same product in a wide photo, so it can be laid small with enough of the photo's own
# pixels across the frame: in a frame showing 52 cm it is laid 125 px long.
WIDE_PHOTO, _ = photo_with(size=(1500, 1500))
FAR_CM = 52
FAR_LAID_PX = 125
MM = 60
FRAME_CM = 24
LAID_PX = 270
GREY = np.array(new_place.GREY, np.int16)
# The colour of a plain copy the picture model draws with none of the photo's print.
COPY_COLOUR = (170, 60, 50)


def opened(pictures: Sequence[bytes]) -> np.ndarray:
    """The first picture sent, as RGB pixels."""
    with PIL.Image.open(io.BytesIO(pictures[0])) as picture:
        return np.asarray(picture.convert("RGB"))


def laid_on(canvas: np.ndarray) -> np.ndarray:
    """Photo pixels to frame pixels where the canvas lays the product: read off the canvas, as
    the picture model sees it."""
    ys, xs = np.nonzero(np.abs(canvas.astype(np.int16) - GREY).max(axis=2) > 10)
    rows, columns = np.nonzero(PRODUCT)
    scale = (xs.max() + 1 - xs.min()) / (columns.max() + 1 - columns.min())
    return np.asarray(
        [[scale, 0, xs.min() - columns.min() * scale], [0, scale, ys.min() - rows.min() * scale]],
        np.float32,
    )


Change = Callable[[np.ndarray], np.ndarray]


def about_middle(
    laid: np.ndarray, *, wide: float = 1.0, tall: float = 1.0, turn: float = 0.0
) -> np.ndarray:
    """`laid` stretched `wide` and `tall` and turned `turn` degrees about the product's middle."""
    rows, columns = np.nonzero(PRODUCT)
    middle = np.asarray([columns.mean(), rows.mean()], np.float32)
    at = laid[:, :2] @ middle + laid[:, 2]
    radians = math.radians(turn)
    turned = np.asarray(
        [[math.cos(radians), -math.sin(radians)], [math.sin(radians), math.cos(radians)]],
        np.float32,
    )
    linear = turned @ np.diag(np.asarray([wide, tall], np.float32)) @ laid[:, :2]
    return np.column_stack([linear, at - linear @ middle]).astype(np.float32)


def draws_copy(
    change: Change = lambda laid: laid,
    *,
    background: Callable[[np.ndarray], np.ndarray] | None = None,
    flat: bool = False,
    photo: np.ndarray = PHOTO,
) -> Callable[[Sequence[bytes]], bytes]:
    """The picture model's drawing: its own softer, grainy copy of the laid product where
    `change` puts it, over `background` (made from where the product was laid; a smooth
    gradient by default); `flat`: a copy of one plain colour, with none of the photo's print."""
    product = np.zeros(photo.shape[:2], bool)
    product[: PRODUCT.shape[0], : PRODUCT.shape[1]] = PRODUCT
    photo = photo.copy()
    if flat:
        photo[product] = COPY_COLOUR

    def draw(pictures: Sequence[bytes]) -> bytes:
        laid = laid_on(opened(pictures))
        ground = None if background is None else background(laid)
        matrix = change(laid)
        drawn = drawing(photo, product, matrix, background=ground)
        size = (drawn.shape[1], drawn.shape[0])
        copy = cv2.warpAffine(product.astype(np.uint8), matrix, size, flags=cv2.INTER_NEAREST)
        return png(np.where(copy[..., None] > 0, grainy(drawn), drawn))

    return draw


def grainy(pixels: np.ndarray) -> np.ndarray:
    """Pixels with the picture model's own fine grain: its copy of the product is close to the
    photo but never its pixels, down to the finest detail."""
    grain = np.random.default_rng(5).normal(0, 14, pixels.shape)
    return np.clip(pixels.astype(np.float32) + grain, 0, 255).astype(np.uint8)


def redrawn(pictures: Sequence[bytes]) -> bytes:
    """The picture model's edit or end picture of a picture: moved, softened and recoloured
    (`redrawn_copy`), with its own grain."""
    return png(grainy(opened([redrawn_copy(pictures)])))


def box_of(matrix: np.ndarray) -> dict[str, float]:
    """The copy finder's box, as shares of the frame, round the product laid by `matrix`."""
    where = cv2.warpAffine(PRODUCT.astype(np.uint8) * 255, matrix, (FRAME_WIDTH, FRAME_HEIGHT))
    ys, xs = np.nonzero(where)
    return {
        "left": xs.min() / FRAME_WIDTH,
        "top": ys.min() / FRAME_HEIGHT,
        "right": (xs.max() + 1) / FRAME_WIDTH,
        "bottom": (ys.max() + 1) / FRAME_HEIGHT,
    }


def laid_from(form: dict[str, Any]) -> np.ndarray:
    """Photo pixels to frame pixels where the canvas laid the photo, from the picture's record."""
    left, top, width, height = form["placed"]
    return np.asarray(
        [[width / PHOTO.shape[1], 0, left], [0, height / PHOTO.shape[0], top]], np.float32
    )


def picture_pixels(key: str) -> np.ndarray:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return np.asarray(picture.convert("RGB"), np.float32)


def pasted_where(record: dict[str, Any]) -> np.ndarray:
    """Where the record's pasted body lies in the frame (0 or 255)."""
    body = product_cut_out.open_mask(record["body_mask"])
    matrix = np.asarray(record["matrix"], np.float32)
    return cv2.warpAffine(body, matrix, (FRAME_WIDTH, FRAME_HEIGHT), flags=cv2.INTER_NEAREST)


# The wall's edge stands this far to the right of the product's middle: past the disc a resize
# scales, and nearer than the ring a shrink to two thirds needs.
WALL_AWAY = 130
WALL = (30, 30, 35)


def with_a_wall(laid: np.ndarray) -> np.ndarray:
    """The drawn place with a wall's straight edge standing close to the right of the product
    laid by `laid`."""
    rows, columns = np.nonzero(PRODUCT)
    middle = laid[0, 0] * columns.mean() + laid[0, 2]
    out = scene().copy()
    out[:, round(middle) + WALL_AWAY :] = WALL
    return out


def made(
    producer: ScriptedProducer, fake_model: FakeModel, frame_shows_cm: float = FRAME_CM
) -> tuple[str, str]:
    """The Producer puts the real product on the person in scene 1 at true size; the step runs.
    What it was told at once, and the answer with the picture."""
    told = used(producer, place_and_light=NECK, frame_shows_cm=frame_shows_cm, **ON)
    producer.steps.run_next()
    return told, recent_results(fake_model)[-1].text


def neck_measure(px: float) -> dict[str, Any]:
    """The person measure's answer: an adult wearing the product, the neck `px` frame pixels
    across (10 cm), the product's longest side readable."""
    span = px / FRAME_WIDTH * 1000
    return {
        "person": "adult",
        "product_on": "neck",
        "product_box": None,
        "longest_side_readable": True,
        "readable_why": "the pendant lies flat to the camera",
        "pupils": None,
        "neck": {
            "first": {"x": round(500 - span / 2), "y": 300},
            "second": {"x": round(500 + span / 2), "y": 300},
        },
        "knuckles": None,
        "fingertip": None,
        "face": None,
    }


def true_size_next_to_the_person(fake_model: FakeModel, true_px: float) -> None:
    """The person in every picture is drawn at the size that makes the product `true_px` long."""
    neck = true_px / (MM / 10) * 10
    fake_model.answer_unscripted(body_measure.PURPOSE, lambda _: neck_measure(neck))


@pytest.fixture
def relighting(fake_model: FakeModel, settings: Settings) -> FakeModel:
    """The relight is on; its model gives back the crop it was sent, which keeps the product's
    outline and colour, so the relight is kept."""
    settings.FAL_KEY = "fal-test-key"
    return fake_model


def product_photo() -> bytes:
    return png(PHOTO)


def holds_the_real_print(key: str, record: dict[str, Any], photo: np.ndarray = PHOTO) -> None:
    """The picture at `key` holds the photo's own print where `record` says it was pasted: its
    fine detail there follows the photo's, laid by the record's matrix (light and tint aside)."""
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        pixels = np.asarray(picture.convert("RGB"), np.float32)
    matrix = np.asarray(record["matrix"], np.float32)
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    # Shrunk with area averaging first, as the paste does, so the reference doesn't alias.
    scale = float(np.sqrt(abs(np.linalg.det(matrix[:, :2]))))
    small = cv2.resize(photo, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    moved = matrix.copy()
    moved[:, :2] /= scale
    own = cv2.warpAffine(small, moved, size, flags=cv2.INTER_LINEAR).astype(np.float32)
    product = np.zeros(photo.shape[:2], np.uint8)
    product[: PRODUCT.shape[0], : PRODUCT.shape[1]] = PRODUCT * 255
    where = cv2.warpAffine(product, matrix, size)
    inside = cv2.erode(where, np.ones((15, 15), np.uint8)) > 0
    assert inside.sum() > 1000
    assert _alike(pixels, own, inside) > 0.9


def _alike(one: np.ndarray, other: np.ndarray, inside: np.ndarray) -> float:
    """How closely the fine detail of two pictures agrees inside a mask (1: the same)."""

    def fine(pixels: np.ndarray) -> np.ndarray:
        return np.asarray((pixels - cv2.GaussianBlur(pixels, (0, 0), 3))[inside]).ravel()

    return float(np.corrcoef(fine(one), fine(other))[0, 1])


def raises(why: str) -> Callable[[Any], dict[str, Any]]:
    """A paid call's answer that fails."""

    def answer(_: Any) -> dict[str, Any]:
        raise RuntimeError(why)

    return answer


def told_lines(answer: str) -> list[str]:
    """The lines code told with a picture: which product it holds, then each "In this
    picture ..." line."""
    which = answer[answer.index(WHICH_PRODUCT) :].split(" Starting picture ")[0]
    return [which, *(f"In this picture {each}" for each in answer.split(" In this picture ")[1:])]


def stand_in_words(how: str) -> str:
    """What a stand-in paste says, up to the copy's size against the real one."""
    return paste_over_copy.SAID.split("{ratio")[0].format(how=how)


def run(producer: ScriptedProducer, fake_model: FakeModel, call: tuple[str, Any]) -> str:
    producer.told("Make it.", call, "On it.")
    producer.steps.run_next()
    return recent_results(fake_model)[-1].text


def filmed(producer: ScriptedProducer, **details: Any) -> str:
    producer.told("Film it.", film(**details), "On it.")
    return results_of("film")[-1]


def test_flow_1_a_real_product_on_a_person_is_laid_pasted_sized_relit_and_filmed(
    producer: ScriptedProducer,
    relighting: FakeModel,
    product_page_url: str,
) -> None:
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, product_photo(), mm=MM)
    fake_model.draws(new_place.PURPOSE, draws_copy())
    true_size_next_to_the_person(fake_model, 0.75 * LAID_PX)

    told, answer = made(producer, fake_model)

    # Laid at its true size by the frame.
    assert f"Code laid the product {LAID_PX} px long: its real 60 mm in a frame showing 24 cm." in (
        told
    )
    start = picture_of()
    form = (start.sent or {})["form"]
    assert form["found"] == "near where it was laid"
    # Sized by the person: the person makes it 0.75 of the laid size, and the picture is resized.
    assert form["pasted_scale"] == pytest.approx(0.75, abs=0.02)
    assert form["warp"] is not None
    assert form["body_size"]["true_px"] == pytest.approx(0.75 * LAID_PX, abs=2)
    left, top, right, bottom = form["body_box"]
    assert bottom - top == pytest.approx(0.75 * LAID_PX, abs=3)
    assert (start.ruling or {})[REAL_PRODUCT] is True
    assert (start.ruling or {})["product_height_px"] == bottom - top
    # Relit once, the relight kept.
    assert form["relit"] == paste_relight.RELIT
    assert len(fake_model.relights_sent) == 1
    # The real pixels: the photo's own print sits where the record says it was pasted.
    holds_the_real_print(start.file, form)
    # The answer's lines, in order: which product, the picture, the film fact, then what code
    # did about size and light.
    lines = [
        new_place_photo.pasted_fact(2, round(form["line_up_error"], 1)),
        f"Starting picture {start.pk}: ",
        small_in_frame.REAL_PRODUCT_FILM_FACT,
        f"In this picture {form['sized']}.",
        f"In this picture {paste_relight.RELIT}.",
    ]
    places = [answer.index(line) for line in lines]
    assert places == sorted(places)
    asked, done = form["body_size"]["s_asked"], form["body_size"]["s_done"]
    assert form["sized"] == resized_line(1 / asked, asked / done, beside_person(rough=False))

    # The real product can be filmed without a fixed last frame.
    assert filmed(producer, move="action").startswith("Started filming")
    producer.steps.run_next()
    [request] = fake_model.broll_clips_asked
    assert "end_picture" not in request

    # An end picture: the model redraws the scene, code pastes the real product again.
    fake_model.draws("make_end_picture", redrawn)
    end_answer = run(producer, fake_model, end_picture())
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    record = (end.sent or {})["real_product_pasted"]
    assert isinstance(record, dict)
    assert new_place_photo.pasted_fact(2) in end_answer
    holds_the_real_print(end.file, record)
    # Its person sets the same true size: not resized again.
    end_box = record["body_box"]
    assert end_box[3] - end_box[1] == pytest.approx(bottom - top, abs=3)

    # Filmed pinned to the end picture: started.
    assert filmed(producer, move="action", end_picture=end.pk).startswith("Started filming")
    assert SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).count() == 2


# --- flow 2: the copy is drawn stretched ------------------------------------------------------


def test_flow_2_a_stretched_copy_is_pasted_at_its_best_fit_with_the_leftover_covered(
    producer: ScriptedProducer, relighting: FakeModel, product_page_url: str
) -> None:
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, product_photo(), mm=MM)
    # 12% taller than wide: no single shift and size fits it.
    fake_model.draws(new_place.PURPOSE, draws_copy(lambda laid: about_middle(laid, tall=1.12)))

    _, answer = made(producer, fake_model)

    start = picture_of()
    form = (start.sent or {})["form"]
    assert form["found"].startswith("best same-shape fit, after: line-up error ")
    # Which product it holds, what was covered, and the light come before the film fact.
    findings, _, closing = answer.rpartition("\n\n")
    assert closing == BEFORE_FILM_FACT
    told = told_lines(findings)
    assert told[0].startswith(WHICH_PRODUCT)
    unposted = show_pictures.shows_when_filmed(f"Starting picture {start.pk}")
    assert len(told) == 3 and told[2] == f"In this picture {paste_relight.RELIT}. {unposted}"
    assert (start.ruling or {})[REAL_PRODUCT] is True
    holds_the_real_print(start.file, form)
    # Where the stretched copy reached past the real product, the leftover is covered with the
    # drawn place: none of the copy's print is left there.
    stretched = about_middle(laid_from(form), tall=1.12)
    copy = cv2.warpAffine(PRODUCT.astype(np.uint8) * 255, stretched, (FRAME_WIDTH, FRAME_HEIGHT))
    real = cv2.dilate(pasted_where(form), np.ones((5, 5), np.uint8))
    leftover = (copy > 0) & (real == 0)
    assert leftover.sum() > 150
    pixels = picture_pixels(start.file)
    assert np.abs(pixels - scene().astype(np.float32))[leftover].mean() < 10


# --- flow 3: the copy can't be lined up ----------------------------------------------------------


def test_flow_3_a_copy_that_never_lines_up_is_stood_in_for_and_relit_with_its_cover_map(
    producer: ScriptedProducer,
    relighting: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, product_photo(), mm=MM)
    drawn: list[np.ndarray] = []

    def turned(laid: np.ndarray) -> np.ndarray:
        drawn.append(about_middle(laid, wide=0.7, tall=0.7, turn=25))
        return drawn[-1]

    # The model's copy is smaller, turned and plain: no matching point, no outline fits it.
    fake_model.draws(new_place.PURPOSE, draws_copy(turned, flat=True))
    fake_model.answer_unscripted(copy_finder.PURPOSE, lambda _: {"box": box_of(drawn[-1])})

    _, answer = made(producer, fake_model)

    start = picture_of()
    form = (start.sent or {})["form"]
    assert form["found"].startswith(f"{new_place.STAND_IN}, after: ")
    assert ModelCall.objects.filter(purpose=copy_finder.PURPOSE).exists()
    # Pasted at its true size by the frame, turned to the copy's angle.
    assert form["pasted_scale"] == pytest.approx(1.0, abs=0.01)
    matrix = np.asarray(form["matrix"])
    assert math.degrees(math.atan2(matrix[1, 0], matrix[0, 0])) == pytest.approx(25, abs=3)
    holds_the_real_print(start.file, form)
    stood_in = f"In this picture {stand_in_words(paste_over_copy.BY_FRAME)}"
    assert stood_in in answer
    assert f"{paste_over_copy.TURNED.format(tilt=25)}." in answer
    assert answer.index(new_place_photo.pasted_fact(2)) < answer.index(stood_in)
    assert (start.ruling or {})[REAL_PRODUCT] is True
    # Nothing of the plain copy is left beside the real product.
    pixels = picture_pixels(start.file)
    beside = ~cv2.dilate(pasted_where(form), np.ones((7, 7), np.uint8)).astype(bool)
    plain = np.abs(pixels - np.asarray(COPY_COLOUR, np.float32)).max(axis=2) < 20
    assert (plain & beside).sum() < 50
    # Recorded: the stand-in, and the relight taking the covered surface from its answer.
    [(_, text)] = recorded(api, session_id, kind=notices.NEW_PLACE_STAND_IN.name)
    assert text.startswith(f"Scene 1: library item 2: {stand_in_words(paste_over_copy.BY_FRAME)}")
    [(_, relit)] = recorded(api, session_id, kind=notices.NEW_PLACE_RELIT.name)
    assert relit.endswith("; the covered surface was taken from the relit crop.")
    assert form["relit"] == paste_relight.RELIT


# --- flow 4: drawn 1.5 times too big next to the person, a wall edge close by ---------------------


def test_flow_4_a_product_that_cant_be_resized_is_stood_in_for_at_its_true_size(
    producer: ScriptedProducer,
    relighting: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, png(WIDE_PHOTO), mm=MM)
    fake_model.draws(new_place.PURPOSE, draws_copy(background=with_a_wall, photo=WIDE_PHOTO))
    true_size_next_to_the_person(fake_model, FAR_LAID_PX / 1.5)

    told, answer = made(producer, fake_model, frame_shows_cm=FAR_CM)

    assert f"Code laid the product {FAR_LAID_PX} px long" in told
    start = picture_of()
    form = (start.sent or {})["form"]
    # The resize says "can't": the wall would bend.
    why = re.search(r"\(([^()]*)\)", form["found"])
    assert why is not None and why.group(1).endswith(" px away would bend")
    drawn = 1 / form["body_size"]["s_asked"]
    assert drawn == pytest.approx(1.5, abs=0.05)
    assert form["found"] == (
        f"{new_place.STAND_IN}, after: "
        f"{cannot_line(drawn, why.group(1), beside_person(rough=False))}"
    )
    assert form["warp"] is None
    # No finder was asked: the copy lay where the line-up put it.
    assert not ModelCall.objects.filter(purpose=copy_finder.PURPOSE).exists()
    # The stand-in pasted the real product at its true size next to the person.
    left, top, right, bottom = form["body_box"]
    assert bottom - top == pytest.approx(FAR_LAID_PX / 1.5, abs=3)
    assert form["body_size"]["true_px"] == pytest.approx(FAR_LAID_PX / 1.5, abs=1)
    holds_the_real_print(start.file, form, WIDE_PHOTO)
    assert f"In this picture {stand_in_words(paste_over_copy.BY_PERSON)}1.5" in answer
    assert (start.ruling or {})[REAL_PRODUCT] is True
    assert (start.ruling or {})["product_height_px"] == bottom - top
    # The wall stands as drawn.
    pixels = picture_pixels(start.file)
    middle = (left + right) // 2
    wall = pixels[top - 40 : bottom + 40, middle + WALL_AWAY + 4 : middle + WALL_AWAY + 60]
    assert np.abs(wall - np.asarray(WALL, np.float32)).max() <= 3
    assert recorded(api, session_id, kind=notices.NEW_PLACE_STAND_IN.name)


# --- flow 5: an edit of a pasted picture, then a closer cut of the edit --------------------------


def test_flow_5_an_edit_and_a_closer_cut_of_the_edit_both_hold_the_real_product(
    producer: ScriptedProducer, relighting: FakeModel, product_page_url: str
) -> None:
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, product_photo(), mm=MM)
    fake_model.draws(new_place.PURPOSE, draws_copy())
    true_size_next_to_the_person(fake_model, 0.75 * LAID_PX)
    made(producer, fake_model)
    start = picture_of()
    start_box = (start.sent or {})["form"]["body_box"]

    # The edit: the model redraws the whole picture, its product moved and softened.
    fake_model.draws("draw_scene_picture", redrawn)
    answer = run(producer, fake_model, EDIT)

    edit = picture_of()
    assert edit.pk != start.pk and (edit.sent or {})["edited_from"] == start.pk
    form = (edit.sent or {})["form"]
    box = form["body_box"]
    assert box[0] - start_box[0] == pytest.approx(SHIFT[0], abs=2)
    assert box[1] - start_box[1] == pytest.approx(SHIFT[1], abs=2)
    # Its person sets the same true size: not resized again.
    assert box[3] - box[1] == pytest.approx(start_box[3] - start_box[1], abs=3)
    holds_the_real_print(edit.file, form)
    assert new_place_photo.pasted_fact(2) in answer
    assert answer.index(new_place_photo.pasted_fact(2)) < answer.index("Starting picture ")
    assert (edit.ruling or {})[REAL_PRODUCT] is True
    assert new_place_photo.holds_paste(edit)

    # A closer cut of the edit: the real product is pasted again into the enlarged crop.
    left, top, right, bottom = box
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
    cut = picture_pixels(close["key"])
    whole = PIL.Image.open(io.BytesIO(file_store.read(edit.file)))
    crop = crop_box(whole.size, middle_x * FRAME_WIDTH // 100, middle_y * FRAME_HEIGHT // 100, 2)
    enlarged = np.asarray(
        whole.convert("RGB").crop(crop).resize(whole.size, PIL.Image.Resampling.LANCZOS),
        np.float32,
    )
    patch = (
        slice(FRAME_HEIGHT // 2 - 150, FRAME_HEIGHT // 2 + 150),
        slice(FRAME_WIDTH // 2 - 150, FRAME_WIDTH // 2 + 150),
    )
    assert detail(cut[patch]) > 1.5 * detail(enlarged[patch])

    # Pinned to that close frame with a push in, the edit is filmed.
    assert filmed(producer, move="push in", close_frame=preview.pk).startswith("Started filming")


# --- flow 6: every paid step failing in turn ----------------------------------------------------


def test_flow_6_a_drawing_refused_by_the_safety_filter_keeps_the_picture_before_it(
    producer: ScriptedProducer,
    relighting: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, product_photo(), mm=MM)
    fake_model.draws(new_place.PURPOSE, draws_copy())
    made(producer, fake_model)
    before = picture_of()
    fake_model.respond(new_place.PURPOSE, BlockedBySafetyFilter("content_policy_violation"))

    _, answer = made(producer, fake_model)

    assert "safety filter" in answer and "Library item 2" in answer
    assert recorded(api, session_id, kind=notices.REFUSED_BY_THE_FILTER.name)
    assert picture_of().pk == before.pk
    assert new_place_photo.holds_paste(picture_of())


def test_flow_6_a_finder_that_raises_keeps_the_drawing_and_says_it_is_the_models_copy(
    producer: ScriptedProducer,
    relighting: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, product_photo(), mm=MM)
    fake_model.draws(
        new_place.PURPOSE,
        draws_copy(lambda laid: about_middle(laid, wide=0.7, tall=0.7, turn=25), flat=True),
    )
    fake_model.answer_unscripted(copy_finder.PURPOSE, raises("the finder is down"))

    _, answer = made(producer, fake_model)

    picture = picture_of()
    form = (picture.sent or {})["form"]
    assert form["lined_up"] is False
    # Which product it holds leads the answer: the model's copy, not the photo's own pixels.
    assert answer.index(WHICH_PRODUCT) < answer.index("Starting picture ")
    assert new_place_photo.pasted_fact(2) not in answer
    assert REAL_PRODUCT not in (picture.ruling or {})
    assert not new_place_photo.holds_paste(picture)
    assert fake_model.relights_sent == []
    [(_, text)] = recorded(api, session_id, kind=notices.NEW_PLACE_NOT_LINED_UP.name)
    assert "the finder failed" in text


def test_flow_6_a_person_measure_that_raises_keeps_the_paste_as_drawn_in_size(
    producer: ScriptedProducer,
    relighting: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, product_photo(), mm=MM)
    fake_model.draws(
        new_place.PURPOSE, draws_copy(lambda laid: about_middle(laid, wide=1.3, tall=1.3))
    )
    fake_model.answer_unscripted(body_measure.PURPOSE, raises("the measure is down"))

    _, answer = made(producer, fake_model)

    picture = picture_of()
    form = (picture.sent or {})["form"]
    assert new_place_photo.holds_paste(picture)
    assert answer.index(WHICH_PRODUCT) < answer.index("Starting picture ")
    # A person is there but gave no size: left as drawn, nothing said about its size.
    assert form["warp"] is None and form["sized"] == ""
    assert "true size" not in answer
    [(_, text)] = recorded(api, session_id, kind=notices.PERSON_MEASURE_FAILED.name)
    assert "the measure is down" in text


def test_flow_6_a_relight_that_raises_keeps_the_plain_paste_and_says_so(
    producer: ScriptedProducer,
    relighting: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model = relighting
    in_chat(producer, fake_model, product_page_url, product_photo(), mm=MM)
    fake_model.draws(new_place.PURPOSE, draws_copy())
    fake_model.respond(RELIGHT, RuntimeError("the relight model is down"))

    _, answer = made(producer, fake_model)

    picture = picture_of()
    form = (picture.sent or {})["form"]
    assert new_place_photo.holds_paste(picture)
    holds_the_real_print(picture.file, form)
    assert form["relit"].startswith(paste_relight.NOT_RELIT.split("{why}")[0])
    assert f"In this picture {form['relit']}." in answer
    assert answer.index(new_place_photo.pasted_fact(2, round(form["line_up_error"], 1))) < (
        answer.index("Starting picture ")
    )
    assert recorded(api, session_id, kind=notices.NEW_PLACE_RELIGHT_DROPPED.name)
