"""use_shop_photo with real_product_in_scene pastes the photo's pieces (spec #1688 part 3): a
shop photo is split into its separate things, and only the product's pieces are pasted,
those named in photo_pieces or all of them, never a prop or a hand.

The vision model's list of things is scripted per test; the segmenting model's fake gives
each thing's box filled as its mask, or the mask a test draws (`cuts_thing`). The cut-out
model is the test suite's colour stand-in (what differs from white is the product)."""

import io
from typing import Any

import numpy as np
import PIL.Image
import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.scene_agent import new_place_photo
from gateway.fake import CUT_THING, FakeModel
from gateway.types import ModelRequestFailed
from jobs import notices, photo_pieces, product_cut_out, product_guides, tasks
from jobs.models import Job, SceneStep

from .conftest import ScriptedProducer, handoffs, recorded
from .test_real_product_in_scene import (
    NECK,
    ON,
    SKIN,
    WHITE,
    in_chat,
    made,
    picture_of,
    the_part_is_boxed,
)
from .test_use_shop_photo_new_place import opened, printed

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

SIZE = 1200
RED = (220, 30, 30)
LIST = photo_pieces.LIST_PURPOSE


def picture(*blocks: tuple[tuple[int, int, int, int], tuple[int, int, int] | None]) -> bytes:
    """A white photo SIZE px square with each block (left, top, right, bottom) in its colour,
    or printed when None."""
    photo = np.full((SIZE, SIZE, 3), WHITE, np.uint8)
    for (left, top, right, bottom), colour in blocks:
        photo[top:bottom, left:right] = (
            printed(bottom - top, right - left) if colour is None else colour
        )
    out = io.BytesIO()
    PIL.Image.fromarray(photo).save(out, format="PNG")
    return out.getvalue()


def thing(
    name: str, box: tuple[int, int, int, int], *, product: bool = True, covered_by: str = ""
) -> dict[str, Any]:
    left, top, right, bottom = (side / SIZE for side in box)
    return {
        "name": name,
        "is_the_product": product,
        "covered_by": covered_by,
        "box": {"left": left, "top": top, "right": right, "bottom": bottom},
    }


def things_are(fake_model: FakeModel, *listed: dict[str, Any]) -> None:
    fake_model.answer_unscripted(LIST, lambda _: {"things": list(listed)})


def splitting(settings: Settings) -> None:
    settings.FAL_KEY = "fal-test-key"


def sent_file() -> str:
    """The photo (or cut of it) the shot was made from."""
    step = SceneStep.objects.filter(kind=SceneStep.Kind.DRAW_SCENE_PICTURE).latest("pk")
    file: str = step.pictures_sent[0]["file"]
    return file


def in_photo(cut: str) -> np.ndarray:
    """The cut's pieces mask placed in the photo's pixels."""
    mask = product_cut_out.pieces_mask(cut)
    assert mask is not None
    x0, y0 = photo_pieces.origin(cut) or (0, 0)
    whole = np.zeros((SIZE, SIZE), np.uint8)
    whole[y0 : y0 + mask.shape[0], x0 : x0 + mask.shape[1]] = mask
    return whole


BLOCK = (360, 300, 840, 900)


# --- (a) the product alone, its one piece agreeing with today's cut-out --------------------


