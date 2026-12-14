"""A small shop photo is sharpened before it is fitted (#1508), a pinned zoom's close frame cut
from it is cut from a sharpened copy twice its size, and show_close_frame counts the shop photo's
own pixels and keeps 400 of them across (#1386, #1508)."""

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
from adforge.retry import OutsideServiceDown
from agents.models import ToolCall
from agents.scene_prompts import PUSH_IN
from gateway.fake import FakeModel, turn
from gateway.types import Shown, ToolUse
from jobs import library, sharpen
from jobs.models import Job, ProducedItem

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


def _shop_photo_in_chat(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    link: str,
    content: bytes,
    *,
    alone: str = "no",
) -> None:
    """A chat whose plan is written and whose library photo 2 is `content`, labelled `alone`:
    by default not a plain photo, so it is cropped or extended rather than put in a new place."""
    write_through_chat(producer, fake_model, link, product_plan())
    job = Job.objects.get()
    source = next(item.source for item in library.library_of(job) if item.number == 2)
    assert isinstance(source, library.PagePhoto)
    photo = file_store.save("shop-photo.png", content)
    job.product.library.filter(number=2).update(file=photo, alone=alone)
    job.product.photos.filter(position=source.photo).update(file=photo)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


EXTEND = {
    "scene": 1,
    "library_item": 2,
    "method": "extend",
    "continues_above": "Continue the plain wall.",
    "continues_below": "Continue the tabletop.",
}


def _fitted(producer: ScriptedProducer, fake_model: FakeModel, **changes: object) -> str:
    """Fit library photo 2 by extending it and run the fit; the answer the Producer sees."""
    producer.told(
        "Use the shop photo for the scene.",
        ("use_shop_photo", EXTEND | changes),
        "The photo is being fitted.",
    )
    producer.steps.run_next()
    return recent_results(fake_model)[-1].text


def _starts_from_shop_photo(
    producer: ScriptedProducer, fake_model: FakeModel, link: str, width: int, **changes: object
) -> Shown:
    """A chat whose scene 1 starts from a square shop photo `width` pixels wide, extended to
    the tall frame. Returns the starting picture."""
    _shop_photo_in_chat(producer, fake_model, link, picture(width, width, PHOTO_COLOUR))
    _fitted(producer, fake_model, **changes)
    [start] = recent_results(fake_model)[-1].pictures
    return start


