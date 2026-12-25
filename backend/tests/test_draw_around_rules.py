"""What the draw-around request says and how its photo is placed."""

import cv2
import pytest
from PIL import Image

from adforge import file_store
from agents.one_agent_pictures import UseShopPhoto
from gateway.fake import FakeModel
from gateway.types import ModelRequestFailed
from jobs import colour_look, draw_around, library, notices
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Job, Product, Scene

from .conftest import MUG_FRONT


@pytest.mark.parametrize(
    ("requested", "width"),
    [(30, 40), (40, 40), (None, 55), (55, 55), (80, 80), (95, 80)],
)
def test_whole_photo_is_centred_at_the_clamped_width(requested: int | None, width: int) -> None:
    left, top, right, bottom = draw_around.laid_box(
        (1600, 800), draw_around.width_share(requested), None
    )
    assert right - left == round(FRAME_WIDTH * width / 100)
    assert bottom - top == pytest.approx((right - left) / 2, abs=1)
    assert abs(left - (FRAME_WIDTH - right)) <= 1
    assert (top + bottom) / 2 == pytest.approx(960, abs=1)


@pytest.mark.parametrize("middle", [None, 0, 34, 100])
@pytest.mark.parametrize(
    ("against", "gaps", "above", "below"),
    [("top", (0, 1337), 0, 70), ("bottom", (1337, 0), 70, 0)],
)
def test_a_photo_laid_against_an_edge_leaves_no_new_picture_past_it(
    against: draw_around.FrameEdge,
    gaps: tuple[int, int],
    above: int,
    below: int,
    middle: int | None,
) -> None:
    box = draw_around.laid_box((1000, 1000), 54, middle, against)

    assert (box[1], FRAME_HEIGHT - box[3]) == gaps
    assert draw_around.new_picture_fact(box) == (
        f"New picture drawn above the laid photo: {above} percent of the frame's height; "
        f"below it: {below} percent."
    )


def test_a_photo_with_no_edge_sits_where_photo_middle_says() -> None:
    box = draw_around.laid_box((1000, 1000), 54, 34)

    assert (box[1], FRAME_HEIGHT - box[3]) == (362, 975)
    assert draw_around.new_picture_fact(box) == (
        "New picture drawn above the laid photo: 19 percent of the frame's height; "
        "below it: 51 percent."
    )


@pytest.mark.parametrize(
    ("against", "where"),
    [
        (None, "in the middle and empty grey around it"),
        ("top", "against the top edge and empty grey beside and below it"),
        ("bottom", "against the bottom edge and empty grey beside and above it"),
    ],
)
def test_the_request_says_where_the_real_photo_sits(
    against: draw_around.FrameEdge | None, where: str
) -> None:
    prompt, _ = draw_around.request("A necklace", "her jumper", against=against)

    assert prompt.startswith(
        f"This picture has a real photo {where}. The photo shows: A necklace. Draw the rest of "
        "the scene in the grey area so the photo becomes her jumper. Match the photo's light"
    )


@pytest.mark.parametrize(
    ("placement", "answer"),
    [
        (draw_around.Placement(1.02, (4, 6)), "stayed in place"),
        (draw_around.Placement(0.72, (16, 2)), "redrew the picture as a wider shot"),
        (None, "could not find the laid picture"),
    ],
)
def test_the_answer_reports_the_observed_placement(
    placement: draw_around.Placement | None, answer: str
) -> None:
    assert answer in draw_around.place_fact(placement, 4)


def test_unchanged_picture_gets_no_additional_references() -> None:
    prompt, references = draw_around.request("A mug beside a book", "more of the table")
    assert draw_around.KEEP_INSIDE in prompt
    assert not references


def test_colour_only_edit_without_a_reference() -> None:
    prompt, references = draw_around.request(
        "A blue mug",
        "more of the table",
        colour=draw_around.ColourChange("mug", "green", "blue", None),
    )
    assert (
        draw_around.COLOUR_INSIDE.format(
            product="mug",
            new="green",
            old="blue",
            unchanged="not the people, not the other colours",
        )
        in prompt
    )
    assert not references


def test_reference_and_portrait_follow_the_canvas_in_prompt_order() -> None:
    prompt, references = draw_around.request(
        "A person's hand holding a blue mug",
        "the person at the table",
        colour=draw_around.ColourChange("mug", "green", "blue", "green.png"),
        portrait="sam.png",
    )
    assert draw_around.COLOUR_REFERENCE in prompt
    assert draw_around.PORTRAIT_NO_FACE.format(nth="third") in prompt
    assert references == ["green.png", "sam.png"]


def test_old_saved_fit_still_parses_without_draw_around_boxes() -> None:
    tool = UseShopPhoto.model_validate(
        {"scene": 1, "library_item": 2, "method": "extend", "continues_above": "Wall"}
    )
    assert tool.method == "extend"
    assert tool.continues_above == "Wall"
    assert tool.around is None
    assert tool.person is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("verdict", ["same", "different", "not_sure", "failed"])
def test_colour_changes_only_when_a_look_confirms_the_difference(
    fake_model: FakeModel, verdict: str
) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="Mug"))
    scene = Scene(job=job, number=1)
    label = library.PictureLabel(
        kind="side", side="front", alone="yes", colour="blue", label="Blue mug."
    )
    photo = library.add_to_library(
        job, file_store.save("blue.png", MUG_FRONT), label, library.PagePhoto(photo=1)
    )
    green = library.add_to_library(
        job,
        file_store.save("green.png", MUG_FRONT + b"\n"),
        label.model_copy(update={"colour": "green"}),
        library.PagePhoto(photo=2),
    )
    if verdict == "failed":
        fake_model.respond(colour_look.PURPOSE, ModelRequestFailed("Look unavailable"))
    else:
        fake_model.respond(colour_look.PURPOSE, {"colour": verdict})

    change = colour_look.change_for(scene, photo, "green")

    if verdict == "different":
        assert change == draw_around.ColourChange("Mug", "green", "blue", green.file)
    else:
        assert change is None
    job.refresh_from_db()
    expected_notice = verdict in ("not_sure", "failed")
    assert bool(notices.warnings_for_ad(job)) is expected_notice


def test_feature_matching_treats_an_empty_match_group_as_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match_was_called = False

    class EmptyMatcher:
        def knnMatch(
            self, source: object, output: object, *, k: int
        ) -> tuple[tuple[object, ...], ...]:
            nonlocal match_was_called
            match_was_called = True
            return ((),)

    monkeypatch.setattr(cv2, "BFMatcher", EmptyMatcher)
    photo = Image.effect_noise((128, 128), 80).convert("RGB")

    assert draw_around.locate(photo, (0, 0, 128, 128), photo) is None
    assert match_was_called


def test_the_customer_face_fallback_distinguishes_the_portrait_from_the_colour_reference() -> None:
    selected = draw_around.ColourChange("Mug", "green", "blue", "green-reference.png")
    prompt, images = draw_around.request(
        "A blue mug",
        "a wider shot",
        colour=selected,
        portrait="sam.png",
        replace_customer=True,
    )
    assert images == ["green-reference.png", "sam.png"]
    assert draw_around.FACE_SWAP_WITH_COLOUR.format(nth="third") in prompt
    assert draw_around.COLOUR_UNCHANGED_FACE in prompt
    assert draw_around.FACE_SWAP_END in prompt