def test_a_photo_whose_one_piece_agrees_with_todays_cut_out_keeps_todays_path(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    job = in_chat(producer, fake_model, product_page_url, picture((BLOCK, None)), person=False)
    photo = job.product.library.get(number=2).file
    splitting(settings)
    things_are(fake_model, thing("jar", BLOCK))

    told, _ = made(producer, fake_model, place_and_light=NECK, **ON)

    assert told.startswith("Started fitting")
    assert "Pasted" not in told and "piece" not in told
    assert sent_file() == photo
    assert new_place_photo.holds_paste(picture_of())
    assert len(handoffs(LIST)) == 1 and fake_model.cuts_sent == [BLOCK]


# --- (b) a prop touching the product ------------------------------------------------------


def test_only_the_product_is_pasted_from_a_photo_with_a_prop_touching_it(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    prop = (840, 700, 960, 900)
    in_chat(
        producer,
        fake_model,
        product_page_url,
        picture((BLOCK, None), (prop, RED)),
        alone="no",
        person=False,
    )
    splitting(settings)
    fake_model.answer_unscripted(
        product_guides.PURPOSE, lambda _: {"box": thing("jar", BLOCK)["box"]}
    )
    things_are(fake_model, thing("jar", BLOCK), thing("chili", prop, product=False))

    told, _ = made(producer, fake_model, place_and_light=NECK, **ON)

    assert "Pasted piece a) jar of library photo 2." in told
    cut = sent_file()
    assert "pieces-1" in cut
    pasted = in_photo(cut)
    assert (pasted[350:850, 400:800] == 255).all()
    assert not pasted[700:900, 845:960].any()
    made_picture = picture_of()
    assert new_place_photo.holds_paste(made_picture)
    prop_colour = np.abs(opened(made_picture.file).astype(np.int16) - RED).max(axis=2) < 8
    assert np.count_nonzero(prop_colour) < 100


# --- (c), (d), (e) two product pieces -------------------------------------------------------

LEFT = (150, 300, 450, 900)
RIGHT = (750, 300, 1050, 900)


def two_jars(
    producer: ScriptedProducer, fake_model: FakeModel, link: str, settings: Settings
) -> None:
    in_chat(producer, fake_model, link, picture((LEFT, None), (RIGHT, None)), person=False)
    splitting(settings)
    things_are(fake_model, thing("left jar", LEFT), thing("right jar", RIGHT))


def test_two_product_pieces_none_named_are_pasted_together_and_said(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    two_jars(producer, fake_model, product_page_url, settings)

    told, _ = made(producer, fake_model, place_and_light=NECK, **ON)

    assert (
        "Pasted every piece of the product in library photo 2 together, as photographed: "
        "a) left jar, b) right jar. photo_pieces pastes just the ones you name."
    ) in told
    pasted = in_photo(sent_file())
    assert pasted[600, 300] == 255 and pasted[600, 900] == 255


def test_a_named_piece_is_pasted_alone(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    two_jars(producer, fake_model, product_page_url, settings)

    told, _ = made(producer, fake_model, place_and_light=NECK, photo_pieces=["b"], **ON)

    assert "Pasted piece b) right jar of library photo 2." in told
    cut = sent_file()
    pasted = in_photo(cut)
    assert pasted[600, 900] == 255 and not pasted[:, :450].any()
    assert new_place_photo.holds_paste(picture_of())


def test_an_unknown_piece_pastes_every_piece_and_says_so(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    two_jars(producer, fake_model, product_page_url, settings)

    told, _ = made(producer, fake_model, place_and_light=NECK, photo_pieces=["z"], **ON)

    assert (
        "Library photo 2 has no piece z, so every piece of the product was pasted: "
        "a) left jar, b) right jar."
    ) in told
    pasted = in_photo(sent_file())
    assert pasted[600, 300] == 255 and pasted[600, 900] == 255


# --- (f) the list call fails --------------------------------------------------------------


def test_a_failed_split_leaves_todays_cut_out_and_is_noticed(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    api: APIClient,
) -> None:
    job = in_chat(producer, fake_model, product_page_url, picture((BLOCK, None)), person=False)
    photo = job.product.library.get(number=2).file
    splitting(settings)
    fake_model.answer_unscripted(
        LIST, lambda _: (_ for _ in ()).throw(ModelRequestFailed("the service is down"))
    )

    told, _ = made(producer, fake_model, place_and_light=NECK, **ON)

    assert told.startswith("Started fitting")
    assert "Pasted" not in told and "piece" not in told
    assert sent_file() == photo
    assert new_place_photo.holds_paste(picture_of())
    ((level, text),) = recorded(api, producer.session_id, kind=notices.PHOTO_SPLIT_FAILED.name)
    assert level == "problem"
    assert text.startswith(
        "Library photo 2 wasn't split into its separate things, so today's cut-out was used: "
    )
    assert photo_pieces.kept(photo) is None


def test_a_failed_cut_of_one_thing_keeps_nothing_of_the_split(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    api: APIClient,
) -> None:
    job = in_chat(producer, fake_model, product_page_url, picture((BLOCK, None)), person=False)
    photo = job.product.library.get(number=2).file
    splitting(settings)
    things_are(fake_model, thing("jar", BLOCK))
    fake_model.respond(CUT_THING, ModelRequestFailed("fal is down"))

    told, _ = made(producer, fake_model, place_and_light=NECK, **ON)

    assert told.startswith("Started fitting")
    assert sent_file() == photo
    assert photo_pieces.kept(photo) is None
    assert recorded(api, producer.session_id, kind=notices.PHOTO_SPLIT_FAILED.name)
    # The split failed before the tool's transaction and was not paid for again inside it.
    assert fake_model.cuts_sent == [BLOCK]


def test_a_split_with_no_product_piece_leaves_todays_cut_out_and_is_noticed(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    api: APIClient,
) -> None:
    job = in_chat(producer, fake_model, product_page_url, picture((BLOCK, None)), person=False)
    photo = job.product.library.get(number=2).file
    splitting(settings)
    things_are(fake_model, thing("a vase", BLOCK, product=False))

    told, _ = made(producer, fake_model, place_and_light=NECK, photo_pieces=["a"], **ON)

    assert "Pasted" not in told and "piece" not in told
    assert sent_file() == photo
    assert new_place_photo.holds_paste(picture_of())
    assert recorded(api, producer.session_id, kind=notices.PHOTO_SPLIT_FAILED.name) == [
        (
            "problem",
            "Library photo 2's split found no piece that is the product, so today's cut-out "
            "was used.",
        )
    ]


# --- (g) a held photo whose hand is a thing ---------------------------------------------------


def test_a_held_photos_hand_is_never_pasted(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    part = (450, 450, 750, 750)
    hand = (650, 650, 800, 800)
    job = in_chat(
        producer,
        fake_model,
        product_page_url,
        picture((part, None), (hand, SKIN)),
        alone="no",
        person=False,
    )
    the_part_is_boxed(fake_model, SIZE, 300)
    splitting(settings)
    things_are(
        fake_model,
        thing("block", part, covered_by="A hand over its bottom right corner."),
        thing("hand", hand, product=False),
    )
    hand_mask = np.zeros((SIZE, SIZE), np.uint8)
    hand_mask[650:800, 650:800] = 255

    def cuts(_: bytes, box: tuple[int, int, int, int]) -> bytes:
        mask = hand_mask.copy() if box == hand else np.zeros((SIZE, SIZE), np.uint8)
        if box == part:
            mask[450:750, 450:750] = 255
            mask[hand_mask > 0] = 0
        out = io.BytesIO()
        PIL.Image.fromarray(mask).save(out, format="PNG")
        return out.getvalue()

    fake_model.cuts_thing = cuts

    told, _ = made(producer, fake_model, place_and_light=NECK, **ON)

    assert (
        "Part of block is hidden in the photo (a hand over its bottom right corner), so that "
        "part is missing from the paste"
    ) in told
    cut = sent_file()
    assert "pieces-1" in cut
    assert not (in_photo(cut) & hand_mask).any()
    with PIL.Image.open(io.BytesIO(file_store.read(picture_of().file))) as opened:
        made_picture = np.asarray(opened.convert("RGB"), np.int16)
    # The hand would be thousands of pixels; the print's own colours come near it by chance.
    assert (np.abs(made_picture - SKIN).max(axis=2) < 4).sum() < 100
    assert job.product.library.get(number=2).alone == "no"


# --- the split itself ---------------------------------------------------------------------


def test_a_split_skips_thin_boxes_and_tiny_masks_and_is_kept_by_the_photos_content(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    job = in_chat(producer, fake_model, product_page_url, picture((BLOCK, None)), person=False)
    photo = job.product.library.get(number=2).file
    splitting(settings)
    speck = (10, 10, 30, 30)
    things_are(
        fake_model,
        thing("  a   jar  " + "x" * 80, BLOCK, covered_by="  a hand  "),
        {
            **thing("line", (100, 100, 101, 600)),
            "box": {"left": 0.5, "top": 0.1, "right": 0.5005, "bottom": 0.4},
        },
        thing("speck", speck, product=False),
        {
            **thing("upside down", (0, 0, 1, 1)),
            "box": {"left": 1.4, "top": 0.9, "right": 0.9, "bottom": -0.2},
        },
    )

    def cuts(_: bytes, box: tuple[int, int, int, int]) -> bytes:
        mask = np.zeros((SIZE, SIZE), np.uint8)
        if box != speck:
            mask[box[1] : box[3], box[0] : box[2]] = 255
        else:
            mask[10:11, 10:11] = 255  # under 0.0005 of the photo: noise
        out = io.BytesIO()
        PIL.Image.fromarray(mask).save(out, format="PNG")
        return out.getvalue()

    fake_model.cuts_thing = cuts

    pieces = photo_pieces.split(job, photo, 2)

    assert sorted(fake_model.cuts_sent) == sorted([BLOCK, speck, (1080, 0, 1200, 1080)])
    assert [(p.number, p.name, p.product, p.covered_by) for p in pieces] == [
        (1, ("a jar " + "x" * 80)[:60], True, "a hand"),
        (2, "upside down", True, ""),
    ]
    assert pieces[0].box == pytest.approx((0.3, 0.25, 0.7, 0.75))
    (asked,) = handoffs(LIST)
    assert asked["photo"] == 2
    # Kept by content: another copy of the photo is not split again.
    again = file_store.save("copy.png", file_store.read(photo))
    assert photo_pieces.split(job, again, 2) == pieces
    assert len(handoffs(LIST)) == 1


# --- the background split after the page read ---------------------------------------------


def test_each_shop_photo_is_split_once_in_the_background_after_the_page_read(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    splitting(settings)
    things_are(fake_model, thing("mug", BLOCK))

    in_chat(producer, fake_model, product_page_url, picture((BLOCK, None)), person=False)
    job = Job.objects.get()

    shop_photos = photo_pieces.shop_photos(job)
    assert shop_photos
    split = sorted(asked["photo"] for asked in handoffs(LIST))
    # The page's photos were split at page read; the test then swapped photo 2's file.
    assert split == sorted({item.number for item in shop_photos})
    assert all(photo_pieces.kept(item.file) is not None for item in shop_photos if item.number != 2)

    tasks.split_shop_photos(str(job.pk))
    assert len(handoffs(LIST)) == len(split) + 1  # only photo 2's new file

    # A second ad of the same product splits nothing again.
    second = Job.objects.create(session=job.session, product=job.product, number=2)
    tasks.split_shop_photos(str(second.pk))
    assert len(handoffs(LIST)) == len(split) + 1


def test_photos_added_while_a_background_run_goes_are_split_by_it(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = in_chat(producer, fake_model, product_page_url, picture((BLOCK, None)), person=False)
    splitting(settings)
    things_are(fake_model, thing("mug", BLOCK))
    every = photo_pieces.shop_photos(job)
    listed = iter([every[:1], every, every, every])
    # The first listing sees one photo; the others are added (and their own runs skip, the
    # lock being held) while it is split.
    monkeypatch.setattr(photo_pieces, "shop_photos", lambda _: next(listed, every))

    tasks.split_shop_photos(str(job.pk))

    assert sorted(asked["photo"] for asked in handoffs(LIST)) == [i.number for i in every]


def test_nothing_is_split_without_a_fal_key(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    in_chat(producer, fake_model, product_page_url, picture((BLOCK, None)), person=False)

    told, _ = made(producer, fake_model, place_and_light=NECK, **ON)

    assert told.startswith("Started fitting")
    assert not handoffs(LIST) and not fake_model.cuts_sent
    assert not recorded(api, producer.session_id, kind=notices.PHOTO_SPLIT_FAILED.name)
