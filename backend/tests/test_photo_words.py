"""Caption facts for photos the Producer can keep."""

from typing import Any

import pytest

from adforge import file_store
from gateway.fake import FakeModel
from gateway.types import ModelRequest
from jobs import frame_words, library, real_pictures
from jobs.models import Job, Product

from .conftest import picture
from .test_erase_frame_words import LABEL, OVERLAY, look_with

pytestmark = pytest.mark.django_db


def test_list_checks_only_unseen_original_photos_in_batches_of_eight(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="A mug"))
    for number in range(1, 10):
        file = file_store.save(f"photo-{number}.png", picture(80, 80, (number * 23, 100, 150)))
        source = (
            library.PagePhoto(photo=number) if number < 9 else library.OwnerPhoto(original=file)
        )
        library.add_to_library(job, file, LABEL, source)
    frame_file = file_store.save("video-still.png", picture(80, 80, (5, 100, 150)))
    library.add_to_library(job, frame_file, LABEL, library.LookFrame(video=1, second=2))
    on_product = OVERLAY.model_copy(update={"on_product": True})

    def looked(request: ModelRequest[Any]) -> dict[str, Any]:
        return {
            "stills": [
                look_with(on_product)["stills"][0] | {"still": number}
                for number in range(1, len(request.images) + 1)
            ]
        }

    fake_model.answer_unscripted(frame_words.PHOTO_PURPOSE, looked)

    first = real_pictures.list_for(job)
    assert real_pictures.list_for(job) == first
    asked = [
        request for request in fake_model.asked if request.purpose == frame_words.PHOTO_PURPOSE
    ]
    assert [len(request.images) for request in asked] == [8, 1]
    assert all(request.instructions == frame_words.PHOTO_INSTRUCTIONS for request in asked)
    assert first.count(frame_words.PHOTO_ON_PRODUCT_NOTE.format(where="bottom")) == 9
    assert {item.number for item in real_pictures.real_pictures(job)} == set(range(1, 11))
    saved = library.library_of(job)
    assert all(item.words and item.words.blocks == [on_product] for item in saved[:9])
    assert saved[9].words is None


def test_photo_keeps_the_words_the_erase_service_cannot_remove(fake_model: FakeModel) -> None:
    from collections.abc import Sequence

    from gateway.types import BlockedBySafetyFilter
    from jobs import library_items

    job = Job.objects.create(product=Product.objects.create(product_name="A mug"))
    file = file_store.save("captioned.png", picture(200, 200, (10, 100, 150)))
    item = library.add_to_library(
        job, file, LABEL, library.PagePhoto(photo=1), words=library.FrameWords(blocks=[OVERLAY])
    )

    def refused(_: Sequence[bytes]) -> bytes:
        raise BlockedBySafetyFilter("The picture was refused.")

    fake_model.draws(frame_words.ERASE_PURPOSE, refused)

    expected = frame_words.WORDS_IN_PICTURE.format(number=1, where="bottom")
    assert frame_words.ready(job, item, None) == (file, expected)
    # Words left in a starting picture: filming can't hold them, and the way out is named.
    assert "don't survive filming" in expected and "write those words on the words page" in expected
    assert frame_words.ready(job, item, None) == (file, expected)
    assert frame_words.ready(job, item, (0, 0, 100, 70)) == (file, "")
    saved = library.library_of(job)[0]
    assert saved.words and saved.words.remain
    assert library_items.is_original_shop_photo(saved)
    assert frame_words.PHOTO_LEFT_NOTE.format(where="bottom") in real_pictures.list_for(job)


def test_photo_erase_preserves_the_product_words_and_changes_only_the_caption(
    fake_model: FakeModel,
) -> None:
    import io

    from PIL import Image

    job = Job.objects.create(product=Product.objects.create(product_name="A mug"))
    file = file_store.save("captioned.png", picture(200, 200, (10, 100, 150)))
    product_words = library.WordBlock(
        left=20, top=72, right=80, bottom=74.8, text="Sale", on_product=True
    )
    item = library.add_to_library(
        job,
        file,
        LABEL,
        library.OwnerPhoto(original=file),
        words=library.FrameWords(blocks=[product_words, OVERLAY]),
    )
    fake_model.draws(frame_words.ERASE_PURPOSE, lambda _: picture(200, 200, (255, 0, 0)))
    fake_model.respond(frame_words.PHOTO_ERASE_CHECK_PURPOSE, look_with(product_words))
    crop_above_caption = (0, 0, 100, 75)

    assert frame_words.ready(job, item, crop_above_caption) == (
        file,
        frame_words.WORDS_IN_PICTURE.format(number=1, where="bottom"),
    )
    fitted, note = frame_words.ready(job, item, None)

    assert fitted != file
    assert note == frame_words.WORDS_IN_PICTURE.format(number=1, where="bottom")
    assert frame_words.FILMED_WORDS in note
    assert frame_words.ready(job, item, None) == (fitted, note)
    with Image.open(io.BytesIO(file_store.read(fitted))) as image:
        assert image.getpixel((100, 148)) == (10, 100, 150)
        assert image.getpixel((100, 156)) == (255, 0, 0)


