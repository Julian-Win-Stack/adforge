"""Prototype free run for spec #1806 Piece 4 (caption words on video frames). Throwaway: it
prints what each step made, for reading by eye, and checks only the outline.

Piece 3 (frames count as real pictures) is not on this branch, so a stand-in lets a look frame
start a shot, as Piece 3 will."""

import io
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
import PIL.Image
import pytest

from adforge import file_store
from gateway.fake import FakeModel, turn
from jobs import frame_words, library_items
from jobs.library import FrameWords, LookFrame, PictureLabel, WordBlock, add_to_library, library_of
from jobs.models import Job

from .conftest import HeldSteps, handoffs, not_plain, recorded, results_of
from .test_one_agent_scene_pictures import saved_plan  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("saved_plan")]

CAPTION = WordBlock(left=10, top=82, right=90, bottom=92, on_product=False, text="SO COMFY")
ON_PRODUCT = WordBlock(left=30, top=40, right=70, bottom=55, on_product=True, text="50% OFF")
NOTHING_LEFT = {
    "stills": [
        {
            "still": 1,
            "overlays": [],
            "split_screen": False,
            "product_seen": "clear",
            "product_width": 70,
        }
    ]
}


def _frame(width: int, height: int) -> bytes:
    pixels = np.random.default_rng(3).integers(0, 256, size=(height, width, 3), dtype=np.uint8)
    out = io.BytesIO()
    PIL.Image.fromarray(pixels).save(out, "JPEG", quality=95)
    return out.getvalue()


def _red(pictures: Sequence[bytes]) -> bytes:
    with PIL.Image.open(io.BytesIO(pictures[0])) as first:
        size = first.size
    out = io.BytesIO()
    PIL.Image.new("RGB", size, (255, 0, 0)).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def real_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    """Piece 3's stand-in: a look frame is a real picture unless Piece 4 says it isn't."""
    before = library_items.is_original_shop_photo

    def real(item: Any) -> bool:
        if isinstance(item.source, LookFrame):
            return not frame_words.not_real(item)
        return before(item)

    monkeypatch.setattr(library_items, "is_original_shop_photo", real)


def _look_frame(job: Job, words: FrameWords, size: tuple[int, int]) -> int:
    key = file_store.save("frame.jpg", _frame(*size))
    label = PictureLabel(
        kind="in-use", side="none", alone="no", colour="green", label="A hand holds the mug."
    )
    return add_to_library(job, key, label, LookFrame(video=1, second=2.0), words=words).number


def _fit(fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, **call: Any) -> str:
    fake_model.respond("produce", turn(calls=[("use_shop_photo", {"scene": 2, **call})]))
    say("Fit it.")
    print("use_shop_photo answered:", results_of("use_shop_photo")[-1])
    if results_of("use_shop_photo")[-1].startswith("Started fitting"):
        steps.run_next()
    return results_of("use_shop_photo")[-1]


def test_free_run_erase_crop_and_not_real(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    real_frames: None,
    api: Any,
    session_id: str,
) -> None:
    job = Job.objects.get()
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    not_plain()
    fake_model.draws(frame_words.ERASE_PURPOSE, _red)

    # 1. A wide frame with a caption at the bottom, extended: the whole frame is used, so the
    # caption is erased in its box only, and the second look finds nothing.
    wide = _look_frame(job, FrameWords(blocks=[CAPTION]), (1600, 900))
    fake_model.respond(frame_words.PURPOSE, NOTHING_LEFT)
    _fit(fake_model, say, steps, library_item=wide, method="extend")
    [item] = [entry for entry in library_of(job) if entry.number == wide]
    assert item.words is not None and item.words.erased
    with PIL.Image.open(io.BytesIO(file_store.read(item.words.erased))) as erased:
        rgb = erased.convert("RGB")
        middle = rgb.getpixel((800, 780))
        above = rgb.getpixel((800, 300))
    assert isinstance(middle, tuple) and isinstance(above, tuple)
    print("erase prompt:", handoffs(frame_words.ERASE_PURPOSE)[-1].get("prompt"))
    print("erased file pixel in the caption box:", middle, "above it:", above)
    assert middle[0] > 240 and middle[1] < 15 and above[0] < 200
    print("note:", frame_words.note(item))

    # 2. A tall frame cropped at its top: the caption at the bottom is outside the crop, so
    # nothing is erased.
    erases = len(handoffs(frame_words.ERASE_PURPOSE))
    tall = _look_frame(job, FrameWords(blocks=[CAPTION]), (1000, 2400))
    _fit(fake_model, say, steps, library_item=tall, method="crop", focus_y=0)
    assert len(handoffs(frame_words.ERASE_PURPOSE)) == erases
    print("crop above the caption: no erase call")

    # 3. Words on the product: not a real picture.
    covered = _look_frame(job, FrameWords(blocks=[ON_PRODUCT]), (1600, 900))
    answer = _fit(fake_model, say, steps, library_item=covered, method="extend")
    assert "not an original shop photo" in answer
    [item] = [entry for entry in library_of(job) if entry.number == covered]
    print("note:", frame_words.note(item))

    # 4. Words still there after the erase: refused like a failed fit, and the frame is marked.
    stays = _look_frame(job, FrameWords(blocks=[CAPTION]), (1600, 900))
    fake_model.respond(
        frame_words.PURPOSE,
        {
            "stills": [
                {
                    "still": 1,
                    "overlays": [
                        {
                            "left": 20,
                            "top": 84,
                            "right": 80,
                            "bottom": 90,
                            "text": "SO",
                            "on_product": False,
                        }
                    ],
                    "split_screen": False,
                    "product_seen": "clear",
                    "product_width": 70,
                }
            ]
        },
    )
    _fit(fake_model, say, steps, library_item=stays, method="extend")
    [item] = [entry for entry in library_of(job) if entry.number == stays]
    assert item.words is not None and item.words.remain
    assert not library_items.is_original_shop_photo(item)
    print("note:", frame_words.note(item))
    for level, text in recorded(api, session_id):
        if "burned-in" in text or "erase" in text or "split screen" in text:
            print("notice:", level, text)


