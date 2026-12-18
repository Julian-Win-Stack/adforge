"""Widen a real picture through the Producer and retain the model's actual output."""

import io
from collections.abc import Sequence

import PIL.Image
import pytest

from adforge import file_store
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import frame_words, library
from jobs.models import Job

from .conftest import ScriptedProducer, handoffs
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
