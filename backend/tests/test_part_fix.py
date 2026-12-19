"""A whole-picture part repair uses one photo and measures the product's size."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents.scene_agent import part_fix
from chat.models import Session
from gateway.fake import FakeModel
from gateway.types import BlockedBySafetyFilter
from jobs import product_guides, product_look
from jobs.models import Job, Product

from .conftest import handoffs, picture, recorded

PART = "the blue button from library photo #18, which is too thick"
WHAT = "The marks must be the shop's original blue."
SIZE = 0.5


@pytest.fixture(name="shot")
def part_fix_shot(session_id: str) -> tuple[Job, str, str]:
    session = Session.objects.get(pk=session_id)
    job = Job.objects.create(session=session, product=Product.objects.create(session=session))
    drawn = file_store.save("drawn.png", picture(1152, 2048, (180, 130, 80)))
    photo = file_store.save("photo.png", picture(72, 128, (100, 140, 110)))
    return job, drawn, photo


def measurements(fake_model: FakeModel, *sizes: float) -> None:
    fake_model.respond(
        product_look.BOX_PURPOSE,
        *(
            {"box": {"left": 0, "top": 0, "right": width, "bottom": SIZE if width else 0}}
            for width in sizes
        ),
    )


def fix(shot: tuple[Job, str, str]) -> part_fix.PartFix:
    job, drawn, photo = shot
    return part_fix.fix_part(job, drawn, photo=photo, part=PART, what=WHAT, photo_number=18)


@pytest.mark.django_db
@pytest.mark.parametrize("width", [SIZE, 0.6])
def test_whole_fix_uses_two_pictures_and_keeps_a_result_within_the_size_limit(
    fake_model: FakeModel, shot: tuple[Job, str, str], width: float
) -> None:
    measurements(fake_model, SIZE, width)

    result = fix(shot)

    _, drawn, photo = shot
    [request] = handoffs("fix_part_whole")
    assert request["pictures"] == [drawn, photo]
    assert request["prompt"] == part_fix.WHOLE_WORDS.format(part="the blue button")
    assert WHAT not in request["prompt"]
    assert request["quality"] == "high" and request["moderation"] == "low"
    assert fake_model.edits_asked == [("fix_part_whole", "1152x2048")]
    assert result.key and result.reason == "" and result.way == "whole"
    assert result.record["photo"]["number"] == 18
    assert result.record["what"] == WHAT
    assert result.record["size_before"] == {"height": SIZE, "width": SIZE}
    assert result.record["calls"][0]["size"] == {"height": SIZE, "width": width}


@pytest.mark.django_db
@pytest.mark.parametrize("width, height", [(1024, 1536), (1030, 1530)])
def test_whole_fix_requests_the_nearest_supported_size_and_keeps_the_original_dimensions(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    width: int,
    height: int,
) -> None:
    job, _, photo = shot
    original = file_store.save("original.png", picture(width, height, (180, 130, 80)))
    measurements(fake_model, SIZE, SIZE)
    fake_model.draws("fix_part_whole", lambda _: picture(1024, 1536, (100, 140, 110)))

    result = fix((job, original, photo))

    assert fake_model.edits_asked == [("fix_part_whole", "1024x1536")]
    assert product_guides.open_picture(result.key).size == (width, height)
    (attempt,) = result.record["calls"]
    assert result.record["original_size"] == f"{width}x{height}"
    assert attempt["requested_size"] == "1024x1536"
    assert attempt["output_size"] == "1024x1536"
    assert bool(recorded(api, session_id, kind="part_fix_image_rescaled")) is (width != 1024)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("first", "second", "kept", "still_off"),
    [(0.75, 0.59, 1, False), (0.66, 0.8, 0, True), (0.8, 0, 0, True)],
)
def test_an_off_size_result_is_redrawn_once_and_the_closer_is_kept(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    first: float,
    second: float,
    kept: int,
    still_off: bool,
) -> None:
    measurements(fake_model, SIZE, first, second)

    result = fix(shot)

    first_request, second_request = handoffs("fix_part_whole")
    assert second_request["pictures"] == first_request["pictures"]
    assert second_request["prompt"].startswith(part_fix.SIZE_SENTENCE + "\n")
    assert second_request["prompt"].count(part_fix.SIZE_SENTENCE) == 1
    assert result.key == result.record["calls"][kept]["file"]
    assert result.record["kept_try"] == kept
    assert recorded(api, session_id, kind="part_fix_size_redrawn")
    assert bool(recorded(api, session_id, kind="part_fix_size_still_off")) is still_off


@pytest.mark.django_db
@pytest.mark.parametrize("found", [False, True])
def test_a_missing_product_skips_an_edit_before_or_keeps_the_result_after(
    fake_model: FakeModel, shot: tuple[Job, str, str], api: APIClient, session_id: str, found: bool
) -> None:
    measurements(fake_model, *([SIZE, 0] if found else [0]))

    result = fix(shot)

    assert len(handoffs("fix_part_whole")) == int(found)
    if found:
        assert result.key and result.record["calls"][0]["size"] is None
        assert recorded(api, session_id, kind="part_fix_size_unmeasured")
    else:
        assert not result.key and result.reason == "not_found"
        assert result.record["size_before"] is None and result.record["reason"] == "not_found"
        assert recorded(api, session_id, kind="part_fix_not_found")


@pytest.mark.django_db
@pytest.mark.parametrize("on_retry", [False, True])
def test_a_filter_refusal_is_recorded_without_losing_an_earlier_picture(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    on_retry: bool,
) -> None:
    measurements(fake_model, SIZE, 0.8)
    script: list[Any] = [BlockedBySafetyFilter("refused", of_what_was_made=True)]
    if on_retry:
        script.insert(0, {})
    fake_model.respond("fix_part_whole", *script)

    result = fix(shot)

    assert bool(result.key) is on_retry
    assert result.reason == ("" if on_retry else "refused")
    assert result.record["calls"][-1]["refused"] == "output"
    assert recorded(api, session_id, kind="part_fix_refused")


@pytest.mark.parametrize(
    ("part", "expected"),
    [
        ("the top button from photos 4 and 9; the bottom one", "the top button"),
        (
            "the short wide blue arm beside the upper button handle",
            "the short wide blue arm beside the upper",
        ),
        ("the dial, with scratches on the edge", "the dial"),
        ("Photo 18: the blue button", "the blue button"),
        ("Picture 8:", "Picture 8:"),
        ("Picture 8", "Picture 8"),
        ("the strap (image 22) and clasp in library 95", "the strap and clasp"),
    ],
)
def test_only_the_short_part_name_reaches_the_picture_model(part: str, expected: str) -> None:
    assert part_fix.short_part(part) == expected