def _previewed(
    producer: ScriptedProducer, fake_model: FakeModel, closeness: float, **changes: object
) -> tuple[str, Shown]:
    frame = {"scene": 1, "crop_x": 50, "crop_y": 50, "closeness": closeness} | changes
    producer.told(
        "Show how close we could get.", ("show_close_frame", frame), "Here is the closer view."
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


def test_a_close_frame_under_400_own_pixels_is_brought_back_to_the_closest_that_keeps_400(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 640)

    answer, close = _previewed(producer, fake_model, 2)

    # Sharpened once, when the photo was fitted; the close frame reuses that copy.
    assert sharpening.enlarged == [(640, 640)]
    assert "1.6 times closer" in close.label
    assert "Code lowered the closeness from 2 to 1.6" in answer
    assert "keeps 400 of library photo 2's own pixels across" in answer
    assert "Use this frame's number in film." in answer
    assert "The crop uses 400 real pixels across" in answer
    assert "Sharpening can make the product lose some of its details." in answer


def test_no_close_frame_is_shown_when_even_the_least_closeness_is_under_400(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 560)

    producer.told(
        "Show how close we could get.",
        ("show_close_frame", {"scene": 1, "closeness": 2}),
        "We'll film from the starting picture.",
    )

    answer = results_of("show_close_frame")[-1]
    assert "No close frame" in answer
    assert "keeps 374 of library photo 2's own pixels" in answer
    assert "under the 400 line" in answer
    assert "Film this shot from the starting picture alone." in answer
    (preview,) = ToolCall.objects.filter(tool="show_close_frame")
    (whole,) = preview.pictures
    start = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert whole["key"] == start.file


def test_a_close_frame_with_sharpening_off_is_cut_from_the_photos_own_pixels(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 896)
    sharpening.colour = SHARPENED_COLOUR

    answer, close = _previewed(producer, fake_model, 2, sharpen=False)

    assert sharpening.enlarged == []
    assert _middle(close.key) == PHOTO_COLOUR
    assert "Sharpening" not in answer and "sharpened" not in answer


def test_a_shop_photo_with_400_to_599_own_pixels_starts_the_scene_from_its_sharpened_copy(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(500, 500, PHOTO_COLOUR))
    sharpening.colour = SHARPENED_COLOUR
    producer.told(
        "Use the shop photo for the scene.",
        ("use_shop_photo", EXTEND),
        "The photo is being fitted.",
    )
    # Sharpening can take a minute, so the fit runs in the background.
    assert results_of("use_shop_photo")[-1].startswith("Started fitting")
    assert producer.steps.held

    producer.steps.run_next()

    answer = recent_results(fake_model)[-1]
    assert sharpening.enlarged == [(500, 500)]
    assert (
        "Code sharpened this shop photo. Sharpening can make the product lose some of its "
        "details." in answer.text
    )
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert made.sent is not None and made.sent["form"]["sharpened"] is True
    assert _middle(made.file) == SHARPENED_COLOUR


RECRAFT_COLOUR = (20, 200, 40)


def _recraft_answer(_: object) -> bytes:
    """Recraft's faked answer: a picture of another size than twice, in RECRAFT_COLOUR."""
    out = io.BytesIO()
    PIL.Image.new("RGB", (1013, 1013), RECRAFT_COLOUR).save(out, format="PNG")
    return out.getvalue()


def test_a_fitted_shop_photo_starts_from_recrafts_copy(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
    settings: Settings,
    api: APIClient,
) -> None:
    settings.FAL_KEY = "fal-test-key"
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(500, 500, PHOTO_COLOUR))
    fake_model.draws(sharpen.RECRAFT_PURPOSE, _recraft_answer)

    answer = _fitted(producer, fake_model)

    assert sharpening.enlarged == []
    assert sharpen.SHARPENED in answer
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert _middle(made.file) == RECRAFT_COLOUR
    assert not recorded(api, producer.session_id, kind="recraft_not_used")


def test_a_fitted_shop_photo_with_recraft_failing_says_so_and_uses_todays_model(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
    settings: Settings,
    api: APIClient,
) -> None:
    settings.FAL_KEY = "fal-test-key"
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(500, 500, PHOTO_COLOUR))
    sharpening.colour = SHARPENED_COLOUR
    fake_model.respond(sharpen.RECRAFT_PURPOSE, OutsideServiceDown("fal answered 503"))

    answer = _fitted(producer, fake_model)

    assert sharpen.SHARPENED in answer
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert _middle(made.file) == SHARPENED_COLOUR
    ((level, text),) = recorded(api, producer.session_id, kind="recraft_not_used")
    assert level == "info"
    assert text.startswith("Scene 1: library item 2 was sharpened by today's model, not Recraft: ")


def test_a_close_frame_with_recraft_failing_says_so_and_uses_todays_model(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
    settings: Settings,
    api: APIClient,
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 896)
    settings.FAL_KEY = "fal-test-key"
    sharpening.colour = SHARPENED_COLOUR
    fake_model.respond(sharpen.RECRAFT_PURPOSE, OutsideServiceDown("fal answered 503"))

    _, close = _previewed(producer, fake_model, 2)

    assert _middle(close.key) == SHARPENED_COLOUR
    ((level, text),) = recorded(api, producer.session_id, kind="recraft_not_used")
    assert level == "info"
    assert text.startswith("Scene 1: library item 2 was sharpened by today's model, not Recraft: ")
    assert "fal answered 503" in text


def test_a_shop_photo_under_400_own_pixels_is_refused_with_its_count_and_the_line(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(380, 380, PHOTO_COLOUR))

    producer.told(
        "Use the shop photo for the scene.",
        ("use_shop_photo", EXTEND),
        "I'll draw it with the photo as a reference.",
    )

    answer = results_of("use_shop_photo")[-1]
    assert answer.startswith("Refused:")
    assert "380 real pixels" in answer and "needs 400" in answer
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()


