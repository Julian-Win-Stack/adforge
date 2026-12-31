"""Small-product repairs cut a zoom piece and ask the model to put it back."""

import io
from collections.abc import Sequence

import pytest
from PIL import Image
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.scene_agent import product_redraw
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import product_look
from jobs.models import Job

from .conftest import handoffs, picture, recorded
from .test_part_fix import fix, part_fix_shot  # noqa: F401

ZOOM = "fix_part_zoom"
PUT_BACK = "fix_part_put_back"
BEFORE = {"left": 0.1, "top": 0.1, "right": 0.2, "bottom": 0.2}
AT_LINE = {"left": 0.0, "top": 0.0, "right": 500 / 1152, "bottom": 0.1}
# The product fits under the line normalized to the frame's width, but its width in
# this unusually wide frame is larger than the frame's height. No square can hold it.
NO_SQUARE = {"left": 0.0, "top": 0.2, "right": 0.4, "bottom": 0.7}


def found(fake_model: FakeModel, *boxes: dict[str, float]) -> None:
    fake_model.respond(product_look.BOX_PURPOSE, *({"box": box} for box in boxes))


@pytest.mark.django_db
def test_the_whole_box_has_its_own_receipt_without_invalidating_the_main_part_receipt(
    fake_model: FakeModel, shot: tuple[Job, str, str]
) -> None:
    job, drawn, photo = shot
    larger = {**BEFORE, "right": 0.4}
    found(fake_model, BEFORE, larger)

    main = product_redraw.find(job, drawn, [photo], product_redraw.DRAWN)
    whole = product_redraw.find(job, drawn, [photo], product_redraw.DRAWN, whole=True)

    assert main is not None and main.right == BEFORE["right"]
    assert whole is not None and whole.right == larger["right"]
    assert product_redraw.find(job, drawn, [photo], product_redraw.DRAWN) == main
    assert product_redraw.find(job, drawn, [photo], product_redraw.DRAWN, whole=True) == whole
    first, second = ModelCall.objects.filter(purpose=product_look.BOX_PURPOSE).order_by("id")
    assert first.handoff == {"picture": drawn, "searching": product_redraw.DRAWN}
    assert second.handoff["whole"] is True


@pytest.mark.django_db
def test_zoom_sends_two_images_to_each_step_and_keeps_step_b(
    fake_model: FakeModel, shot: tuple[Job, str, str]
) -> None:
    from agents.scene_agent import part_fix_zoom

    _, drawn, photo = shot
    found(fake_model, BEFORE, BEFORE)
    fake_model.draws(ZOOM, lambda _: picture(1024, 1024, (30, 50, 70)))
    step_b = picture(1152, 2048, (190, 100, 150))

    def put_back(images: Sequence[bytes]) -> bytes:
        marked = Image.open(io.BytesIO(images[0]))
        assert marked.getpixel((9, 143)) == (255, 0, 0)
        assert marked.getpixel((16, 150)) == (180, 130, 80)
        return step_b

    fake_model.draws(PUT_BACK, put_back)
    result = fix(shot)

    [zoom] = handoffs(ZOOM)
    [back] = handoffs(PUT_BACK)
    [cut, ref] = zoom["pictures"]
    assert ref == photo
    assert Image.open(io.BytesIO(file_store.read(cut))).size == (1024, 1024)
    assert back["pictures"][0] != drawn and len(back["pictures"]) == 2
    assert zoom["prompt"] == part_fix_zoom.ZOOM_WORDS.format(part="the blue button")
    assert back["prompt"] == part_fix_zoom.PUT_BACK_WORDS
    assert zoom["moderation"] == back["moderation"] == "low"
    assert fake_model.edits_asked == [(ZOOM, "1024x1024"), (PUT_BACK, "1152x2048")]
    assert result.way == "zoom" and file_store.read(result.key) == step_b
    assert result.record["way_reason"] == "under_zoom_line"


@pytest.mark.django_db
@pytest.mark.parametrize("impossible", [False, True])
def test_the_whole_way_runs_at_the_line_or_when_no_square_can_hold_the_product(
    fake_model: FakeModel, shot: tuple[Job, str, str], impossible: bool
) -> None:
    job, drawn, photo = shot
    if impossible:
        drawn = file_store.save("wide.png", picture(2048, 512, (180, 130, 80)))
    box = NO_SQUARE if impossible else AT_LINE
    found(fake_model, box, box)

    result = fix((job, drawn, photo))

    assert result.way == "whole" and result.key
    assert result.record["way_reason"] == ("no_square" if impossible else "at_or_over_zoom_line")
    assert len(handoffs("fix_part_whole")) == 1 and not handoffs(ZOOM)


@pytest.mark.django_db
@pytest.mark.parametrize("all_refuse", [False, True])
def test_a_refused_zoom_step_tries_azure_once_then_openai_before_the_whole_way(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    settings: Settings,
    all_refuse: bool,
) -> None:
    settings.AZURE_PICTURES_KEY = "azure-test"
    found(fake_model, BEFORE, BEFORE)
    # Both Azure models refuse the put-back, then OpenAI does once or all three times.
    refusal = BlockedBySafetyFilter("refused")
    fake_model.respond(PUT_BACK, *([refusal] * (5 if all_refuse else 3)))

    result = fix(shot)

    assert result.key
    assert result.way == ("whole" if all_refuse else "zoom")
    assert fake_model.pictures_drawn_on == (
        ["azure"] * 3 + (["openai"] * 3 + ["azure"] if all_refuse else ["openai"] * 2)
    )
    assert ["low" if "moderation" in request else None for request in handoffs(PUT_BACK)] == (
        [None, None, "low", "low", "low"] if all_refuse else [None, None, "low", "low"]
    )
    assert bool(recorded(api, session_id, kind="part_fix_zoom_to_whole")) is all_refuse
    attempt = result.record["calls"][0]
    assert attempt["steps"][ZOOM]["drawn_on"] == "azure"
    assert attempt["steps"][PUT_BACK]["drawn_on"] == (None if all_refuse else "openai")
    assert len(attempt["steps"][PUT_BACK]["refused"]) == (3 if all_refuse else 1)


@pytest.mark.django_db
def test_missing_azure_keeps_the_existing_picture_after_three_safety_refusals(
    fake_model: FakeModel, shot: tuple[Job, str, str], settings: Settings
) -> None:
    settings.AZURE_PICTURES_KEY = ""
    found(fake_model, BEFORE)
    fake_model.respond(ZOOM, *([BlockedBySafetyFilter("refused")] * 3))

    result = fix(shot)

    assert result.reason == "refused" and not result.key
    assert len(handoffs(ZOOM)) == 3 and not handoffs(PUT_BACK)
    assert not handoffs("fix_part_whole")


@pytest.mark.django_db
def test_size_net_measures_and_repeats_zoom_after_step_b(
    fake_model: FakeModel, shot: tuple[Job, str, str]
) -> None:
    found(fake_model, BEFORE, {**BEFORE, "right": 0.27}, BEFORE)

    result = fix(shot)

    assert result.way == "zoom"
    assert result.record["kept_try"] == 1
    assert fake_model.edits_asked == [
        (ZOOM, "1024x1024"),
        (PUT_BACK, "1152x2048"),
        (ZOOM, "1024x1024"),
        (PUT_BACK, "1152x2048"),
    ]
