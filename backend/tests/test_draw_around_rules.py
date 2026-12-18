"""What the draw-around request says and how its photo is placed."""

import pytest

from adforge import file_store
from agents.one_agent_pictures import UseShopPhoto
from gateway.fake import FakeModel
from gateway.types import ModelRequestFailed
from jobs import colour_look, draw_around, library, notices
from jobs.assembly import FRAME_WIDTH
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
    assert "Change nothing inside the photo" in prompt
    assert "Keep every mark, logo and letter on the product exactly as in the photo." in prompt
    assert not references


def test_colour_only_edit_without_a_reference() -> None:
    prompt, references = draw_around.request(
        "A blue mug",
        "more of the table",
        colour=draw_around.ColourChange("mug", "green", "blue", None),
    )
    assert "the mug is green instead of blue. Change only that colour." in prompt
    assert not references


def test_reference_and_portrait_follow_the_canvas_in_prompt_order() -> None:
    prompt, references = draw_around.request(
        "A person's hand holding a blue mug",
        "the person at the table",
        colour=draw_around.ColourChange("mug", "green", "blue", "green.png"),
        portrait="sam.png",
    )
    assert "The second picture shows the same product in that colour" in prompt
    assert "The third picture is a portrait of this same person" in prompt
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
