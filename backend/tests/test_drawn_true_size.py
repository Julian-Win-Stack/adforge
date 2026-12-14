"""A product the picture model drew next to a person comes out too big (a 20 mm pendant the
size of a hand): code measures the person as drawn and, when the product is too big, resizes
the picture smoothly around it (spec #1640 part 5.8). Through the chat, the drawing and the
person measure faked."""

import io
from collections.abc import Callable
from typing import Any

import numpy
import PIL.Image
import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents import product_shots
from agents.scene_agent.draw_starting_picture import DRAW_PURPOSE
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import body_measure, drawn_size, notices, product_look, true_size
from jobs.body_measure import Measured
from jobs.models import ProducedItem, Product

from .conftest import LOOK_WRITTEN, HeldSteps, recorded
from .test_draw_product_shots import drawn, shots, six_scenes, touched  # noqa: F401
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_end_pictures import end_picture
from .test_scene_pictures import END_PICTURE_PASSES, PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

BROLL = 2
# The drawn picture: a plain grey frame with a dark disc, the product, 60 px across.
WIDTH, HEIGHT = 576, 1024
RADIUS = 30
GREY, DARK = 180, 40
MIDDLE = (288, 512)
NEAR_BORDER = (40, 512)
# The product's longest side, millimetres: 40 mm is not tiny, so no tiny-product step runs.
MM = 40
# Pixels per centimetre that make the 60 px disc twice its true size, about it, and half it.
TWICE = 7.5
ABOUT = 15.0
HALF = 30.0


def disc_at(centre: tuple[int, int]) -> Callable[[Any], bytes]:
    def drawing(_pictures: Any) -> bytes:
        ys, xs = numpy.mgrid[0:HEIGHT, 0:WIDTH]
        inside = (xs - centre[0]) ** 2 + (ys - centre[1]) ** 2 <= RADIUS**2
        pixels = numpy.where(inside, DARK, GREY).astype(numpy.uint8)
        made = io.BytesIO()
        PIL.Image.fromarray(numpy.stack([pixels] * 3, axis=-1), "RGB").save(made, format="PNG")
        return made.getvalue()

    return drawing


def box_at(centre: tuple[int, int]) -> dict[str, int]:
    """The disc's box in thousandths of the picture."""
    x, y = centre
    return {
        "left": round((x - RADIUS) / WIDTH * 1000),
        "top": round((y - RADIUS) / HEIGHT * 1000),
        "right": round((x + RADIUS) / WIDTH * 1000),
        "bottom": round((y + RADIUS) / HEIGHT * 1000),
    }


def wearer(per_cm: float, centre: tuple[int, int] = MIDDLE, **changes: Any) -> dict[str, Any]:
    """The measure's answer: an adult whose neck (10 cm) gives `per_cm`, wearing the product
    in its box at `centre`."""
    neck = round(10 * per_cm / WIDTH * 1000)
    return {
        "person": "adult",
        "product_on": "neck",
        "product_box": box_at(centre),
        "longest_side_readable": True,
        "readable_why": "the pendant lies flat to the camera",
        "pupils": None,
        "neck": {"first": {"x": 100, "y": 300}, "second": {"x": 100 + neck, "y": 300}},
        "knuckles": None,
        "fingertip": None,
        "face": None,
        **changes,
    }


@pytest.fixture
def sized(fake_model: FakeModel) -> None:
    """A product of known size, drawn as a disc in the middle of the picture."""
    Product.objects.update(longest_side_mm=MM)
    # The look line's writer reads the same size, when it writes the look during the work.
    fake_model.answer_unscripted(
        product_look.PURPOSE, lambda _: {**LOOK_WRITTEN, "longest_side_mm": MM}
    )
    fake_model.draws(DRAW_PURPOSE, disc_at(MIDDLE))
    fake_model.draws("make_end_picture", disc_at(MIDDLE))
    fake_model.draws("draw_product_shot", disc_at(MIDDLE))
    fake_model.draws("draw_product_shot_add", disc_at(MIDDLE))


def drawn_start(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, *measures: Any
) -> ProducedItem:
    fake_model.respond(body_measure.PURPOSE, *measures)
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    calling(fake_model, say, draw(BROLL))
    run(fake_model, steps)
    return ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)


def first_drawn() -> str:
    [drawn_call] = ModelCall.objects.filter(purpose=DRAW_PURPOSE)
    assert isinstance(drawn_call.output, dict)
    return str(drawn_call.output["file"])


def dark_pixels(key: str) -> int:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        grey = numpy.asarray(picture.convert("L"))
    return int((grey < (GREY + DARK) / 2).sum())


def body_size(picture: ProducedItem) -> dict[str, Any] | None:
    return ((picture.sent or {}).get("form") or {}).get("body_size")


def answer(fake_model: FakeModel) -> str:
    return recent_results(fake_model)[-1].text