def test_free_run_watcher_keeps_a_clean_frame(
    fake_model: FakeModel, api: Any, session_id: str
) -> None:
    """Step 1 and 2 as the watcher runs them: a clean frame stays, a frame with words is
    swapped for a clean candidate, a frame the filter refused is kept as not checked."""
    from gateway.types import BlockedBySafetyFilter

    job = Job.objects.get()
    words = {
        "still": 1,
        "overlays": [
            {
                "left": 5,
                "top": 80,
                "right": 95,
                "bottom": 90,
                "text": "LINK IN BIO",
                "on_product": False,
            }
        ],
        "split_screen": False,
        "product_seen": "clear",
        "product_width": 70,
    }
    clean = {
        "still": 1,
        "overlays": [],
        "split_screen": False,
        "product_seen": "clear",
        "product_width": 70,
    }
    fake_model.respond(
        frame_words.PURPOSE,
        {"stills": [clean]},  # frame at 1 s: clean
        {"stills": [words]},  # frame at 3 s: words
        BlockedBySafetyFilter("refused"),  # frame at 5 s: not checked
        # The sheet of candidates for 3 s: 2.5 s has words, 3.5 s is clean.
        {"stills": [words | {"still": 1}, clean | {"still": 2}]},
        # The sheet of candidates for 5 s: refused.
        BlockedBySafetyFilter("refused"),
    )
    frames = [(1.0, _frame(64, 36)), (3.0, _frame(64, 36)), (5.0, _frame(64, 36))]
    candidates = {3.0: [(2.5, _frame(64, 36)), (3.5, _frame(64, 36))], 5.0: [(4.5, _frame(64, 36))]}
    kept = frame_words.keep_clean(job, 1, frames, lambda second: candidates[second])
    for frame in kept:
        print("kept", frame.second, frame.words.model_dump())
    assert [frame.second for frame in kept] == [1.0, 3.5, 5.0]
    assert kept[2].words.unchecked
    for level, text in recorded(api, session_id):
        if "burned-in" in text or "split screen" in text:
            print("notice:", level, text)


def test_free_run_page_photo_words(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: Any,
    session_id: str,
) -> None:
    """Piece 18: page photos get the words look once, before the list; a caption off the
    product is listed and erased when the photo is used; a banner on the product drops the
    photo from the list."""
    from jobs import real_pictures

    job = Job.objects.get()
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    not_plain()
    fake_model.draws(frame_words.ERASE_PURPOSE, _red)
    wide = file_store.save("captioned.jpg", _frame(1600, 900))
    job.product.library.filter(number=1).update(file=wide, alone="no", kind="in-use")
    job.product.photos.filter(position=1).update(file=wide)
    # Piece 18 changed: photo 2 has a banner on the product, and stays listed.
    wide2 = file_store.save("bannered.jpg", _frame(1600, 900))
    job.product.library.filter(number=2).update(file=wide2, alone="no", kind="in-use")
    job.product.photos.filter(position=2).update(file=wide2)
    caption = {
        "left": 10,
        "top": 82,
        "right": 90,
        "bottom": 92,
        "text": "SO COMFY",
        "on_product": False,
    }
    banner = {
        "left": 20,
        "top": 40,
        "right": 80,
        "bottom": 60,
        "text": "50% OFF",
        "on_product": True,
    }
    seen = {"split_screen": False, "product_seen": "clear", "product_width": 40}
    fake_model.respond(
        frame_words.PURPOSE,
        {
            "stills": [
                {"still": 1, "overlays": [caption], **seen},
                {"still": 2, "overlays": [banner], **seen},
            ]
        },
    )
    listed = real_pictures.list_for(job)
    print(listed)
    assert "burned-in words at the bottom" in listed
    assert "\n2. " in listed and frame_words.PHOTO_ON_PRODUCT_NOTE.format(where="middle") in listed
    print("look instructions start:", handoffs(frame_words.PURPOSE)[-1].keys())
    looks = len(handoffs(frame_words.PURPOSE))
    real_pictures.list_for(job)
    assert len(handoffs(frame_words.PURPOSE)) == looks, "looked at once per job"
    fake_model.respond(frame_words.PURPOSE, {"stills": [{"still": 1, "overlays": [], **seen}]})
    _fit(fake_model, say, steps, library_item=1, method="extend")
    print("erase prompt:", handoffs(frame_words.ERASE_PURPOSE)[-1].get("prompt"))
    [item] = [entry for entry in library_of(job) if entry.number == 1]
    assert item.words is not None and item.words.erased
    print("note:", frame_words.note(item))
    for level, text in recorded(api, session_id):
        if "burned-in" in text or "erase" in text:
            print("notice:", level, text)

    # Keeping photo 2: used as it is, words included, and the answer says so.
    from agents.scene_agent.draw_starting_picture import result
    from jobs.models import ProducedItem

    erases = len(handoffs(frame_words.ERASE_PURPOSE))
    answer = _fit(fake_model, say, steps, library_item=2, method="extend")
    assert not answer.startswith("Refused")
    assert len(handoffs(frame_words.ERASE_PURPOSE)) == erases, "words on the product: no erase"
    made = (
        job.scenes.get(number=2)
        .produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
        .order_by("-version")
        .first()
    )
    assert made is not None
    text = result(made).text
    print("answer for photo 2:", text)
    assert frame_words.WORDS_IN_PICTURE.format(number=2, where="middle") in text
