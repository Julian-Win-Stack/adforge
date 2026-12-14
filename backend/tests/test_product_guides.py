"""Enlarged real-product guides (#1625): for a tiny product, code finds the main part in each
real photo once per product, cuts up to two enlarged guides and sends them, each with its own
numbered line, after the other pictures of every drawing that sends a real photo as the
product. Outside calls faked."""

import io
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import PIL.Image
import pytest
from django.db import connection
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents import product_shots
from chat.models import Session
from gateway.fake import FakeModel, turn
from jobs import product_guides, product_look
from jobs.library import OwnerPhoto, PictureLabel, add_to_library
from jobs.models import Job, ProducedItem, Product

from .conftest import (
    LOOK_WRITTEN,
    HeldSteps,
    ScriptedProducer,
    handoffs,
    photo,
    recorded,
    results_of,
)
from .library_photos import label, page_photo
from .test_draw_product_shots import drawn, touched
from .test_draw_product_shots import six_scenes as six_scenes
from .test_one_agent_scene_pictures import draw as draw_scene
from .test_one_agent_scene_pictures import saved_plan as saved_plan
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

FIND = product_guides.PURPOSE
NO_LOGO = {"shown": False, "description": "", "image": 0, "box": []}
NOT_FOUND = {"box": {"left": 0, "top": 0, "right": 0, "bottom": 0}}
SHAPE = product_guides.SHAPE_LINE
COLOUR = product_guides.SHAPE_LINE + product_guides.COLOUR_NOTE

# The saved plan's photos: photo 1 (the true-colour photo, sent as the product) is 400x300,
# photo 2 is 1600x1200.
SIZES = {1: (400, 300), 2: (1600, 1200)}


def box_of(number: int, pixels: int) -> dict[str, Any]:
    """A box whose longer side holds `pixels` of photo `number`, in its middle."""
    width, height = SIZES[number]
    share = pixels / width
    return {"box": {"left": 0.5 - share / 2, "top": 0.48, "right": 0.5 + share / 2, "bottom": 0.5}}


def finding(found: Mapping[int, dict[str, Any] | Exception]) -> Callable[[Any], dict[str, Any]]:
    def answer(request: Any) -> dict[str, Any]:
        outcome = found.get(request.handoff.photo, NOT_FOUND)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return answer


def sized(fake_model: FakeModel, mm: float | None) -> None:
    """The look line's writer reads the main part's longest side as `mm`."""
    fake_model.answer_unscripted(
        product_look.PURPOSE, lambda _: {**LOOK_WRITTEN, "longest_side_mm": mm}
    )


@pytest.fixture
def tiny(saved_plan: None, fake_model: FakeModel) -> Product:
    sized(fake_model, 9)
    product = Product.objects.get()
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("describe_product_logo", lambda _: NO_LOGO)
    return product


def drawn_scene(producer: ScriptedProducer, scene: int = 1, **details: Any) -> dict[str, Any]:
    producer.told("Draw the starting picture.", draw_scene(scene, **details), "Started.")
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    producer.steps.run_next()
    return handoffs("draw_scene_picture")[-1]


def sent_files(scene: int = 1) -> list[str]:
    picture = ProducedItem.objects.filter(kind="starting_picture", scene__number=scene).last()
    assert picture is not None and picture.sent is not None
    return [each["file"] for each in picture.sent["photos"]]


def size_of(key: str) -> tuple[int, int]:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return picture.size


def guide_lines(prompt: str) -> list[str]:
    return [line for line in prompt.splitlines() if SHAPE in line]