def says(line: str, *numbers: float) -> Callable[[str], bool]:
    """Whether an answer holds `line` (made with `numbers` in it) once each number is left
    out: the numbers are checked from the record, the words come from the code."""

    def held(said: str) -> bool:
        parts = [line]
        for number in numbers:
            parts = [piece for part in parts for piece in part.split(f"{number:.2f}")]
        return all(part in said for part in parts if part)

    return held


BESIDE = true_size.beside_person(rough=False)


def measures() -> int:
    return ModelCall.objects.filter(purpose=body_measure.PURPOSE).count()


@pytest.mark.usefixtures("scene_agent_ready", "sized")
def test_a_product_drawn_twice_too_big_next_to_a_person_is_shrunk_and_the_answer_says_so(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    picture = drawn_start(fake_model, say, steps, wearer(TWICE))

    assert picture.file != first_drawn()
    assert picture.file.endswith(".png") and "body-sized" in picture.file
    # Shrunk as far as a clean resize goes (0.6 of its size): about 0.36 of its area.
    assert 0.3 < dark_pixels(picture.file) / dark_pixels(first_drawn()) < 0.42
    # Drawn 2.00 times its true size; 1.20 times it is still left after the clamped resize.
    line = f"In this picture {true_size.resized_line(2.0, 0.5 / true_size.WARP_LEAST, BESIDE)}."
    assert "2.00" in line and "1.20" in line
    assert line in answer(fake_model)
    record = body_size(picture)
    assert record is not None
    assert set(record) == {"measure", "product_px", "true_px", "s_asked", "s_done", "warp"}
    assert record["measure"]["picked"] == "median"
    assert record["product_px"] == pytest.approx(60, abs=1.5)
    assert record["true_px"] == pytest.approx(30, abs=1)
    assert record["s_asked"] == pytest.approx(0.5, abs=0.02)
    assert record["s_done"] == 0.6
    assert record["warp"][2] == 0.6
    [asked] = [r for r in fake_model.asked if r.purpose == body_measure.PURPOSE]
    assert [image.key for image in asked.images] == [first_drawn()]


@pytest.mark.usefixtures("scene_agent_ready", "sized")
def test_a_product_about_its_real_size_is_left_and_the_answer_says_so(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    picture = drawn_start(fake_model, say, steps, wearer(ABOUT))

    assert picture.file == first_drawn()
    assert f"In this picture {true_size.ABOUT_RIGHT}." in answer(fake_model)
    record = body_size(picture)
    assert record is not None and record["s_done"] == 1.0 and "warp" not in record


@pytest.mark.usefixtures("scene_agent_ready", "sized")
def test_a_product_drawn_too_small_is_left_and_nothing_is_said(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    picture = drawn_start(fake_model, say, steps, wearer(HALF))

    assert picture.file == first_drawn()
    assert "In this picture" not in answer(fake_model)
    record = body_size(picture)
    assert record is not None
    assert record["why_not"] == drawn_size.ONLY_SHRUNK
    assert record["s_done"] == 1.0


@pytest.mark.usefixtures("scene_agent_ready", "sized")
def test_a_person_who_cant_give_a_size_leaves_the_picture_and_says_nothing(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    side_on = wearer(TWICE, longest_side_readable=False, readable_why="it is side-on")

    picture = drawn_start(fake_model, say, steps, side_on)

    assert picture.file == first_drawn()
    assert "In this picture" not in answer(fake_model)
    record = body_size(picture)
    assert record is not None
    assert record["measure"] == body_measure.unreadable(Measured.model_validate(side_on))
    assert "true_px" not in record


@pytest.mark.usefixtures("scene_agent_ready", "sized")
@pytest.mark.parametrize("why", ["no-person", "no-box", "failed"])
def test_no_person_no_product_box_or_a_failed_measure_does_nothing_and_records_nothing(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
    why: str,
) -> None:
    outcome: Any = {
        "no-person": {**wearer(TWICE), "person": "none", "product_on": "none"},
        "no-box": wearer(TWICE, product_box=None),
        "failed": RuntimeError("the provider broke"),
    }[why]

    picture = drawn_start(fake_model, say, steps, outcome)

    assert picture.file == first_drawn()
    assert body_size(picture) is None
    assert "In this picture" not in answer(fake_model)
    failed = recorded(api, session_id, kind=notices.PERSON_MEASURE_FAILED.name)
    assert len(failed) == (1 if why == "failed" else 0)


@pytest.mark.usefixtures("scene_agent_ready", "sized")
def test_no_clean_resize_keeps_the_picture_and_says_why(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.draws(DRAW_PURPOSE, disc_at(NEAR_BORDER))

    picture = drawn_start(fake_model, say, steps, wearer(TWICE, NEAR_BORDER))

    assert picture.file == first_drawn()
    record = body_size(picture)
    assert record is not None and "border" in record["why_not"] and record["s_done"] == 1.0
    drawn_times = record["product_px"] / record["true_px"]
    assert drawn_times == pytest.approx(2.0, abs=0.05)
    line = true_size.cannot_line(drawn_times, record["why_not"], BESIDE)
    assert says(f"In this picture {line}.", drawn_times)(answer(fake_model))


@pytest.mark.usefixtures("scene_agent_ready", "sized")
def test_an_unknown_size_is_never_measured(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    Product.objects.update(longest_side_mm=None)
    fake_model.answer_unscripted(product_look.PURPOSE, lambda _: LOOK_WRITTEN)

    picture = drawn_start(fake_model, say, steps)

    assert measures() == 0
    assert picture.file == first_drawn()
    assert body_size(picture) is None


@pytest.mark.usefixtures("scene_agent_ready", "sized")
def test_an_edit_and_an_end_picture_are_never_measured(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn_start(fake_model, say, steps, wearer(ABOUT))
    assert measures() == 1

    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    edit = {"scene": BROLL, "change": "Warmer light.", "keep": ["The pendant"]}
    calling(fake_model, say, ("edit_scene_picture", edit))
    run(fake_model, steps)
    fake_model.respond("check_scene_picture", END_PICTURE_PASSES)
    calling(fake_model, say, end_picture(scene=BROLL))
    run(fake_model, steps)

    assert measures() == 1
    edited = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest("pk")
    assert (edited.sent or {}).get("edited_from") is not None
    assert body_size(edited) is None
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.END_PICTURE).exists()


@pytest.mark.usefixtures("six_scenes", "sized")
def test_a_product_shot_drawn_too_big_next_to_a_person_is_shrunk(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond(body_measure.PURPOSE, wearer(TWICE))

    drawn(fake_model, say, steps, touched("A hand holds the mug by its handle."))

    picture = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    [shot_call] = ModelCall.objects.filter(purpose="draw_product_shot")
    [added] = ModelCall.objects.filter(purpose=product_shots.ADD_PURPOSE)
    assert isinstance(shot_call.output, dict) and isinstance(added.output, dict)
    assert picture.file not in (shot_call.output["file"], added.output["file"])
    # Sized after the add call: the kept request holds both calls' words.
    assert product_shots.THEN_EDITED in picture.text
    record = body_size(picture)
    assert record is not None and record["s_done"] == 0.6
    line = f"In this picture {true_size.resized_line(2.0, 0.5 / true_size.WARP_LEAST, BESIDE)}."
    assert line in (picture.sent or {})["code_changes"]
    assert (picture.sent or {})["form"]["wide"]["index"] == 0


def thumbnail(per_cm: float) -> dict[str, Any]:
    """Two points one thumbnail (1.4 cm) apart at `per_cm`."""
    across = round(1.4 * per_cm / WIDTH * 1000)
    return {"first": {"x": 100, "y": 300}, "second": {"x": 100 + across, "y": 300}}


@pytest.mark.usefixtures("scene_agent_ready", "sized")
def test_a_size_measured_by_a_thumbnail_alone_says_so(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    by_thumbnail = wearer(TWICE, neck=None, thumbnail=thumbnail(TWICE))

    picture = drawn_start(fake_model, say, steps, by_thumbnail)

    assert picture.file != first_drawn()
    record = body_size(picture)
    assert record is not None and record["measure"]["picked"] == "thumbnail"
    rough = true_size.beside_person(rough=True)
    drawn_times = 1 / record["s_asked"]
    left = record["s_asked"] / record["s_done"]
    line = f"In this picture {true_size.resized_line(drawn_times, left, rough)}."
    assert says(line, drawn_times, 1 / left)(answer(fake_model))


@pytest.mark.usefixtures("scene_agent_ready", "sized")
@pytest.mark.parametrize("why", ["no-part", "parts-disagree", "box-under-2-px"])
def test_a_measure_that_gives_no_scale_leaves_the_picture_and_says_nothing(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, why: str
) -> None:
    outcome = {
        "no-part": wearer(TWICE, neck=None),
        "parts-disagree": wearer(
            TWICE,
            knuckles={"first": {"x": 100, "y": 600}, "second": {"x": 300, "y": 600}},
        ),
        "box-under-2-px": wearer(
            TWICE, product_box={"left": 500, "top": 500, "right": 501, "bottom": 501}
        ),
    }[why]

    picture = drawn_start(fake_model, say, steps, outcome)

    assert picture.file == first_drawn()
    assert "In this picture" not in answer(fake_model)
    record = body_size(picture)
    if why == "box-under-2-px":
        assert record is None
    else:
        assert record is not None and "true_px" not in record
        assert (
            record["measure"]
            == {
                "no-part": body_measure.NO_PART,
                "parts-disagree": body_measure.DISAGREE,
            }[why]
        )
