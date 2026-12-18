"""Preparing a kept video frame removes only the overlay pixels."""

import io
from collections.abc import Sequence
from typing import Any

import numpy as np
import pytest
from PIL import Image

from adforge import file_store
from agents.loop import Refused
from agents.one_agent_pictures import UseShopPhoto
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import frame_words, library, library_items, real_pictures
from jobs.models import Job, Product, Scene

from .conftest import handoffs, picture

OVERLAY = library.WordBlock(
    left=20,
    top=75,
    right=80,
    bottom=82,
    text="A caption",
    on_product=False,
)
LABEL = library.PictureLabel(kind="in-use", side="none", colour="green", alone="no", label="A mug.")


def add_frame(job: Job) -> library.LibraryEntry:
    pixels = np.random.default_rng(42).integers(0, 256, (200, 200, 3), dtype=np.uint8)
    data = io.BytesIO()
    Image.fromarray(pixels).save(data, format="PNG")
    file = file_store.save("captioned-frame.png", data.getvalue())
    return library.add_to_library(
        job,
        file,
        LABEL,
        library.LookFrame(video=1, second=2),
        words=library.FrameWords(blocks=[OVERLAY]),
    )


def look_with(*blocks: library.WordBlock) -> dict[str, Any]:
    return {
        "stills": [
            {
                "still": 1,
                "overlays": [block.model_dump() for block in blocks],
                "split_screen": False,
                "product_seen": "clear",
                "product_width": 70,
            }
        ],
    }


@pytest.mark.django_db
def test_overlay_edit_leaves_the_rest_of_the_frame_and_is_reused(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="A mug"))
    item = add_frame(job)
    fake_model.draws("erase_frame_words", lambda _: picture(200, 200, (255, 0, 0)))
    fake_model.respond(frame_words.ERASE_CHECK_PURPOSE, look_with())

    assert frame_words.ready_file(job, item, (0, 0, 100, 70)) == item.file
    assert not handoffs("erase_frame_words")

    cleaned = frame_words.ready_file(job, item, None)
    assert frame_words.ready_file(job, item, None) == cleaned
    assert len(handoffs("erase_frame_words")) == 1
    assert len(handoffs(frame_words.ERASE_CHECK_PURPOSE)) == 1
    with (
        Image.open(io.BytesIO(file_store.read(item.file))) as original,
        Image.open(io.BytesIO(file_store.read(cleaned))) as modified,
    ):
        assert modified.getpixel((100, 156)) == (255, 0, 0)
        unchanged = np.ones((200, 200), dtype=bool)
        unchanged[147:167, 37:163] = False
        assert np.array_equal(np.asarray(original)[unchanged], np.asarray(modified)[unchanged])
    updated = library.library_of(job)[0]
    assert library_items.is_original_shop_photo(updated)
    assert "words at the bottom" in frame_words.note(item)
    assert "erased by code" in frame_words.note(updated)
    assert frame_words.note(updated) in real_pictures.list_for(job)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("edit", "picture model's filter refused"),
        ("edit_output", "picture model's filter refused"),
        ("second look", "second look could not confirm"),
        ("still there", "words were still there"),
    ],
)
def test_uncleanable_frame_is_refused_as_a_shot(
    fake_model: FakeModel, failure: str, reason: str
) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="A mug"))
    item = add_frame(job)

    def edit(_: Sequence[bytes]) -> bytes:
        if failure.startswith("edit"):
            raise BlockedBySafetyFilter(
                "An image was refused.", of_what_was_made=failure == "edit_output"
            )
        return picture(200, 200, (255, 0, 0))

    fake_model.draws(frame_words.ERASE_PURPOSE, edit)
    if failure == "second look":
        fake_model.respond(
            frame_words.ERASE_CHECK_PURPOSE, BlockedBySafetyFilter("An image was refused.")
        )
    else:
        fake_model.respond(frame_words.ERASE_CHECK_PURPOSE, look_with(OVERLAY))

    with pytest.raises(frame_words.WordsRemain, match=reason):
        frame_words.ready_file(job, item, None)
    retained = library.library_of(job)[0]
    assert retained.words is not None and retained.words.remain
    assert not library_items.is_original_shop_photo(retained)
    assert library_items.originals(job) == [retained]
    assert frame_words.note(retained) == frame_words.LEFT_NOTE
    assert frame_words.LEFT_NOTE in library_items.library_text(job)
    assert frame_words.LEFT_NOTE not in real_pictures.list_for(job)

    scene = Scene(job=job, number=1)
    tool = UseShopPhoto(scene=1, library_item=item.number, method="crop")
    with pytest.raises(Refused, match=reason) as failure_note:
        tool.photo(scene)
    assert "start a drawing instead" in str(failure_note.value)
    with pytest.raises(frame_words.WordsRemain, match=reason):
        frame_words.ready_file(job, item, None)
    assert len(handoffs(frame_words.ERASE_PURPOSE)) == 1


def test_on_product_words_and_refused_look_have_their_own_notes() -> None:
    frame = library.LibraryEntry(
        **LABEL.model_dump(),
        number=1,
        file="frame.png",
        source=library.LookFrame(video=1, second=2),
        words=library.FrameWords(blocks=[OVERLAY.model_copy(update={"on_product": True})]),
    )
    assert frame_words.note(frame) == frame_words.NOT_REAL_NOTE
    assert not library_items.is_original_shop_photo(frame)
    unchecked = frame.model_copy(update={"words": library.FrameWords(unchecked=True)})
    assert frame_words.note(unchecked) == frame_words.NOT_CHECKED_NOTE
    assert not library_items.is_original_shop_photo(unchecked)


@pytest.mark.django_db
@pytest.mark.parametrize("was_answered", [True, False])
def test_another_ad_reuses_the_saved_caption_check_after_interruption(
    fake_model: FakeModel, was_answered: bool
) -> None:
    product = Product.objects.create(product_name="A mug")
    job = Job.objects.create(product=product)
    other = Job.objects.create(product=product, number=2)
    item = add_frame(job)
    fake_model.draws(frame_words.ERASE_PURPOSE, lambda _: picture(200, 200, (255, 0, 0)))
    fake_model.respond(frame_words.ERASE_CHECK_PURPOSE, look_with())
    key = frame_words.ready_file(job, item, None)
    # A worker may stop after the gateway saves the look and before the library row is updated.
    product.library.filter(number=item.number).update(
        words=library.FrameWords(blocks=[OVERLAY]).model_dump()
    )
    if not was_answered:
        ModelCall.objects.filter(purpose=frame_words.ERASE_CHECK_PURPOSE).update(
            outcome=ModelCall.Outcome.STARTED, output=None
        )

    if was_answered:
        assert frame_words.ready_file(other, item, None) == key
    else:
        with pytest.raises(frame_words.WordsRemain, match="earlier caption check"):
            frame_words.ready_file(other, item, None)
    assert len(handoffs(frame_words.ERASE_PURPOSE)) == 1
    assert len(handoffs(frame_words.ERASE_CHECK_PURPOSE)) == 1
