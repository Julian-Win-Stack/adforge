"""Widen a real picture through the Producer and retain the model's actual output."""

import io
from collections.abc import Sequence

import PIL.Image
import pytest
from django.db import connection
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from agents.scene_agent import part_fix_zoom, zoom_after_draw
from agents.scene_agent.silent import PhotoFit
from gateway.fake import FakeModel
from gateway.gateway import charged_to
from gateway.models import ModelCall
from jobs import draw_around, frame_words, library
from jobs.models import AgentFix, Job, SceneAgentRun, SceneStep

from .conftest import ScriptedProducer, handoffs, picture, recorded
from .test_part_fix_zoom import AT_LINE, BEFORE, found
from .test_use_shop_photo_new_place import (
    made,
    plain_photo,
    plain_photo_in_chat,
    starting_picture,
    used,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

PURPOSE = "draw_around_real_photo"


def test_producer_can_widen_a_whole_shop_photo(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())
    result_pixel = (71, 80, 92)
    library_item = Job.objects.get().product.library.get(number=2)
    library_item.words = library.FrameWords(
        blocks=[
            library.WordBlock(left=42, top=44, right=53, bottom=49, text="Sale", on_product=True)
        ]
    ).model_dump(mode="json")
    library_item.save(update_fields=["words"])

    def model_draws(images: Sequence[bytes]) -> bytes:
        (canvas,) = images
        with PIL.Image.open(io.BytesIO(canvas)) as image:
            assert image.getpixel((0, 0)) == (128, 128, 128)
            assert image.getpixel((107, 960)) == (128, 128, 128)
            assert image.getpixel((108, 960)) == (255, 255, 255)
            image.putpixel((540, 960), result_pixel)
            output = io.BytesIO()
            image.save(output, format="PNG")
            return output.getvalue()

    fake_model.draws(PURPOSE, model_draws)
    immediate, answer = made(
        producer,
        fake_model,
        method="draw_around",
        around="a wider view of a table",
        photo_width=95,
        focus_x=30,
        real_product_in_scene=True,
    )

    assert "80" in immediate
    assert "focus_x" in immediate
    assert "real_product_in_scene" in immediate
    assert "stayed in place" in answer
    assert "New picture drawn above the laid photo: " in answer
    assert frame_words.WORDS_IN_PICTURE.format(number=2, where="middle") in answer
    picture = starting_picture()
    assert picture.sent is not None
    assert picture.sent["form"]["how"] == "drawn_around"
    assert picture.sent["form"]["photo_width"] == 80
    with PIL.Image.open(io.BytesIO(file_store.read(picture.file))) as saved:
        assert saved.getpixel((540, 960)) == result_pixel
    (draw,) = handoffs(PURPOSE)
    assert "a wider view of a table" in draw["prompt"]
    original = Job.objects.get().product.library.get(number=2).file
    check = ModelCall.objects.get(purpose="check_scene_picture")
    assert check.images[1]["key"] == original
    assert "small_zoom" not in picture.sent["form"]
    assert not handoffs("find_drawn_product")


@pytest.mark.parametrize(
    ("placement", "boxes", "enabled", "reason"),
    [
        (draw_around.Placement(0.72, (16, 2)), [BEFORE, BEFORE], True, ""),
        (None, [BEFORE, BEFORE], True, ""),
        (None, [AT_LINE], True, "at_or_over_zoom_line"),
        (None, [{"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0}], True, "not_found"),
        (None, [BEFORE, {**BEFORE, "right": 0.27}], True, "size"),
        (
            None,
            [BEFORE, {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0}],
            True,
            "size_unmeasured",
        ),
        (None, [BEFORE], True, "failed"),
        (None, [], False, "disabled"),
    ],
)
def test_draw_around_redraws_a_small_copy_before_the_check(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    placement: draw_around.Placement | None,
    boxes: list[dict[str, float]],
    enabled: bool,
    reason: str,
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())
    settings.ZOOM_SMALL_AFTER_DRAW = enabled
    job = Job.objects.get()
    assert job.session is not None
    scene = job.scenes.get(number=1)
    original = next(item for item in library.library_of(job) if item.number == 2)
    call = ToolCall.objects.create(
        session=job.session, job=job, agent="producer", tool="use_shop_photo", arguments={}
    )
    step = scene.steps.create(tool_call=call, kind=SceneStep.Kind.DRAW_SCENE_PICTURE)
    fix = AgentFix.objects.create(step=step, door=AgentFix.Door.OWNER)
    window = SceneAgentRun.objects.create(agent_fix=fix, number=1, instruction="")
    call.agent_fix = fix
    call.scene_run = window
    call.save(update_fields=["agent_fix", "scene_run"])
    monkeypatch.setattr(draw_around, "locate", lambda *_: placement)
    drawn = picture(1152, 2048, (71, 80, 92))
    redrawn = picture(1152, 2048, (80, 100, 120))
    fake_model.draws(PURPOSE, lambda _: drawn)
    if boxes:
        found(fake_model, *boxes)

    def redraw_piece(images: Sequence[bytes]) -> bytes:
        assert not connection.in_atomic_block
        assert len(images) == 2
        if reason == "failed":
            raise RuntimeError("picture service broke")
        return images[0]

    def put_back(images: Sequence[bytes]) -> bytes:
        assert not connection.in_atomic_block
        assert len(images) == 2
        return redrawn

    fake_model.draws(zoom_after_draw.ZOOM_PURPOSE, redraw_piece)
    fake_model.draws(zoom_after_draw.PUT_BACK_PURPOSE, put_back)
    with charged_to(call):
        saved = PhotoFit(
            method="draw_around", around="a wider view", photo_against="top", photo_middle=90
        ).fit_photo(call, window, original, step=step)

    assert saved.sent is not None
    record = saved.sent["form"]["small_zoom"]
    assert record["reason"] == reason
    assert record["kept"] is (not reason)
    placed = saved.sent["form"]["placed"]
    assert placed[1] == 0
    assert saved.sent["code_changes"] == [
        draw_around.place_fact(placement, original.number),
        draw_around.new_picture_fact(placed),
    ]
    (drawing,) = handoffs(PURPOSE)
    assert draw_around.AGAINST_EDGE["top"] in drawing["prompt"]
    assert len(handoffs("find_drawn_product")) == len(boxes)
    assert recorded(api, producer.session_id, kind="draw_around_not_in_place")
    if reason in {"size", "size_unmeasured", "failed"}:
        assert recorded(api, producer.session_id, kind="small_product_zoom_dropped")
    assert saved.file == record["first_file" if reason else "file"]
    with PIL.Image.open(io.BytesIO(file_store.read(saved.file))) as image:
        assert image.getpixel((500, 900)) == ((71, 80, 92) if reason else (80, 100, 120))
    check = ModelCall.objects.get(purpose="check_scene_picture")
    assert [image["key"] for image in check.images[:2]] == [saved.file, original.file]
    zooms = handoffs(zoom_after_draw.ZOOM_PURPOSE)
    put_backs = handoffs(zoom_after_draw.PUT_BACK_PURPOSE)
    if len(boxes) == 2:
        (zoom,) = zooms
        (put_back_call,) = put_backs
        assert zoom["pictures"][1:] == [original.file]
        assert zoom["prompt"] == zoom_after_draw.SMALL_WORDS
        assert put_back_call["prompt"] == part_fix_zoom.PUT_BACK_WORDS
    elif reason != "failed":
        assert not zooms and not put_backs


def test_blank_draw_around_returns_before_an_edit(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())

    answer = used(producer, method="draw_around", around="   ")

    assert "Write in around" in answer
    assert "nothing was charged" in answer.lower()
    assert not producer.steps.held
    assert not handoffs(PURPOSE)


def test_photo_below_the_detail_line_is_not_laid(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(300))

    answer = used(producer, method="draw_around", around="a wider view of the table")

    assert "400" in answer
    assert "nothing was charged" in answer.lower()
    assert not producer.steps.held
    assert not handoffs(PURPOSE)
