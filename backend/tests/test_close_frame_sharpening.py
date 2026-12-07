"""A pinned zoom's close frame cut from a small shop photo is cut from a sharpened copy twice
its size, and show_close_frame counts the shop photo's own pixels (#1386)."""

import io
from pathlib import Path

import PIL.Image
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
    assert "The crop uses 448 real pixels across" in answer
    assert "enlarged this shop photo to twice its size" in answer
    assert "now holds 896 pixels across" in answer and "768 pixels wide" in answer
    assert "soft" not in answer and "stretch" not in answer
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
    assert "The crop uses 900 real pixels across" in answer
    assert "enlarged" not in answer and "stretch" not in answer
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
    assert "The crop uses 320 real pixels across" in answer
    assert "now holds 640 pixels across" in answer
    assert "soft" in answer
    # The enlarged copy holds 768 pixels across up to 1.66 times closer, but past 1.4 times the
    # crop also takes in the drawn band above and below the square photo, and that stretches.
    assert "The closest this picture stays sharp is 1.4 times closer" in answer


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

    assert "The crop uses 448 real pixels across" in answer
    assert "enlarged" not in answer and "soft" in answer
    assert "1.16 times closer, below the available crop range" in answer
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
    assert "now holds 896 pixels across" in first
    assert "560 real pixels across" in second and "now holds 1120 pixels across" in second


@pytest.mark.real_sharpening
def test_the_real_model_enlarges_a_photo_to_exactly_twice_its_size(settings: Settings) -> None:
    if not Path(settings.SHARPEN_WEIGHTS).is_file():
        pytest.skip("the sharpening model's weights file is not here")
    photo = file_store.save("small.png", picture(70, 50, PHOTO_COLOUR))

    enlarged = sharpen.doubled(photo)

    with PIL.Image.open(io.BytesIO(file_store.read(enlarged))) as opened:
        assert opened.size == (140, 100)
