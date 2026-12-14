"""use_shop_photo with real_product_in_scene (spec #1640 part 7): the Producer names a shop
photo and writes the whole scene, people included; code lays the product (at its true size by
the frame when its real size is known), the picture model draws the scene around it, and code
pastes the photo's own pixels of the product back over the model's copy.

The picture model is faked by a drawing made here from the canvas it is sent (the first
picture): the place is a smooth gradient and the product is the canvas's own copy. The cut-out
model is the test suite's colour stand-in; the finder that boxes the product in a worn photo is
scripted per test."""

import io
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import PIL.Image
import PIL.ImageFilter
import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents.one_agent_pictures import UseShopPhoto
from agents.scene_agent import new_place_photo, small_in_frame
from agents.scene_agent.picture_check import REAL_PRODUCT
from agents.scene_agent.silent import PhotoFit
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import body_measure, library, new_place, notices, product_cut_out, product_guides
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Job, ProducedItem, Product
from jobs.plan_form import PHOTO_DETAIL_FACT
from jobs.tiny_product import VIDEO_FACT

from .conftest import ScriptedProducer, StandInCutOut, handoffs, recorded, results_of
from .test_one_agent_scene_pictures import recent_results
from .test_scene_pictures import PICTURE_PASSES
from .test_use_shop_photo_new_place import (
    PLACE,
    drawn_around,
    plain_photo,
    plain_photo_in_chat,
    printed,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

ON = {"real_product_in_scene": True, "sharpen": False}
NECK = "A woman's neck and collarbones by a window, soft daylight from the left."
WHITE = (255, 255, 255)
SKIN = (200, 160, 130)


def drawn_with_people(pictures: Sequence[bytes]) -> bytes:
    """The picture model keeps the canvas's product where it lies and draws a smooth place
    around it, whatever people pictures come after the canvas."""
    return drawn_around(pictures[:1])


def in_chat(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    link: str,
    content: bytes,
    *,
    alone: str = "yes",
    mm: float | None = None,
    person: bool = True,
) -> Job:
    """A chat whose plan is written, library photo 2 `content` labelled `alone`, the product's
    real size `mm`, and scene 1 showing a cast member with a portrait when `person`."""
    plain_photo_in_chat(producer, fake_model, link, content, alone=alone)
    fake_model.draws(new_place.PURPOSE, drawn_with_people)
    job = Job.objects.get()
    Product.objects.filter(pk=job.product_id).update(longest_side_mm=mm)
    if person:
        job.cast = [{"name": "Mia", "looks": "Short dark hair.", "gender": "woman", "voice": ""}]
        job.save(update_fields=["cast"])
        job.scenes.filter(number=1).update(people=["Mia"])
        job.produced.create(
            kind=ProducedItem.Kind.PORTRAIT,
            cast_name="Mia",
            file=file_store.save("portrait.png", plain_photo(400)),
        )
    return Job.objects.get()


def used(producer: ScriptedProducer, scene: int = 1, **boxes: object) -> str:
    producer.told(
        "Put the real product in the scene.",
        ("use_shop_photo", {"scene": scene, "library_item": 2} | boxes),
        "The photo is being placed.",
    )
    return results_of("use_shop_photo")[-1]


def made(
    producer: ScriptedProducer, fake_model: FakeModel, scene: int = 1, **boxes: object
) -> tuple[str, str]:
    told = used(producer, scene, **boxes)
    producer.steps.run_next()
    return told, recent_results(fake_model)[-1].text


def picture_of(scene: int = 1) -> ProducedItem:
    return ProducedItem.objects.filter(
        kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=scene
    ).latest("pk")


def ruling_of(scene: int = 1) -> dict[str, Any]:
    ruling = picture_of(scene).ruling
    assert isinstance(ruling, dict)
    return ruling


def refused(reason: str) -> str:
    """What the Producer reads for a refusal of the call."""
    return f"Refused: {reason} Nothing was done."


def nothing_started(producer: ScriptedProducer) -> bool:
    return not producer.steps.held and not handoffs(new_place.PURPOSE)


def busy_photo(size: int = 1200) -> bytes:
    """The product (a printed block) alone on a busy, textured background."""
    rng = np.random.default_rng(3)
    photo = rng.integers(60, 120, size=(size, size, 3), dtype=np.uint8)
    top, bottom = size // 4, size * 3 // 4
    photo[top:bottom, size * 3 // 10 : size * 7 // 10] = printed(bottom - top, size * 4 // 10)
    out = io.BytesIO()
    PIL.Image.fromarray(photo).save(out, format="PNG")
    return out.getvalue()


def block_mask(picture: PIL.Image.Image) -> np.ndarray:
    """The cut-out of busy_photo: the printed block only."""
    width, height = picture.size
    mask = np.zeros((height, width), np.uint8)
    mask[height // 4 : height * 3 // 4, width * 3 // 10 : width * 7 // 10] = 255
    return mask


def worn_photo(size: int = 2400, part: int = 300) -> bytes:
    """The product's main part (a printed block `part` px square) in the middle of a big photo,
    worn: a patch of skin far from it, which the cut around the product leaves out."""
    photo = np.full((size, size, 3), WHITE, np.uint8)
    start = (size - part) // 2
    photo[start : start + part, start : start + part] = printed(part, part)
    photo[size - size // 8 :, : size // 4] = SKIN
    out = io.BytesIO()
    PIL.Image.fromarray(photo).save(out, format="PNG")
    return out.getvalue()


def the_part_is_boxed(fake_model: FakeModel, size: int = 2400, part: int = 300) -> None:
    start = (size - part) / 2 / size
    end = start + part / size
    fake_model.answer_unscripted(
        product_guides.PURPOSE,
        lambda _: {"box": {"left": start, "top": start, "right": end, "bottom": end}},
    )


NOT_FOUND = {"box": {"left": 0, "top": 0, "right": 0, "bottom": 0}}


# --- the main case -----------------------------------------------------------------------


def test_the_real_product_is_pasted_into_a_scene_with_a_person(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    cut_out: StandInCutOut,
) -> None:
    cut_out.answer = block_mask
    job = in_chat(producer, fake_model, product_page_url, busy_photo(), mm=20)

    told, answer = made(producer, fake_model, place_and_light=NECK, frame_shows_cm=5, **ON)

    assert told.startswith("Started fitting")
    assert "Code laid the product 432 px long: its real 20 mm in a frame showing 5 cm." in told
    (drawing,) = handoffs(new_place.PURPOSE)
    prompt = drawing["prompt"]
    assert new_place.NO_PEOPLE.strip() not in prompt
    assert new_place_photo.scale_line(5) in prompt
    assert (
        "Image 2: the face and appearance of Mia (a woman), who is in the scene; take only the "
        "person from it." in prompt
    )
    (call,) = ModelCall.objects.filter(purpose=new_place.PURPOSE)
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    assert call.handoff["pictures"][1:] == [portrait.file]

    picture = picture_of()
    which = answer.index(
        "The product in this picture is library photo 2's own pixels, pasted by code over the "
        "picture model's copy, where the model drew it"
    )
    assert which < answer.index("Starting picture ")
    assert f" {small_in_frame.TURNING_FACT}" in answer
    assert small_in_frame.SMALL_REAL_PRODUCT_FACT not in answer
    ruling = ruling_of()
    assert ruling[REAL_PRODUCT] is True
    assert ruling["picture_height_px"] == FRAME_HEIGHT
    assert ruling["product_height_px"] == pytest.approx(432, abs=3)
    assert f'"{REAL_PRODUCT}"' not in answer
    form = picture.sent["form"]  # type: ignore[index]
    assert form["matrix"] and form["body_mask"] and form["pasted_photo"]
    assert form["in_scene"] is True
    assert form["match_scenes"] == []
    for key in ("pasted_scale", "warp", "sized", "true_scale", "body_size", "body_box", "found"):
        assert key in form
    assert new_place_photo.holds_paste(picture)
    # Pasted: the product's pixels in the frame are the photo's printed block, not grey.
    left, top, right, bottom = form["body_box"]
    with PIL.Image.open(io.BytesIO(file_store.read(picture.file))) as opened:
        pixels = np.asarray(opened.convert("RGB"))
    assert pixels.shape == (FRAME_HEIGHT, FRAME_WIDTH, 3)
    middle = pixels[(top + bottom) // 2, (left + right) // 2]
    assert not (middle == new_place.GREY).all()


def test_the_person_measure_and_the_size_are_handed_to_the_core_flow(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo(), mm=20)
    making = new_place.make
    given: dict[str, Any] = {}

    def spied(*args: Any, **kwargs: Any) -> new_place.NewPlace:
        given.update(kwargs)
        result = making(*args, **kwargs)
        # What the size step measured of the person is kept with the picture.
        return new_place.NewPlace(**{**result.__dict__, "person": {"neck_px": 300}})

    monkeypatch.setattr(new_place, "make", spied)

    made(producer, fake_model, place_and_light=NECK, frame_shows_cm=25, **ON)

    assert given["mm"] == 20
    assert given["true_size"] is True
    assert given["no_people"] is False
    assert given["measure_person"] is not None
    assert given["measure_person"].func is body_measure.person_scale
    assert picture_of().sent["form"]["body_size"] == {"neck_px": 300}  # type: ignore[index]


def test_the_which_product_line_leads_the_answer_when_the_copy_cannot_be_lined_up(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())

    def elsewhere(_: Sequence[bytes]) -> bytes:
        out = io.BytesIO()
        PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (90, 120, 150)).save(out, "PNG")
        return out.getvalue()

    fake_model.draws(new_place.PURPOSE, elsewhere)
    fake_model.answer_unscripted("find_copy_in_drawing", lambda _: {"found": False})

    _, answer = made(producer, fake_model, place_and_light=NECK, **ON)

    assert (
        "ready. The product in this picture is the picture model's copy of library photo 2, not "
        "the photo's own pixels: code couldn't line the two up. Starting picture "
    ) in answer
    picture = picture_of()
    assert REAL_PRODUCT not in (picture.ruling or {})
    assert not new_place_photo.holds_paste(picture)


# --- refusals before anything is paid, in order ------------------------------------------


def test_a_photo_whose_product_is_cut_off_at_its_top_is_pasted(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo(tall=True))

    told, _ = made(producer, fake_model, place_and_light=NECK, photo_width=40, **ON)

    assert told.startswith("Started fitting")
    assert new_place_photo.holds_paste(picture_of())


def test_a_worn_photo_the_cut_out_cannot_find_is_refused_before_any_paid_call(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, worn_photo(), alone="no")
    fake_model.answer_unscripted(product_guides.PURPOSE, lambda _: NOT_FOUND)

    answer = used(producer, place_and_light=NECK, **ON)

    assert answer == refused(NOT_IN_SCENE.format(number=2))
    assert nothing_started(producer)


def test_match_scenes_without_the_box_is_refused(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo(), person=False)

    answer = used(producer, place_and_light=PLACE, match_scenes=[2])

    assert answer == refused(
        "match_scenes is used only with real_product_in_scene. Turn that on, or leave "
        "match_scenes empty."
    )
    assert nothing_started(producer)


@pytest.mark.parametrize(
    ("scenes", "refusal"),
    [
        ([2, 3, 4], "Name at most 2 scenes in match_scenes."),
        ([1], "match_scenes names other scenes of this ad, not this one."),
        ([2, 2], "Name each scene in match_scenes once."),
        (
            [9],
            "match_scenes can't use scene 9: the ad has no scene 9. Name a scene with a current "
            "starting picture, or leave it out.",
        ),
        (
            [2],
            "match_scenes can't use scene 2: scene 2 has no starting picture yet. Name a scene "
            "with a current starting picture, or leave it out.",
        ),
    ],
)
def test_match_scenes_that_cannot_be_matched_is_refused(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    scenes: list[int],
    refusal: str,
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())

    answer = used(producer, place_and_light=NECK, match_scenes=scenes, **ON)

    assert answer == refused(refusal)
    assert nothing_started(producer)


def test_match_scenes_naming_an_out_of_date_picture_gives_the_reason(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = in_chat(producer, fake_model, product_page_url, plain_photo())
    made(producer, fake_model, scene=2, place_and_light=PLACE, **ON)
    job.scenes.filter(number=2).update(on_screen="person")

    answer = used(producer, place_and_light=NECK, match_scenes=[2], **ON)

    assert answer.startswith(
        "Refused: match_scenes can't use scene 2: scene 2's starting picture is out of date: "
        "the plan's on_screen changed since it was made. Name a scene"
    )


def test_a_call_without_place_words_is_refused(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = in_chat(producer, fake_model, product_page_url, plain_photo())
    job.scenes.filter(number=1).update(product_setting="")

    answer = used(producer, **ON)

    assert answer == refused(
        "Library photo 2 is put in a scene drawn around the real product. Write the "
        "scene in place_and_light, or give the scene a product_setting."
    )
    assert nothing_started(producer)


def test_a_plain_photo_without_place_words_gets_the_same_refusal(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = in_chat(producer, fake_model, product_page_url, plain_photo(), person=False)
    job.scenes.filter(number=1).update(product_setting="")

    answer = used(producer)

    assert answer.startswith("Refused: Library photo 2 is put in a scene drawn around")


def test_a_blank_frame_shows_cm_is_refused_when_the_size_is_known(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo(), mm=20)

    answer = used(producer, place_and_light=NECK, **ON)

    assert answer == refused(
        "Give frame_shows_cm: how many centimetres of the real scene the frame's width "
        "shows where the product is (a neck and collarbones about 25, head and shoulders about "
        "45). Code lays the real product at the size its 20 mm make at that framing."
    )
    assert nothing_started(producer)


# --- matched scenes ----------------------------------------------------------------------


def test_a_matched_scenes_picture_is_sent_after_the_portraits(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = in_chat(producer, fake_model, product_page_url, plain_photo())
    made(producer, fake_model, scene=2, place_and_light=PLACE, **ON)
    other = picture_of(2)

    made(producer, fake_model, place_and_light=NECK, match_scenes=[2], **ON)

    call = ModelCall.objects.filter(purpose=new_place.PURPOSE).order_by("-created_at").first()
    assert call is not None
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    assert call.handoff["pictures"][1:] == [portrait.file, other.file]
    assert (
        "Image 3: scene 2's picture, another shot of this ad: keep the same people, their "
        "clothes and hair, the room and the light; don't copy its framing, its pose or its "
        "product." in call.handoff["prompt"]
    )
    assert picture_of().sent["form"]["match_scenes"] == [2]  # type: ignore[index]


# --- a worn or held photo ----------------------------------------------------------------


def test_a_worn_photo_is_cut_around_the_product(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = in_chat(producer, fake_model, product_page_url, worn_photo(), alone="no")
    the_part_is_boxed(fake_model)
    library_file = job.product.library.get(number=2).file

    made(producer, fake_model, place_and_light=NECK, **ON)

    assert ModelCall.objects.filter(purpose=product_guides.PURPOSE).count() == 1
    picture = picture_of()
    pasted = picture.sent["form"]["pasted_photo"]  # type: ignore[index]
    with PIL.Image.open(io.BytesIO(file_store.read(pasted))) as cut:
        # Three times the main part's longer side, around it: no skin comes along.
        assert cut.size == (900, 900)
        assert not (np.abs(np.asarray(cut.convert("RGB"), np.int16) - SKIN).max(axis=2) < 3).any()
    assert product_cut_out.saved_box(pasted) == pytest.approx((1 / 3, 1 / 3, 2 / 3, 2 / 3))
    (photo,) = picture.sent["photos"]  # type: ignore[index]
    assert photo["original_file"] == library_file

    # A second call pays for no second find.
    made(producer, fake_model, place_and_light=NECK, **ON)
    assert ModelCall.objects.filter(purpose=product_guides.PURPOSE).count() == 1


def tall_photo(width: int = 600, height: int = 1200) -> bytes:
    """A product taller than the photo is wide (a serving board), whole in a portrait photo
    that is not a plain background: rows 200 to 1000, columns 150 to 450."""
    photo = np.full((height, width, 3), WHITE, np.uint8)
    photo[200:1000, 150:450] = printed(800, 300)
    out = io.BytesIO()
    PIL.Image.fromarray(photo).save(out, format="PNG")
    return out.getvalue()


def test_a_product_taller_than_its_photo_is_wide_is_cut_whole_and_pasted(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, tall_photo(), alone="no")
    fake_model.answer_unscripted(
        product_guides.PURPOSE,
        lambda _: {"box": {"left": 0.25, "top": 1 / 6, "right": 0.75, "bottom": 5 / 6}},
    )

    told, _ = made(producer, fake_model, place_and_light=NECK, **ON)

    assert told.startswith("Started fitting")
    pasted = picture_of().sent["form"]["pasted_photo"]  # type: ignore[index]
    with PIL.Image.open(io.BytesIO(file_store.read(pasted))) as cut:
        # Three times the product is more than the photo: the cut is the whole photo, not a
        # 600 px square that chops the product's top and bottom.
        assert cut.size == (600, 1200)
    assert product_cut_out.saved_box(pasted) == pytest.approx((0.25, 1 / 6, 0.75, 5 / 6))


def test_a_worn_photo_whose_product_is_not_found_is_refused(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, worn_photo(), alone="no")
    fake_model.answer_unscripted(product_guides.PURPOSE, lambda _: NOT_FOUND)

    answer = used(producer, place_and_light=NECK, **ON)

    assert answer.startswith("Refused: Library photo 2 can't put the real product in the scene")
    assert nothing_started(producer)


def test_a_worn_photo_that_failed_the_on_screen_check_is_pasted_and_the_finding_told(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = in_chat(producer, fake_model, product_page_url, worn_photo(), alone="no")
    the_part_is_boxed(fake_model)
    job.product.library.filter(number=2).update(on_screen="no", on_screen_note="It is blurred.")

    told, _ = made(producer, fake_model, place_and_light=NECK, **ON)

    assert told.startswith("Started fitting")
    assert (
        "The on-screen check found this about library photo 2, whose real product is pasted "
        "as it is: It is blurred."
    ) in told
    assert new_place_photo.holds_paste(picture_of())


def test_a_failed_find_in_a_worn_photo_is_recorded(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, fake_model, product_page_url, worn_photo(), alone="no")

    def fails(_: object) -> dict[str, Any]:
        raise RuntimeError("the finder is down")

    fake_model.answer_unscripted(product_guides.PURPOSE, fails)

    answer = used(producer, place_and_light=NECK, **ON)

    assert answer.startswith("Refused: Library photo 2 can't put the real product in the scene")
    [(_, text)] = recorded(api, session_id, kind=notices.IN_SCENE_PHOTO_FAILED.name)
    assert text.startswith("Finding the product in library photo 2 to cut a worn or held photo")


def test_a_photo_the_cut_out_fails_on_is_refused_and_recorded(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    cut_out: StandInCutOut,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())

    def fails(_: PIL.Image.Image) -> np.ndarray:
        raise RuntimeError("out of memory")

    cut_out.answer = fails

    answer = used(producer, place_and_light=NECK, **ON)

    assert answer.startswith("Refused: Library photo 2 can't put the real product in the scene")
    [(_, text)] = recorded(api, session_id, kind=notices.IN_SCENE_PHOTO_FAILED.name)
    assert "couldn't be cut out for the real product in the scene" in text


# --- the detail check's refusal ----------------------------------------------------------


def test_the_detail_refusal_offers_a_narrower_width(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo(300))

    answer = used(producer, place_and_light=NECK, **ON)

    assert answer.startswith(
        "Refused: Library photo 2 would give 300 real pixels across the frame at 100 percent "
        "of its width. A starting picture needs 400. Laid at 75 percent of the frame's width or "
        "less in photo_width, it keeps 400. Or use this photo as a drawing reference with "
        "draw_scene_picture."
    )


def test_the_detail_refusal_offers_widths_under_30_with_the_box_on(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo(100))

    answer = used(producer, place_and_light=NECK, **ON)

    assert "Laid at 25 percent of the frame's width or less in photo_width, it keeps 400." in (
        answer
    )


def test_the_detail_refusal_says_how_tall_a_worn_photos_cut_lays_the_product(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, worn_photo(600, 100), alone="no")
    the_part_is_boxed(fake_model, 600, 100)

    answer = used(producer, place_and_light=NECK, **ON)

    assert (
        "it keeps 400. This worn or held photo is laid as a cut around the product: at 100 "
        "percent its main part is about 360 px tall; at 75 percent about 270 px. Or use"
    ) in answer


def test_the_detail_refusal_at_true_size_names_a_wider_framing(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo(300), mm=20)

    answer = used(producer, place_and_light=NECK, frame_shows_cm=3, **ON)

    # At its true size the 150 px product is 720 px long: the photo is laid wider than the
    # frame, so its 300 px spread over 133 percent of the frame's width.
    assert (
        "Library photo 2 would give 225 real pixels across the frame at 133 percent of its "
        "width. A starting picture needs 400. Code laid it at its true size for frame_shows_cm "
        "3; with frame_shows_cm 6 or more it keeps 400. Or use"
    ) in answer
    assert "photo_width" not in answer


# --- the check's verdict on pasted real pixels -------------------------------------------


def unlike(fake_model: FakeModel, *, physics: bool = True) -> None:
    fake_model.answer_unscripted(
        "check_scene_picture",
        lambda _: {
            **PICTURE_PASSES,
            "product_same": {"passes": False, "says": "The clasp is a different shape."},
            "physics": {"passes": physics, "says": "Fine." if physics else "It floats."},
        },
    )


def test_a_pasted_product_is_not_failed_for_looking_unlike_its_photos(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())
    unlike(fake_model)

    made(producer, fake_model, place_and_light=NECK, **ON)

    ruling = ruling_of()
    assert ruling["status"] == "passed"
    assert ruling["answers"]["product_same"] == {
        "passes": True,
        "says": "Passed by code: the product is the shop photo's own pixels pasted over the "
        "model's copy. The check had said: The clasp is a different shape.",
    }


def test_another_failing_answer_still_fails_a_pasted_picture(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())
    unlike(fake_model, physics=False)

    made(producer, fake_model, place_and_light=NECK, **ON)

    ruling = ruling_of()
    assert ruling["status"] == "failed"
    assert ruling["answers"]["product_same"]["passes"] is True
    assert ruling["answers"]["physics"]["passes"] is False


# --- notices -----------------------------------------------------------------------------


def test_a_stand_in_paste_is_recorded(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    session_id: str,
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())
    making = new_place.make

    def stand_in(*args: Any, **kwargs: Any) -> new_place.NewPlace:
        result = making(*args, **kwargs)
        return new_place.NewPlace(
            **{
                **result.__dict__,
                "found": f"{new_place.STAND_IN}, after: no copy found",
                "loose": "the model's copy was covered",
            }
        )

    monkeypatch.setattr(new_place, "make", stand_in)

    made(producer, fake_model, place_and_light=NECK, **ON)

    [(_, text)] = recorded(api, session_id, kind=notices.NEW_PLACE_STAND_IN.name)
    assert text.startswith("Scene 1: library item 2: the model's copy was covered (pasted over")


# --- the boxes as the Producer reads them -------------------------------------------------


IN_SCENE_FACT = (
    "real_product_in_scene puts the shop's real product into a scene the picture model "
    "draws around it, people allowed: code cuts the product out of a shop photo (the "
    "product alone on any background, or worn or held: then only the product is cut, "
    "without skin, fingers or the chain), lays it in the frame at the size "
    "frame_shows_cm makes (photo_width when the product's real size is unknown), where "
    "photo_middle and photo_across say and turned by photo_turn, the picture model "
    "draws the scene you write in place_and_light around it, and code pastes the "
    "photo's own pixels of the product's solid body back over the model's copy. A "
    "chain, cord or strap is drawn by the model so it fits the scene, and so are the "
    "person, the hands, the pose, the place and the light. So the photo's pose, chain "
    "length and who wears it do not matter: it fits any shot that sees the product's "
    "main part from the same side as the photo does, people and hands included: a "
    "pendant on a neck, a bottle on a table, a box handed over, a board held up, a tool "
    "in use. A hand may hold the product: the picture model draws the fingers gripping "
    "it at its edges, and where the drawing differs widely from the photo (fingers in "
    "front) code keeps the drawing. A big product can be laid bigger than the frame "
    "(photo_width over 100) so the frame shows only the part you place in it. The "
    "picture model sees the cast portraits and, for scenes named in match_scenes, those "
    "shots' current pictures, so people, clothes, hair, room and light stay matched to "
    "other shots of the ad by naming them there. The pasted product keeps its photo's "
    "angle, light and reflections: a polished product shows the place it was "
    "photographed in, a product photographed at an angle stays at that angle, and light "
    "that changes its colour (warm light making silver look gold) gives a wrong-colour "
    "product. So for a shot on a person, a photo of the product straight-on in plain "
    "light (a white or studio background, a size chart's product picture) pastes "
    "cleanly, and one taken at an angle or outdoors comes out turned or pale. Whether a "
    "shop photo is sharp enough for the size the product is laid at is measured by "
    "use_shop_photo when it is called, not by eye: a refusal costs nothing and gives "
    "the numbers and the widest size that keeps the line. A small product laid small in "
    "the frame needs few pixels, so how small the product looks in the photo does not "
    "tell. Things may lie on a pasted product or be held in front of it (wool on a "
    "carder's pins, food on a board, a hand): code pastes the real product only where "
    "it is still seen and keeps them as drawn, so something covering part of it is no "
    "reason to draw it."
)
HAND_CONTACT_FACT = (
    "The video model makes up any contact the starting picture does not show (a hand "
    "drawn behind a piece it is meant to take ends up grabbing through it), so write a "
    "hand that holds or is about to move the product already touching it from the "
    "camera's side: fingers and thumbs on its front near the edges, or closed on the "
    "near edge of the piece it takes. Code has the picture model redraw such a hand "
    "that way after the paste."
)
NOT_IN_SCENE = (
    "Library photo {number} can't put the real product in the scene: it needs a photo "
    "whose product the cut-out finds (alone, worn or held). Choose such a photo, or "
    "leave real_product_in_scene off."
)
PHOTO_ACROSS = (
    "Only with real_product_in_scene: where the photo's middle sits, in percent of the "
    "frame's width from the left (default 50, from -100 to 200). Up to photo_width 100 "
    "the photo stays inside the frame; wider, the frame shows only the part of the "
    "product photo_across and photo_middle put in it (a part view of a big product: "
    "code cuts the rest)."
)
PHOTO_TURN = (
    "Only with real_product_in_scene: degrees the real product is turned in the "
    "picture's plane, counter-clockwise (default 0, -180 to 180): a box tilted in a "
    "hand, a board leaning. It turns only in the picture's plane: the product keeps the "
    "side the photo shows."
)
PHOTO_WIDTH = (
    "For a plain photo or real_product_in_scene: how much of the frame's width the "
    "photo takes, in percent (30-100, from 5 to 300 with real_product_in_scene, where "
    "over 100 lays a big product bigger than the frame so only a part of it shows; "
    "default 100). With real_product_in_scene and a product whose real size is known, "
    "frame_shows_cm sets the size and this box is not used. Otherwise it sets how big "
    "the product is in the picture: the product takes the share of the photo's width it "
    "takes in the photo. Narrower leaves more room for the place around the product and "
    "holds more of the photo's own pixels across the frame. A photo whose product "
    "reaches its left or right edge takes the full width. "
)
PHOTO_MIDDLE = (
    "For a plain photo or real_product_in_scene: where the photo's middle sits, in "
    "percent of the frame's height from the top (default 50). With "
    "real_product_in_scene from -100 to 200: a middle outside 0-100 puts part of the "
    "product outside the frame."
)


def test_the_boxes_and_facts_read_as_the_spec_gives_them() -> None:
    fields = PhotoFit.model_fields
    assert new_place_photo.IN_SCENE_FACT == IN_SCENE_FACT
    assert new_place_photo.HAND_CONTACT_FACT == HAND_CONTACT_FACT
    assert new_place_photo.NOT_IN_SCENE == NOT_IN_SCENE
    assert PHOTO_DETAIL_FACT in IN_SCENE_FACT
    assert fields["real_product_in_scene"].description == (
        f"{IN_SCENE_FACT} Write the whole scene, people included, in "
        "place_and_light. A picture holding the real product small in the frame (under 4.5% of "
        "its height) keeps it on film only pinned: the video model redraws a small product's "
        "small parts within a second unless the clip's last frame is pinned to a close picture "
        "made from the real product (end_picture, or show_close_frame with its close_frame and "
        "a push in). Big in the frame it films either way."
    )
    assert fields["photo_across"].description == PHOTO_ACROSS
    assert fields["photo_turn"].description == PHOTO_TURN
    assert fields["photo_width"].description == (
        f"{PHOTO_WIDTH}{new_place_photo.CUT_WIDTH_FACT} {VIDEO_FACT}"
    )
    assert fields["photo_middle"].description == PHOTO_MIDDLE
    assert fields["frame_shows_cm"].description == new_place_photo.FRAME_CM_FACT
    assert "about a third of the cut" in new_place_photo.CUT_WIDTH_FACT
    assert str(fields["place_and_light"].description).startswith(
        "For a plain photo or real_product_in_scene: the scene drawn around the real product"
    )
    assert str(fields["place_and_light"].description).endswith(
        f"{new_place_photo.FACT} {HAND_CONTACT_FACT}"
    )
    assert str(fields["match_scenes"].description).startswith(
        "Only with real_product_in_scene: one or two other scenes"
    )
    assert f"{new_place_photo.FACT} {new_place_photo.IN_SCENE_FACT}" in str(UseShopPhoto.__doc__)


def test_a_tall_cuts_product_height_counts_the_cuts_own_shape() -> None:
    cut = file_store.save("in-scene/photo-2.png", tall_photo())
    product_cut_out.remember_box(cut, (0.25, 1 / 6, 0.75, 5 / 6))
    original = cast(library.LibraryEntry, SimpleNamespace(number=2, file=cut, alone="no"))

    # Laid half the frame's width, the 600 x 1200 cut is a whole frame's width tall; the
    # product is two thirds of that.
    assert new_place_photo.cut_product_height(original, 0.5) == round(2 / 3 * FRAME_WIDTH)


# --- laying at true size by the frame (pure, on a photo file) -----------------------------


def entry(content: bytes) -> library.LibraryEntry:
    """Library photo 2 of the product alone, at a stored file: all the laying reads."""
    return cast(
        library.LibraryEntry,
        SimpleNamespace(number=2, file=file_store.save("photo.png", content), alone="yes"),
    )


def laid_lines(frame_cm: float, *, mm: float = 20, width: int | None = None) -> tuple[str, ...]:
    # The product (the printed block) is 600 px long in a 1200 px photo: 400 rows by 480.
    laid = new_place_photo.true_size_laying(entry(plain_photo()), mm, frame_cm, width, None)
    assert laid is not None
    assert laid.frame_cm is not None
    return laid.changed


def test_a_normal_framing_lays_the_product_at_its_true_length() -> None:
    assert laid_lines(25) == (
        "Code laid the product 86 px long: its real 20 mm in a frame showing 25 cm.",
    )


def test_a_close_framing_lays_the_photo_wider_than_the_frame_at_the_true_length() -> None:
    # The 600 px product at 720 px needs the 1200 px photo laid 1440 px wide.
    assert laid_lines(3) == (
        "Code laid the product 720 px long: its real 20 mm in a frame showing 3 cm.",
    )


def test_a_framing_too_close_lays_the_photo_at_most_300_percent_and_says_so() -> None:
    changed = laid_lines(3, mm=50)
    # As the prototype does: the product's length stops at the frame's width.
    assert (
        changed[0] == "Code laid the product 1080 px long: its real 50 mm in a frame showing 3 cm."
    )
    assert changed[1] == (
        "At this framing the real product would be 1800 px long, more than the photo laid at "
        "300% of the frame's width gives, so it is laid at that."
    )


def test_a_framing_too_far_lays_the_product_at_6_px() -> None:
    changed = laid_lines(400, mm=1)
    assert "At this framing the real product would be under 6 px, so code laid it at 6 px." in (
        changed
    )
    assert (
        "At this framing the real product is only 6 px long, so its design can't show; a "
        "closer framing (fewer cm) shows it." in changed
    )


def test_a_small_product_in_the_frame_is_said_to_hide_its_design() -> None:
    changed = laid_lines(200)
    assert changed == (
        "Code laid the product 11 px long: its real 20 mm in a frame showing 200 cm.",
        "At this framing the real product is only 11 px long, so its design can't show; a "
        "closer framing (fewer cm) shows it.",
    )


def test_a_frame_shows_cm_out_of_range_is_clamped_and_said() -> None:
    changed = laid_lines(1)
    assert changed[0] == (
        "Code set frame_shows_cm to 3: a frame's width shows between 3 and 400 cm of a real scene."
    )


def test_a_photo_width_given_with_frame_shows_cm_is_not_used() -> None:
    changed = laid_lines(25, width=60)
    assert changed[-1] == "photo_width was not used: frame_shows_cm sets the size."


def test_the_scale_line_names_the_largest_adult_parts_that_fit() -> None:
    assert new_place_photo.scale_line(25) == (
        " The frame's width shows about 25 cm of the real scene, so these parts of an adult "
        "span this much of the frame's width: head (about 15 cm) about 60%; neck (about 11 cm) "
        "about 44%; hand across the palm (about 8 cm) about 32%. Draw every person, hand and "
        "face at that scale, and keep the product exactly the size and place it has on the "
        "canvas: that is its real size."
    )
    assert "fingertip (about 1.6 cm) about 160%" in new_place_photo.scale_line(1)


# --- laid anywhere, wider than the frame, turned (spec #1688 part 6.3, 6.4) ---------------


def pasted_pixels(picture: ProducedItem) -> np.ndarray:
    with PIL.Image.open(io.BytesIO(file_store.read(picture.file))) as opened:
        return np.asarray(opened.convert("RGB"))


def test_the_product_laid_left_of_the_middle_is_pasted_there(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())

    told, _ = made(
        producer, fake_model, place_and_light=NECK, photo_width=40, photo_across=20, **ON
    )

    assert told.startswith("Started fitting")
    picture = picture_of()
    form = picture.sent["form"]  # type: ignore[index]
    # 432 px wide, its middle at 20% of the frame's width: the left edge of the frame.
    assert form["placed"][:3] == [0, 744, 432]
    assert new_place_photo.holds_paste(picture)
    left, _, right, _ = form["body_box"]
    assert (left + right) / 2 < FRAME_WIDTH / 2 - 200


def test_a_product_laid_wider_than_the_frame_shows_only_a_part_of_it_pasted(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())

    told, _ = made(
        producer, fake_model, place_and_light=NECK, photo_width=180, photo_across=30, **ON
    )

    assert told.startswith("Started fitting")
    picture = picture_of()
    form = picture.sent["form"]  # type: ignore[index]
    assert form["placed"] == [-648, -12, 1944, 1944]
    assert new_place_photo.holds_paste(picture)
    pixels = pasted_pixels(picture)
    # The printed block runs from x = -65 to 713 in the frame: its right part is shown.
    assert not (pixels[960, 300] == new_place.GREY).all()
    assert (np.abs(pixels[960, 900].astype(int) - pixels[960, 1000].astype(int)) < 30).all()


def test_a_turned_product_is_pasted_turned_from_the_upright_photos_cut_out(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    cut_out: StandInCutOut,
) -> None:
    cut_out.answer = block_mask
    in_chat(producer, fake_model, product_page_url, busy_photo())

    told, _ = made(producer, fake_model, place_and_light=NECK, photo_width=60, photo_turn=25, **ON)

    assert told.startswith("Started fitting")
    picture = picture_of()
    assert new_place_photo.holds_paste(picture)
    form = picture.sent["form"]  # type: ignore[index]
    matrix = np.asarray(form["matrix"], np.float64)
    pasted = form["pasted_photo"]
    with PIL.Image.open(io.BytesIO(file_store.read(pasted))) as turned:
        assert turned.size != (1200, 1200)
    # The cut-out model ran on the upright photo, never on the turned one: its cut-out is the
    # upright one's, turned with it.
    assert cut_out.sizes.count((1200, 1200)) == 1
    assert turned.size not in cut_out.sizes
    # The pasted photo is the turned one, laid as wide as asked across its turned width.
    assert form["placed"][2] == pytest.approx(0.6 * FRAME_WIDTH * turned.size[0] / 1200, abs=1)
    # Lined up where it was laid: the paste's scale is the turned photo's laid scale.
    laid_scale = form["placed"][2] / turned.size[0]
    assert np.hypot(matrix[0][0], matrix[1][0]) == pytest.approx(laid_scale, rel=0.05)


def test_a_shop_photo_that_failed_the_on_screen_check_is_fitted_as_the_shot_and_told(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = in_chat(producer, fake_model, product_page_url, worn_photo(1200, 300), alone="no")
    job.product.library.filter(number=2).update(on_screen="no", on_screen_note="It is blurred.")

    told = used(producer, method="crop", sharpen=False)

    assert told.startswith("Started fitting")
    assert (
        "The on-screen check found this about library photo 2, used as the shot itself: "
        "It is blurred."
    ) in told


# --- laying, pure ------------------------------------------------------------------------


def laying_of(**boxes: Any) -> new_place_photo.Laying:
    laid = new_place_photo.laying(entry(plain_photo()), **boxes)
    assert laid is not None
    return laid


IN = new_place_photo.LEAST_WIDTH_IN_SCENE


@pytest.mark.parametrize(
    ("asked", "percent", "line"),
    [
        (400, 300, "Code set photo_width to 300."),
        (2, 5, "Code set photo_width to 5."),
        (180, 180, ""),
    ],
)
def test_the_width_in_a_scene_is_clamped_to_5_to_300(asked: int, percent: int, line: str) -> None:
    laid = laying_of(width=asked, middle=None, least=IN)
    assert laid.share == percent / 100
    assert laid.changed == ((line,) if line else ())


@pytest.mark.parametrize(
    ("box", "asked", "value", "line"),
    [
        ("middle", 250, 200, "Code set photo_middle to 200."),
        ("middle", -150, -100, "Code set photo_middle to -100."),
        ("across", 250, 200, "Code set photo_across to 200."),
        ("across", -30, -30, ""),
    ],
)
def test_the_middles_in_a_scene_are_clamped_to_minus_100_to_200(
    box: str, asked: int, value: int, line: str
) -> None:
    laid = laying_of(width=60, least=IN, **{"middle": None, box: asked})
    assert (laid.centre_y if box == "middle" else laid.centre_x) == value
    assert laid.changed == ((line,) if line else ())


def test_the_turn_in_a_scene_is_clamped_and_never_said() -> None:
    assert laying_of(width=60, middle=None, least=IN, turn=400).turn == 180.0
    assert laying_of(width=60, middle=None, least=IN, turn=-25).turn == -25.0
    assert laying_of(width=60, middle=None, least=IN, turn=400).changed == ()


def test_a_plain_photo_not_asked_keeps_todays_rules_and_ignores_across_and_turn() -> None:
    laid = laying_of(width=200, middle=150, across=10, turn=30)
    assert (laid.share, laid.centre_y, laid.centre_x, laid.turn) == (1.0, 100, 50, 0.0)
    assert laid.changed == ("Code set photo_width to 100.", "Code set photo_middle to 100.")


def test_a_product_reaching_its_sides_is_widened_only_under_100() -> None:
    across = entry(plain_photo(across=True))
    narrow = new_place_photo.laying(across, 60, None, IN)
    wide = new_place_photo.laying(across, 150, None, IN)
    assert narrow is not None and narrow.share == 1.0
    assert wide is not None and wide.share == 1.5 and wide.changed == ()


def test_true_size_takes_the_middles_and_the_turn() -> None:
    laid = new_place_photo.true_size_laying(entry(plain_photo()), 20, 25, None, 250, -40, 30)
    assert laid is not None
    assert (laid.centre_y, laid.centre_x, laid.turn) == (200, -40, 30.0)
    assert "Code set photo_middle to 200." in laid.changed


# --- turning, pure -----------------------------------------------------------------------


def test_a_turned_photo_is_filled_with_its_border_colour_and_laid_as_wide() -> None:
    photo = np.full((400, 600, 3), (10, 200, 30), np.uint8)
    photo[100:300, 200:400] = (250, 250, 250)
    key = file_store.save("photo.png", png(photo))
    laid = new_place_photo.Laying(0.5, 50, (600, 400), turn=90.0)

    turned, after = new_place_photo.turned(key, laid)

    with PIL.Image.open(io.BytesIO(file_store.read(turned))) as opened:
        pixels = np.asarray(opened.convert("RGB"))
    assert pixels.shape[:2] == (600, 400)
    assert tuple(pixels[0, 0]) == (10, 200, 30)
    assert after.size == (400, 600)
    assert after.share == pytest.approx(0.5 * 400 / 600)


@pytest.mark.parametrize(
    ("turn", "box"),
    [(90.0, (0.1, 0.3, 0.3, 0.6)), (30.0, None)],
)
def test_a_worn_photos_box_is_turned_with_it(turn: float, box: tuple[float, ...] | None) -> None:
    photo = np.full((400, 400, 3), WHITE, np.uint8)
    key = file_store.save("worn.png", png(photo))
    product_cut_out.remember_box(key, (0.4, 0.1, 0.7, 0.3))
    laid = new_place_photo.Laying(0.5, 50, (400, 400), turn=turn)

    turned, _ = new_place_photo.turned(key, laid)

    got = product_cut_out.saved_box(turned)
    assert got is not None
    if box is not None:
        # A quarter turn counter-clockwise: the top band moves to the left side.
        assert got == pytest.approx(box, abs=0.01)
    else:
        # The box's corners turned 30 degrees about the middle, boxed again inside 0..1.
        side = 400 * (np.cos(np.pi / 6) + np.sin(np.pi / 6))
        corners = np.array([[0.4, 0.1], [0.7, 0.1], [0.4, 0.3], [0.7, 0.3]]) * 400 - 200
        a = np.pi / 6
        moved = corners @ np.array([[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]]).T + side / 2
        assert got == pytest.approx(
            (
                moved[:, 0].min() / side,
                moved[:, 1].min() / side,
                moved[:, 0].max() / side,
                moved[:, 1].max() / side,
            ),
            abs=0.01,
        )


def png(pixels: np.ndarray) -> bytes:
    out = io.BytesIO()
    PIL.Image.fromarray(pixels).save(out, format="PNG")
    return out.getvalue()


# --- which photos fit, pure (spec #1688 part 6.5) ----------------------------------------


def test_a_photo_of_the_product_alone_whole_in_it_fits() -> None:
    assert new_place_photo.in_scene_verdict(entry(plain_photo())) == ""


def test_a_photo_cutting_the_product_off_at_its_top_says_top() -> None:
    photo = np.full((600, 600, 3), WHITE, np.uint8)
    photo[0:300, 200:400] = printed(300, 200)
    assert new_place_photo.in_scene_verdict(entry(png(photo))) == "top"


def test_a_photo_cutting_the_product_off_at_its_bottom_says_bottom() -> None:
    photo = np.full((600, 600, 3), WHITE, np.uint8)
    photo[300:600, 200:400] = printed(300, 200)
    assert new_place_photo.in_scene_verdict(entry(png(photo))) == "bottom"


def test_a_photo_with_no_product_in_it_does_not_fit() -> None:
    blank = entry(png(np.full((600, 600, 3), WHITE, np.uint8)))
    assert new_place_photo.in_scene_verdict(blank) == "no: no product was found in it"


def test_a_worn_photo_with_no_box_does_not_fit() -> None:
    worn = cast(
        library.LibraryEntry,
        SimpleNamespace(number=2, file=file_store.save("w.png", plain_photo()), alone="no"),
    )
    assert new_place_photo.in_scene_verdict(worn) == (
        "no: the product's main part wasn't found in it"
    )


def test_a_photo_the_cut_out_fails_on_does_not_fit_and_says_why(cut_out: StandInCutOut) -> None:
    def fails(_: PIL.Image.Image) -> np.ndarray:
        raise RuntimeError("out of memory")

    cut_out.answer = fails
    assert new_place_photo.in_scene_verdict(entry(plain_photo())) == (
        "no: it couldn't be cut out (out of memory)"
    )


# --- a big shop photo lines up on a smaller copy (spec #1688 part 7.2) --------------------


def fine_photo(size: int = 3000) -> bytes:
    """A big shop photo: the product alone on white, printed with detail so fine a frame
    never shows it."""
    rng = np.random.default_rng(13)
    photo = np.full((size, size, 3), WHITE, np.uint8)
    top, bottom, left, right = size // 4, size * 3 // 4, size * 3 // 10, size * 7 // 10
    blocks = printed((bottom - top) // 8 + 1, (right - left) // 8 + 1)
    coarse = np.repeat(np.repeat(blocks, 8, axis=0), 8, axis=1)[: bottom - top, : right - left]
    coarse = coarse.astype(np.int16)
    fine = rng.integers(-70, 70, size=coarse.shape, dtype=np.int16)
    photo[top:bottom, left:right] = np.clip(coarse + fine, 1, 240).astype(np.uint8)
    out = io.BytesIO()
    PIL.Image.fromarray(photo).save(out, format="PNG")
    return out.getvalue()


def drawn_soft(pictures: Sequence[bytes]) -> bytes:
    """The picture model's copy keeps the canvas's product where it lies, drawn with a third
    of the canvas's detail."""
    with PIL.Image.open(io.BytesIO(drawn_around(pictures[:1]))) as opened:
        size = opened.size
        coarse = opened.convert("RGB").resize(
            (size[0] // 3, size[1] // 3), PIL.Image.Resampling.BILINEAR
        )
        soft = coarse.resize(size, PIL.Image.Resampling.BICUBIC).filter(
            PIL.ImageFilter.GaussianBlur(0.8)
        )
    out = io.BytesIO()
    soft.save(out, format="PNG")
    return out.getvalue()


def test_a_big_shop_photo_lines_up_on_a_smaller_copy_and_is_pasted(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, fine_photo())
    fake_model.draws(new_place.PURPOSE, drawn_soft)

    told, _ = made(producer, fake_model, place_and_light=NECK, photo_width=40, **ON)

    assert told.startswith("Started fitting")
    form = picture_of().sent["form"]  # type: ignore[index]
    assert form["lined_up"] is True
    assert form["found"].endswith("px copy of the photo")
