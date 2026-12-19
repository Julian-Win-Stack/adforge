"""Small-product repairs cut a zoom piece and ask the model to put it back."""

import io
from collections.abc import Sequence

import pytest
from PIL import Image
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.scene_agent import product_redraw
from gateway import gateway
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, RefusedForMoney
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
@pytest.mark.parametrize("both_refuse", [False, True])
def test_each_refused_zoom_step_attempts_openai_then_azure_before_the_whole_way(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    settings: Settings,
    both_refuse: bool,
) -> None:
    settings.AZURE_PICTURES_KEY = "azure-test"
    settings.AZURE_PICTURES_PER_MINUTE = 100_000
    found(fake_model, BEFORE, BEFORE)
    refusal = BlockedBySafetyFilter("refused")
    fake_model.respond(PUT_BACK, *([refusal] * (6 if both_refuse else 3)))

    result = fix(shot)

    assert result.key
    assert result.way == ("whole" if both_refuse else "zoom")
    assert fake_model.pictures_drawn_on == (
        ["openai"] * 4 + ["azure"] * (3 if both_refuse else 1) + (["openai"] if both_refuse else [])
    )
    requests = handoffs(PUT_BACK)
    assert all(request["moderation"] == "low" for request in requests[:3])
    assert all("moderation" not in request for request in requests[3:])
    assert recorded(api, session_id, kind="part_fix_zoom_to_azure")
    assert bool(recorded(api, session_id, kind="part_fix_zoom_to_whole")) is both_refuse
    attempt = result.record["calls"][0]
    assert attempt["steps"][ZOOM]["drawn_on"] == "openai"
    assert attempt["steps"][PUT_BACK]["drawn_on"] == (None if both_refuse else "azure")
    assert len(attempt["steps"][PUT_BACK]["refused"]) == (6 if both_refuse else 3)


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
@pytest.mark.parametrize("already_on_azure", [False, True])
def test_a_credit_refusal_keeps_the_zoom_and_later_edits_on_azure(
    fake_model: FakeModel,
    shot: tuple[Job, str, str],
    api: APIClient,
    session_id: str,
    settings: Settings,
    already_on_azure: bool,
) -> None:
    settings.AZURE_PICTURES_KEY = "azure-test"
    settings.AZURE_PICTURES_PER_MINUTE = 100_000
    found(fake_model, BEFORE, BEFORE)
    money = RefusedForMoney("insufficient quota")
    if already_on_azure:
        fake_model.respond("draw_person", money)
        gateway.draw_picture(job=shot[0], purpose="draw_person", prompt="A portrait.")
        fake_model.pictures_drawn_on.clear()
    else:
        fake_model.respond(ZOOM, money)

    result = fix(shot)

    assert result.key and result.way == "zoom"
    assert fake_model.pictures_drawn_on == ([] if already_on_azure else ["openai"]) + [
        "azure",
        "azure",
    ]
    assert "moderation" not in handoffs(ZOOM)[-1] and "moderation" not in handoffs(PUT_BACK)[-1]
    assert recorded(api, session_id, kind="pictures_on_azure")
    assert not recorded(api, session_id, kind="part_fix_zoom_to_azure")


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
