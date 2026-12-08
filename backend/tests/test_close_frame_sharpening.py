"""A pinned zoom's close frame cut from a small shop photo is cut from a sharpened copy twice
its size, and show_close_frame counts the shop photo's own pixels (#1386)."""

import io
import re
from pathlib import Path

import PIL.Image
import PIL.ImageChops
import PIL.ImageDraw
import PIL.ImageStat
import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.scene_prompts import PUSH_IN
from gateway.fake import FakeModel, turn
from gateway.types import Shown, ToolUse
from jobs import library, sharpen
from jobs.models import Job

from .conftest import (
    ScriptedProducer,
    StandInSharpening,
    handoffs,
    picture,
    recorded,
    results_of,
)
from .test_one_agent_film import film, product_plan, write_through_chat
from .test_one_agent_scene_pictures import recent_results
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

PHOTO_COLOUR = (90, 110, 130)
SHARPENED_COLOUR = (200, 30, 30)


def _starts_from_shop_photo(
    producer: ScriptedProducer, fake_model: FakeModel, link: str, width: int
) -> Shown:
    """A chat whose scene 1 starts from a square shop photo `width` pixels wide, extended to
    the tall frame. Returns the starting picture."""
    write_through_chat(producer, fake_model, link, product_plan())
    job = Job.objects.get()
    source = next(item.source for item in library.library_of(job) if item.number == 2)
    assert isinstance(source, library.PagePhoto)
    photo = file_store.save("shop-photo.png", picture(width, width, PHOTO_COLOUR))
    job.product.library.filter(number=2).update(file=photo, alone="yes")
    job.product.photos.filter(position=source.photo).update(file=photo)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fit = (
        "use_shop_photo",
        {
            "scene": 1,
            "library_item": 2,
            "method": "extend",
            "continues_above": "Continue the plain wall.",
            "continues_below": "Continue the tabletop.",
        },
    )
    producer.told("Use the shop photo for the scene.", fit, "The photo is being fitted.")
    producer.steps.run_next()
    [start] = recent_results(fake_model)[-1].pictures
    return start


def _previewed(
    producer: ScriptedProducer, fake_model: FakeModel, closeness: float
) -> tuple[str, Shown]:
    producer.told(
        "Show how close we could get.",
        ("show_close_frame", {"scene": 1, "crop_x": 50, "crop_y": 50, "closeness": closeness}),
        "Here is the closer view.",
    )
    preview = [
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, ToolUse) and each.tool == "show_close_frame"
    ][-1]
    [close] = preview.pictures
    return preview.result, close


def _numbers(answer: str) -> list[float]:
    """The numbers the answer tells about the crop's pixels, in order, without the picture
    numbers before them."""
    told = answer.split(". ", 1)[1].split("\n", 1)[0]
    return [float(each) for each in re.findall(r"\d+(?:\.\d+)?", told)]


def _middle(key: str) -> tuple[int, int, int]:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        rgb = opened.convert("RGB")
        colour = rgb.getpixel((rgb.width // 2, rgb.height // 2))
    assert isinstance(colour, tuple)
    return colour[0], colour[1], colour[2]


def test_a_small_shop_photo_is_sharpened_for_the_close_frame_that_is_filmed(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    start = _starts_from_shop_photo(producer, fake_model, product_page_url, 896)
    sharpening.colour = SHARPENED_COLOUR

    answer, close = _previewed(producer, fake_model, 2)

    assert sharpening.enlarged == [(896, 896)]
    assert _numbers(answer) == [448, 896, 768]
    assert _middle(close.key) == SHARPENED_COLOUR
    reference = int(answer.split()[2])
    producer.told(
        "Film the push in.",
        film(move=PUSH_IN, close_frame=reference),
        "The clip is filming.",
    )
    assert results_of("film")[-1].startswith("Started filming")
    producer.steps.run_next()
    (sent,) = handoffs("make_broll_clip")
    assert (sent["starting_picture"], sent["end_picture"]) == (start.key, close.key)


def test_a_big_shop_photo_is_not_sharpened(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 1800)

    answer, close = _previewed(producer, fake_model, 2)

    assert sharpening.enlarged == []
    assert _numbers(answer) == [900, 768]
    assert _middle(close.key) == PHOTO_COLOUR


def test_a_photo_still_too_small_after_sharpening_is_told_soft_with_its_sharp_limit(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 640)

    answer, _ = _previewed(producer, fake_model, 2)

    assert sharpening.enlarged == [(640, 640)]
    # The enlarged copy holds 768 pixels across up to 1.66 times closer, but past 1.4 times the
    # crop also takes in the drawn band above and below the square photo, and that stretches.
    assert _numbers(answer) == [320, 640, 768, 1.4]


def test_a_failed_sharpening_falls_back_to_the_photo_and_is_recorded(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
    api: APIClient,
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 896)
    sharpening.fails = True

    answer, close = _previewed(producer, fake_model, 2)

    assert _numbers(answer) == [448, 768, 1.16]
    assert _middle(close.key) == PHOTO_COLOUR
    assert any(
        "couldn't be sharpened" in text and "not enough memory" in text
        for _, text in recorded(api, producer.session_id, kind="close_frame_not_sharpened")
    )


def test_previews_of_one_photo_sharpen_it_once(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 896)

    first, _ = _previewed(producer, fake_model, 2)
    second, _ = _previewed(producer, fake_model, 1.6)

    assert sharpening.enlarged == [(896, 896)]
    assert _numbers(first) == [448, 896, 768]
    # Past 1.78 times closer the crop holds only the photo; here it takes in the drawn bands too.
    assert _numbers(second) == [560, 675, 1120, 768, 2.33]


@pytest.mark.real_sharpening
def test_the_real_model_enlarges_a_photo_to_exactly_twice_its_size(settings: Settings) -> None:
    if not Path(settings.SHARPEN_WEIGHTS).is_file():
        pytest.skip("the sharpening model's weights file is not here")
    # More than one tile each way, and odd sides, so tiles, their overlap and padding all run.
    drawn = PIL.Image.new("RGB", (301, 263), (230, 220, 200))
    draw = PIL.ImageDraw.Draw(drawn)
    for step in range(0, 301, 23):
        draw.ellipse((step, step % 200, step + 40, step % 200 + 60), fill=(step % 255, 40, 120))
    out = io.BytesIO()
    drawn.save(out, format="PNG")
    photo = file_store.save("small.png", out.getvalue())

    enlarged = sharpen.doubled(photo)

    with PIL.Image.open(io.BytesIO(file_store.read(enlarged))) as opened:
        assert opened.size == (602, 526)
        # Shrunk back, the enlarged copy is still the same picture.
        back = opened.convert("L").resize(drawn.size, PIL.Image.Resampling.BOX)
    difference = PIL.ImageChops.difference(back, drawn.convert("L"))
    assert PIL.ImageStat.Stat(difference).mean[0] < 8


def test_a_photo_too_big_to_sharpen_quickly_is_cut_from_its_own_pixels(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
    api: APIClient,
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 1500)

    answer, close = _previewed(producer, fake_model, 2.5)

    assert sharpening.enlarged == []
    assert _numbers(answer)[:2] == [600, 768]
    assert _middle(close.key) == PHOTO_COLOUR
    assert any(
        "1500 x 1500" in text
        for _, text in recorded(api, producer.session_id, kind="close_frame_not_sharpened")
    )