def test_a_tiny_product_gets_two_guides_sent_last_with_numbered_lines(
    tiny: Product, fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    fake_model.answer_unscripted(FIND, finding({2: box_of(2, 300), 1: box_of(1, 100)}))
    draw = drawn_scene(producer)
    made = product_guides.of_job(Job.objects.get())
    assert [(guide.photo, guide.part_pixels, guide.true_colour) for guide in made] == [
        (2, 300, False),
        (1, 100, True),
    ]
    assert all(size_of(guide.file) == (1024, 1024) for guide in made)
    others = sent_files()
    assert draw["pictures"] == [*others, made[0].file, made[1].file]
    count = len(draw["pictures"])
    assert guide_lines(draw["prompt"]) == [
        f"Image {count - 1}: {SHAPE}",
        f"Image {count}: {COLOUR}",
    ]
    assert len(handoffs(FIND)) == 2


def test_a_second_drawing_and_a_second_ad_of_the_product_make_no_new_find_calls(
    tiny: Product, fake_model: FakeModel, producer: ScriptedProducer, session_id: str
) -> None:
    fake_model.answer_unscripted(FIND, finding({2: box_of(2, 300), 1: box_of(1, 100)}))
    drawn_scene(producer)
    first = product_guides.of_job(Job.objects.get())
    second_drawing = drawn_scene(producer, 2)
    assert second_drawing["pictures"][-2:] == [guide.file for guide in first]

    second_ad = Job.start(Session.objects.get(pk=session_id))
    assert product_guides.of_job(second_ad) == first
    assert len(handoffs(FIND)) == 2


@pytest.mark.parametrize("found", [{2: box_of(2, 59), 1: box_of(1, 40)}, {}])
def test_no_usable_photo_makes_no_guide_one_notice_and_the_drawing_of_main(
    found: dict[int, dict[str, Any]],
    tiny: Product,
    fake_model: FakeModel,
    producer: ScriptedProducer,
    api: APIClient,
) -> None:
    fake_model.answer_unscripted(FIND, finding(found))
    draw = drawn_scene(producer)
    drawn_scene(producer, 2)

    assert product_guides.of_job(Job.objects.get()) == []
    assert draw["pictures"] == sent_files()
    assert guide_lines(draw["prompt"]) == []
    notes = [
        text
        for _, text in recorded(api, producer.session_id)
        if "No enlarged guide of the tiny product" in text
    ]
    assert len(notes) == 1
    if found:
        assert "photo 2: 59 px" in notes[0] and "photo 1: 40 px" in notes[0]


@pytest.mark.parametrize("mm", [30, None])
def test_a_product_not_tiny_or_of_unknown_size_makes_no_find_call(
    mm: float | None, tiny: Product, fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    sized(fake_model, mm)
    draw = drawn_scene(producer)

    assert handoffs(FIND) == []
    assert draw["pictures"] == sent_files()
    assert guide_lines(draw["prompt"]) == []


def test_an_edit_sends_the_picture_first_and_the_guides_last(
    tiny: Product, fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    fake_model.answer_unscripted(FIND, finding({2: box_of(2, 300), 1: box_of(1, 100)}))
    drawn_scene(producer)
    change = {"scene": 1, "change": "Lower the mug slightly.", "keep": ["the light"]}
    producer.told("Adjust it.", ("edit_scene_picture", change), "Started.")
    assert results_of("edit_scene_picture")[-1].startswith("Started")
    producer.steps.run_next()

    original = ProducedItem.objects.filter(kind="starting_picture").order_by("version").first()
    assert original is not None
    edit = handoffs("draw_scene_picture")[-1]
    made = product_guides.of_job(Job.objects.get())
    assert edit["pictures"][0] == original.file
    assert edit["pictures"][-2:] == [guide.file for guide in made]
    count = len(edit["pictures"])
    assert guide_lines(edit["prompt"]) == [
        f"Image {count - 1}: {SHAPE}",
        f"Image {count}: {COLOUR}",
    ]


def test_a_request_that_would_pass_16_pictures_leaves_guides_out_first(
    tiny: Product, fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    fake_model.answer_unscripted(FIND, finding({2: box_of(2, 300), 1: box_of(1, 100)}))
    job = Job.objects.get()
    pouring = label("in-use", "none", "green", "The mug at a pouring angle.")
    picks = [{"library_item": 1, "take": "Match the glaze."}] + [
        {"library_item": page_photo(job, pouring), "take": "Use this angle."} for _ in range(14)
    ]
    full = drawn_scene(producer, picks=picks)
    assert full["pictures"] == sent_files()
    assert len(full["pictures"]) == 16 and guide_lines(full["prompt"]) == []

    fewer = drawn_scene(producer, 2, picks=picks[:14])
    made = product_guides.of_job(job)
    assert len(fewer["pictures"]) == 16
    assert fewer["pictures"][-1] == made[0].file
    assert guide_lines(fewer["prompt"]) == [f"Image 16: {SHAPE}"]


def test_a_failed_find_leaves_that_photo_out_and_a_failure_leaves_the_drawing_as_on_main(
    tiny: Product,
    fake_model: FakeModel,
    producer: ScriptedProducer,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
) -> None:
    fake_model.answer_unscripted(
        FIND, finding({2: OutsideServiceDown("vision is down"), 1: box_of(1, 100)})
    )
    draw = drawn_scene(producer)
    [guide] = product_guides.of_job(Job.objects.get())
    assert (guide.photo, guide.true_colour) == (1, True)
    assert draw["pictures"][-1] == guide.file
    assert any(
        "main part in photo 2 failed" in text for _, text in recorded(api, producer.session_id)
    )

    Product.objects.update(product_guides={})

    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("the file store is down")

    monkeypatch.setattr(product_guides, "_cut", broken)
    again = drawn_scene(producer, 2)
    assert again["pictures"] == sent_files(2)
    assert guide_lines(again["prompt"]) == []
    assert any("the file store is down" in text for _, text in recorded(api, producer.session_id))


def test_an_outage_on_every_photo_saves_nothing_and_the_next_drawing_tries_again(
    tiny: Product, fake_model: FakeModel, producer: ScriptedProducer, api: APIClient
) -> None:
    down = OutsideServiceDown("vision is down")
    fake_model.answer_unscripted(FIND, finding({1: down, 2: down}))
    first = drawn_scene(producer)
    assert first["pictures"] == sent_files()
    assert Product.objects.get().product_guides == {}
    texts = [text for _, text in recorded(api, producer.session_id)]
    assert not any("No enlarged guide of the tiny product was made: its main" in t for t in texts)

    fake_model.answer_unscripted(FIND, finding({2: box_of(2, 300), 1: box_of(1, 100)}))
    second = drawn_scene(producer, 2)
    assert len(guide_lines(second["prompt"])) == 2


def test_a_box_not_given_in_shares_of_the_photo_counts_as_not_found(
    tiny: Product, fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    in_pixels = {"box": {"left": 190, "top": 140, "right": 210, "bottom": 160}}
    fake_model.answer_unscripted(FIND, finding({2: in_pixels, 1: box_of(1, 100)}))
    drawn_scene(producer)
    assert [guide.photo for guide in product_guides.of_job(Job.objects.get())] == [1]


def test_two_drawings_at_once_make_the_guides_once(tiny: Product, fake_model: FakeModel) -> None:
    def slow(request: Any) -> dict[str, Any]:
        time.sleep(0.3)
        return finding({2: box_of(2, 300), 1: box_of(1, 100)})(request)

    fake_model.answer_unscripted(FIND, slow)
    Product.objects.update(longest_side_mm=9)
    job = Job.objects.get()

    def guides_of() -> list[product_guides.Guide]:
        try:
            return product_guides.of_job(Job.objects.get(pk=job.pk))
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: guides_of(), range(2))
    assert first == second and len(first) == 2
    assert len(handoffs(FIND)) == 2


def test_a_new_photo_from_the_owner_makes_the_guides_again(
    tiny: Product, fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    fake_model.answer_unscripted(FIND, finding({2: box_of(2, 300), 1: box_of(1, 100)}))
    drawn_scene(producer)
    job = Job.objects.get()
    file = file_store.save("owner-close.png", photo(9, 1600, 1200))
    job.product.photos.create(position=3, file=file)
    close = PictureLabel(kind="side", side="front", alone="yes", colour="green", label="Close.")
    number = add_to_library(job, file, close, OwnerPhoto(original=file)).number

    fake_model.answer_unscripted(
        FIND, finding({2: box_of(2, 300), 1: box_of(1, 100), number: box_of(2, 400)})
    )
    draw = drawn_scene(producer, 2)
    made = product_guides.of_job(Job.objects.get())
    assert {request["photo"] for request in handoffs(FIND)} == {1, 2, number}
    assert [guide.photo for guide in made] == [number, 1]
    assert draw["pictures"][-2:] == [guide.file for guide in made]


@pytest.mark.usefixtures("six_scenes")
def test_a_product_shots_bare_call_carries_the_guides_last_and_its_add_call_none(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    sized(fake_model, 9)
    fake_model.answer_unscripted(FIND, finding({2: box_of(2, 300), 1: box_of(1, 100)}))
    hand = "A hand holds the mug by its handle."
    drawn(fake_model, say, steps, touched(hand, hand))

    made = product_guides.of_job(Job.objects.get())
    files = [guide.file for guide in made]
    adds = handoffs(product_shots.ADD_PURPOSE)
    assert len(adds) == 2
    for add in adds:
        assert set(files).isdisjoint(add["pictures"])
        assert SHAPE not in add["prompt"]
    for index, request in enumerate(handoffs(product_shots.SHOT_PURPOSE)):
        # A later shot sends the first shot's final picture after the guides (part 16.7).
        count = len(request["pictures"]) - (1 if index else 0)
        assert request["pictures"][count - 2 : count] == files
        assert guide_lines(request["prompt"]) == [
            f"Image {count - 1}: {SHAPE}",
            f"Image {count}: {COLOUR}",
        ]


def test_the_guide_is_a_square_four_times_the_part_kept_inside_the_photo() -> None:
    box = product_look.Box(left=0.9, top=0.0, right=1.0, bottom=0.05)
    assert product_guides.square((1000, 800), box) == (600, 0, 400)
    assert product_guides.square((200, 100), box) == (120, 0, 80)