def test_filtered_photo_check_keeps_the_photo_and_the_reason(fake_model: FakeModel) -> None:
    from agents.scene_agent.silent import PhotoFit
    from gateway.types import BlockedBySafetyFilter
    from jobs.models import Scene

    job = Job.objects.create(product=Product.objects.create(product_name="A mug"))
    file = file_store.save("photo.png", picture(80, 80, (10, 100, 150)))
    library.add_to_library(job, file, LABEL, library.PagePhoto(photo=1))
    fake_model.respond(frame_words.PHOTO_PURPOSE, BlockedBySafetyFilter("The picture was refused."))

    first = real_pictures.list_for(job)

    assert first == real_pictures.list_for(job)
    assert frame_words.PHOTO_NOT_CHECKED_NOTE in first
    (retained,) = real_pictures.real_pictures(job)
    assert retained.words is not None and retained.words.unchecked
    source, note = PhotoFit()._words_ready(Scene(job=job, number=1), retained, None)
    assert (source, note) == (file, frame_words.PHOTO_NOT_CHECKED_NOTE)
    assert len([r for r in fake_model.asked if r.purpose == frame_words.PHOTO_PURPOSE]) == 1


def test_worn_product_uses_the_cleaned_native_photo_inside_the_saved_crop(
    fake_model: FakeModel,
) -> None:
    import io

    from PIL import Image

    from agents.models import ToolCall
    from agents.scene_agent.silent import PhotoFit
    from chat.models import Session
    from gateway.models import ModelCall
    from jobs import new_place
    from jobs.models import Scene, SceneStep

    session = Session.objects.create()
    job = Job.objects.create(session=session, product=Product.objects.create(product_name="A mug"))
    scene = Scene.objects.create(job=job, number=1)
    call = ToolCall.objects.create(
        session=session, job=job, tool="use_shop_photo", call_id="photo", arguments={}
    )
    file = file_store.save("captioned.png", picture(200, 200, (10, 100, 150)))
    crop = file_store.save("product-crop.png", picture(140, 70, (10, 100, 150)))
    product_words = library.WordBlock(
        left=40, top=54, right=58, bottom=65, text="Sale", on_product=True
    )
    photo = library.add_to_library(
        job,
        file,
        LABEL,
        library.PagePhoto(photo=1),
        words=library.FrameWords(blocks=[product_words, OVERLAY]),
    )
    detached_crop = photo.model_copy(update={"file": crop})
    step = SceneStep.objects.create(
        scene=scene,
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        tool_call=call,
        pictures_sent=[
            detached_crop.model_dump(mode="json"),
            {"file": file, "box": [30, 100, 170, 170]},
        ],
    )
    fake_model.draws(frame_words.ERASE_PURPOSE, lambda _: picture(200, 200, (255, 0, 0)))
    fake_model.respond(frame_words.PHOTO_ERASE_CHECK_PURPOSE, look_with(product_words))

    tool = PhotoFit()
    prepared, note = tool._new_place_source(step, detached_crop)

    assert note == frame_words.SOURCE_PHOTO_WORDS.format(number=1, where="middle")
    assert frame_words.FILMED_WORDS in note
    with Image.open(io.BytesIO(file_store.read(prepared.file))) as image:
        assert image.size == (140, 70)
        assert image.getpixel((70, 13)) == (10, 100, 150)
        assert image.getpixel((70, 55)) == (255, 0, 0)
    ModelCall.objects.create(
        job=job,
        tool_call=call,
        purpose=new_place.PURPOSE,
        attempt=1,
        duration_ms=1,
        outcome=ModelCall.Outcome.SUCCEEDED,
        output={"file": prepared.file},
        handoff={"details": {"source_photo": prepared.file, "source_words_note": note}},
    )
    assert tool._new_place_source(step, detached_crop) == (prepared, note)


def test_shifted_words_in_the_paste_margin_do_not_count_as_erased(fake_model: FakeModel) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="A mug"))
    file = file_store.save("captioned.png", picture(200, 200, (10, 100, 150)))
    photo = library.add_to_library(
        job, file, LABEL, library.PagePhoto(photo=1), words=library.FrameWords(blocks=[OVERLAY])
    )
    fake_model.draws(frame_words.ERASE_PURPOSE, lambda _: picture(200, 200, (255, 0, 0)))
    shifted = OVERLAY.model_copy(update={"top": 82.1, "bottom": 83.2})
    fake_model.respond(frame_words.PHOTO_ERASE_CHECK_PURPOSE, look_with(shifted))

    prepared, note = frame_words.ready(job, photo, None)

    assert prepared == file
    assert note == frame_words.WORDS_IN_PICTURE.format(number=1, where="bottom")
    assert frame_words.FILMED_WORDS in note
    (retained,) = real_pictures.real_pictures(job)
    assert retained.words and retained.words.remain and not retained.words.erased