def test_a_shop_photo_fitted_with_sharpening_off_keeps_its_own_pixels(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(500, 500, PHOTO_COLOUR))
    sharpening.colour = SHARPENED_COLOUR

    answer = _fitted(producer, fake_model, sharpen=False)

    assert sharpening.enlarged == []
    assert "Sharpening" not in answer and "sharpened" not in answer
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert made.sent is not None and made.sent["form"]["sharpened"] is False
    assert _middle(made.file) == PHOTO_COLOUR


def test_a_failed_sharpening_fits_the_photos_own_pixels_and_is_recorded(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
    api: APIClient,
) -> None:
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(500, 500, PHOTO_COLOUR))
    sharpening.fails = True

    answer = _fitted(producer, fake_model)

    assert "Sharpening" not in answer and "sharpened" not in answer
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert _middle(made.file) == PHOTO_COLOUR
    assert any(
        "library item 2" in text and "not enough memory" in text
        for _, text in recorded(api, producer.session_id, kind="close_frame_not_sharpened")
    )


def _reaching_top_and_bottom(size: int) -> bytes:
    """A plain white photo whose dark product runs from its top edge to its bottom edge."""
    photo = PIL.Image.new("RGB", (size, size), (250, 250, 250))
    PIL.ImageDraw.Draw(photo).rectangle((size // 3, 0, size * 2 // 3, size - 1), fill=PHOTO_COLOUR)
    out = io.BytesIO()
    photo.save(out, format="PNG")
    return out.getvalue()


def test_a_plain_photo_whose_product_reaches_its_top_or_bottom_is_cut_instead_of_extended(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    _shop_photo_in_chat(
        producer, fake_model, product_page_url, _reaching_top_and_bottom(1800), alone="yes"
    )

    producer.told(
        "Use the shop photo for the scene.",
        ("use_shop_photo", EXTEND),
        "The photo is being fitted.",
    )
    told = results_of("use_shop_photo")[-1]
    producer.steps.run_next()

    assert "Code cut library photo 2 instead of extending it" in told
    assert "reaches its top or bottom edge" in told
    assert not handoffs("extend_real_photo")
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert made.sent is not None and made.sent["form"]["how"] == "cropped"


def test_a_plain_photo_cut_instead_of_extended_is_counted_as_cut(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    # Extended it would keep 600 own pixels across; cut it keeps under 400.
    _shop_photo_in_chat(
        producer, fake_model, product_page_url, _reaching_top_and_bottom(600), alone="yes"
    )

    producer.told(
        "Use the shop photo for the scene.",
        ("use_shop_photo", EXTEND),
        "I'll draw it with the photo as a reference.",
    )

    answer = results_of("use_shop_photo")[-1]
    assert answer.startswith("Refused:")
    assert "would give 329 real pixels" in answer and "with the crop fit" in answer
    assert "This photo has enough detail" not in answer
    assert "A starting picture needs 400. This photo can still be a reference for a drawn " in (
        answer
    )
    assert "draw_scene_picture" not in answer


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
    assert "Sharpening" not in answer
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


def test_a_close_frame_follows_the_fits_sharpening_off(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    _starts_from_shop_photo(producer, fake_model, product_page_url, 896, sharpen=False)
    sharpening.colour = SHARPENED_COLOUR

    answer, close = _previewed(producer, fake_model, 2)

    assert sharpening.enlarged == []
    assert _middle(close.key) == PHOTO_COLOUR
    assert "Sharpening" not in answer


def test_another_photo_is_offered_only_with_a_fit_code_would_really_make(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    _shop_photo_in_chat(producer, fake_model, product_page_url, picture(380, 380, PHOTO_COLOUR))
    # Library photo 1 would pass extended, but its product reaches its top and bottom edges,
    # so code would cut it, and cut it falls under the line.
    edge = file_store.save("edge.png", _reaching_top_and_bottom(600))
    job = Job.objects.get()
    job.product.library.filter(number=1).update(file=edge, alone="yes")
    job.product.photos.filter(position=1).update(file=edge)

    producer.told(
        "Use the shop photo for the scene.",
        ("use_shop_photo", EXTEND),
        "I'll draw it with the photo as a reference.",
    )

    answer = results_of("use_shop_photo")[-1]
    assert answer.startswith("Refused:") and "380 real pixels" in answer
    assert "Library photo 1" not in answer
