"""use_shop_photo on a plain shop photo puts the real product in a new place: the picture model
draws the place and light the Producer writes around the product, and code pastes the photo's
own product pixels back (#1510). A push-in on such a picture ends on a crop of that picture.

The picture model is faked by a drawing made here from the canvas it is sent: the place is a
smooth gradient and the product is the canvas's own copy, where the photo was laid."""

import io
from collections.abc import Sequence

import numpy as np
import PIL.Image
import pytest
from django.db.models.signals import post_save
from rest_framework.test import APIClient

from adforge import file_store
from agents import tasks
from agents.models import ToolCall
from agents.one_agent_pictures import UseShopPhoto
from agents.scene_agent import draw_starting_picture, new_place_photo
from agents.scene_agent.close_frame import NO_CLOSE_FRAME_PUSH_IN
from agents.scene_prompts import PUSH_IN
from chat.models import Attachment, PictureProgress
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Shown, ToolUse
from jobs import frame_words, library, new_place, notices, sharpen
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Job, ProducedItem

from .conftest import ScriptedProducer, StandInSharpening, handoffs, recorded, results_of
from .test_one_agent_film import film, product_plan, write_through_chat
from .test_one_agent_scene_pictures import recent_results
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

PLACE = "A pale oak table by a window, soft morning light from the left."
SETTING = "On a linen runner on a kitchen counter, warm lamp light."
WHITE = (255, 255, 255)
GREY = np.array(new_place.GREY, np.int16)


def printed(height: int, width: int) -> np.ndarray:
    """A busy, fine print of many colours, sharp to the pixel, as a label photographed at its
    own size is."""
    rng = np.random.default_rng(7)
    return rng.integers(40, 200, size=(height, width, 3), dtype=np.uint8)


def plain_photo(
    width: int = 1200, height: int | None = None, *, across: bool = False, tall: bool = False
) -> bytes:
    """The product alone on white: a printed block clear of every edge, or reaching the photo's
    left and right edges (`across`) or its top and bottom edges (`tall`)."""
    height = height or width
    photo = np.full((height, width, 3), WHITE, np.uint8)
    top, bottom = (0, height) if tall else (height // 4, height * 3 // 4)
    left, right = (0, width) if across else (width * 3 // 10, width * 7 // 10)
    photo[top:bottom, left:right] = printed(bottom - top, right - left)
    out = io.BytesIO()
    PIL.Image.fromarray(photo).save(out, format="PNG")
    return out.getvalue()


def drawn_around(pictures: Sequence[bytes]) -> bytes:
    """What a picture model that keeps the product in place draws: the canvas's product where
    it lies, a smooth table-and-wall gradient everywhere else."""
    (canvas,) = pictures
    with PIL.Image.open(io.BytesIO(canvas)) as opened:
        pixels = np.asarray(opened.convert("RGB"), np.int16)
    ys = np.linspace(0, 1, pixels.shape[0], dtype=np.float32)[:, None, None]
    place = np.broadcast_to(
        np.array([150, 160, 170], np.float32) * (1 - ys) + np.array([110, 90, 70]) * ys,
        pixels.shape,
    )
    background = (np.abs(pixels - GREY).max(axis=2) < 6) | (pixels.min(axis=2) > 235)
    drawn = np.where(background[..., None], place, pixels).astype(np.uint8)
    out = io.BytesIO()
    PIL.Image.fromarray(drawn).save(out, format="PNG")
    return out.getvalue()


def plain_photo_in_chat(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    link: str,
    content: bytes,
    *,
    alone: str = "yes",
    setting: str = SETTING,
) -> None:
    """A chat whose plan is written and whose library photo 2 is `content`, labelled `alone`,
    scene 1's product setting `setting`."""
    write_through_chat(producer, fake_model, link, product_plan())
    job = Job.objects.get()
    source = next(item.source for item in library.library_of(job) if item.number == 2)
    assert isinstance(source, library.PagePhoto)
    photo = file_store.save("shop-photo.png", content)
    job.product.library.filter(number=2).update(file=photo, alone=alone)
    job.product.photos.filter(position=source.photo).update(file=photo)
    job.scenes.filter(number=1).update(product_setting=setting)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.draws(new_place.PURPOSE, drawn_around)


def used(producer: ScriptedProducer, **boxes: object) -> str:
    """Start scene 1 from library photo 2; what the Producer is told at once."""
    producer.told(
        "Start the scene from the shop photo.",
        ("use_shop_photo", {"scene": 1, "library_item": 2} | boxes),
        "The photo is being placed.",
    )
    return results_of("use_shop_photo")[-1]


def made(producer: ScriptedProducer, fake_model: FakeModel, **boxes: object) -> tuple[str, str]:
    """Start scene 1 from library photo 2 and make the picture: what the Producer is told at
    once and when the picture is made."""
    told = used(producer, **boxes)
    producer.steps.run_next()
    return told, recent_results(fake_model)[-1].text


def starting_picture() -> ProducedItem:
    return ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)


def opened(key: str) -> np.ndarray:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as picture:
        return np.asarray(picture.convert("RGB"))


def test_a_plain_frame_starts_the_scene_with_its_real_product_in_the_written_place(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())

    frame = Job.objects.get().product.library.get(number=2)
    frame.source = library.LookFrame(video=1, second=2).model_dump(mode="json")
    frame.words = library.FrameWords(
        blocks=[library.WordBlock(left=20, top=90, right=80, bottom=95, on_product=False)]
    ).model_dump(mode="json")
    frame.save(update_fields=["source", "words"])
    fake_model.draws(frame_words.ERASE_PURPOSE, lambda _: plain_photo())
    fake_model.respond(
        frame_words.ERASE_CHECK_PURPOSE,
        {
            "stills": [
                {
                    "still": 1,
                    "overlays": [],
                    "split_screen": False,
                    "product_seen": "clear",
                    "product_width": 70,
                }
            ]
        },
    )

    told = used(producer, method="crop", place_and_light=PLACE)
    # A paid picture: it is made in the background.
    assert told.startswith("Started fitting")
    assert len(producer.steps.held) == 1
    producer.steps.run_next()

    (erase,) = handoffs(frame_words.ERASE_PURPOSE)
    (drawing,) = handoffs(new_place.PURPOSE)
    assert erase["pictures"] == [frame.file]
    frame.refresh_from_db()
    prepared = library.entry(frame).words
    assert prepared is not None and prepared.erased
    assert drawing["details"]["source_photo"] == prepared.erased
    check = ModelCall.objects.get(purpose="check_scene_picture")
    assert any(image["key"] == prepared.erased for image in check.images)
    assert drawing["prompt"].endswith(PLACE)
    assert not handoffs("extend_real_photo")
    [start] = recent_results(fake_model)[-1].pictures
    made = starting_picture()
    assert start.key == made.file
    assert opened(made.file).shape == (FRAME_HEIGHT, FRAME_WIDTH, 3)
    # Shown in the chat only when filmed (#1970): no progress frame while it is drawn.
    assert not PictureProgress.objects.exists()
    assert not Attachment.objects.filter(file=made.file).exists()
    assert made.sent is not None
    form = made.sent["form"]
    assert form["real_photo"] == 2
    assert form["how"] == "new_place"
    assert form["place_and_light"] == PLACE
    assert form["placed"] == [0, 420, 1080, 1080]
    assert form["own_pixels"] == 1200
    assert form["lined_up"] is True
    assert form["shift"] == [pytest.approx(0, abs=1), pytest.approx(0, abs=1)]
    assert form["scale"] == pytest.approx(1, abs=0.01)
    assert form["line_up_error"] <= 1
    assert form["line_up_points"] >= new_place.LEAST_POINTS
    assert form["sharpened"] is False


def test_the_picture_check_sees_the_new_place_picture_beside_the_shop_photo(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())
    fake_model.answer_unscripted(
        "check_scene_picture",
        lambda _: {
            **PICTURE_PASSES,
            "product_same": {"passes": False, "says": "The clasp is a different shape."},
        },
    )

    _, answer = made(producer, fake_model, place_and_light=PLACE)

    (checked,) = ModelCall.objects.filter(purpose="check_scene_picture")
    photo = Job.objects.get().product.library.get(number=2).file
    sent = {image["key"] for image in checked.images}
    start = starting_picture()
    assert start.file in sent and photo in sent
    assert new_place_photo.holds_paste(start)
    assert '"product_same": {"passes": false, "says": "The clasp is a different shape."}' in answer
    assert draw_starting_picture.DRAW_NEXT_FACT in answer


def test_a_blank_place_and_light_uses_the_scenes_product_setting(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())

    made(producer, fake_model)

    (drawing,) = handoffs(new_place.PURPOSE)
    assert drawing["prompt"].endswith(SETTING)
    form = starting_picture().sent["form"]  # type: ignore[index]
    assert form["place_and_light"] == SETTING


def test_a_blank_place_and_light_and_a_blank_setting_is_sent_back_unpaid(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(), setting="")

    answer = used(producer, place_and_light="  ")

    assert answer.startswith("Refused:")
    assert "place_and_light" in answer
    assert not producer.steps.held
    assert not handoffs(new_place.PURPOSE)


def test_boxes_that_do_not_apply_to_a_plain_photo_are_ignored_and_named(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())

    told, _ = made(
        producer,
        fake_model,
        place_and_light=PLACE,
        method="extend",
        focus_x=30,
        continues_above="More wall.",
        continues_below="More table.",
    )

    assert "Code ignored method, focus_x, continues_above, continues_below" in told
    assert "focus_y" not in told
    assert starting_picture().sent["form"]["how"] == "new_place"  # type: ignore[index]


def test_a_photo_that_is_not_plain_needs_crop_or_extend(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(), alone="no")

    answer = used(producer, place_and_light=PLACE)

    assert answer.startswith("Refused:")
    assert "not a plain photo" in answer and "crop or extend" in answer
    assert not producer.steps.held


def test_a_photo_that_is_not_plain_is_fitted_as_before(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(), alone="no")

    made(producer, fake_model, method="crop")

    assert not handoffs(new_place.PURPOSE)
    assert starting_picture().sent["form"]["how"] == "cropped"  # type: ignore[index]


def test_a_plain_photo_whose_product_reaches_its_top_or_bottom_is_cut(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(tall=True))

    told, _ = made(producer, fake_model, place_and_light=PLACE)

    assert "Code cut library photo 2" in told and "top or bottom edge" in told
    assert not handoffs(new_place.PURPOSE)
    assert starting_picture().sent["form"]["how"] == "cropped"  # type: ignore[index]


def test_a_product_reaching_the_photos_sides_is_laid_full_width_and_said(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(across=True))

    told, _ = made(producer, fake_model, place_and_light=PLACE, photo_width=50)

    assert "Code laid library photo 2 across the full width" in told
    assert "left or right edge" in told
    assert starting_picture().sent["form"]["placed"][2] == FRAME_WIDTH  # type: ignore[index]


def test_a_narrower_photo_keeps_more_own_pixels_across_the_frame(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(1200))

    made(producer, fake_model, place_and_light=PLACE, photo_width=60, photo_middle=40)

    form = starting_picture().sent["form"]  # type: ignore[index]
    assert form["placed"] == [216, 444, 648, 648]
    assert form["own_pixels"] == 2000


def test_a_plain_photo_under_400_own_pixels_is_refused_with_the_count(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(300))

    answer = used(producer, place_and_light=PLACE)

    assert answer.startswith("Refused:")
    assert "300 real pixels" in answer and "needs 400" in answer
    assert "75 percent" in answer
    assert not handoffs(new_place.PURPOSE)


def test_a_small_plain_photo_laid_narrower_passes_the_400_line(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(300))

    made(producer, fake_model, place_and_light=PLACE, photo_width=70)

    assert starting_picture().sent["form"]["own_pixels"] == 429  # type: ignore[index]


@pytest.mark.parametrize("from_video", [False, True], ids=["photo", "video-frame"])
def test_a_plain_photo_narrower_than_where_it_is_laid_is_sharpened_first(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
    from_video: bool,
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(800))
    if from_video:
        source = library.LookFrame(video=1, second=2)
        Job.objects.get().product.library.filter(number=2).update(source=source.model_dump())

    _, answer = made(producer, fake_model, place_and_light=PLACE)

    assert sharpening.enlarged == ([] if from_video else [(800, 800)])
    assert (sharpen.PLAIN_SHARPENED if from_video else sharpen.SHARPENED) in answer
    form = starting_picture().sent["form"]  # type: ignore[index]
    assert form["sharpened"] is True
    # Counted on the original photo, before sharpening.
    assert form["own_pixels"] == 800


def test_a_plain_photo_with_sharpening_off_keeps_its_own_pixels(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(800))

    _, answer = made(producer, fake_model, place_and_light=PLACE, sharpen=False)

    assert sharpening.enlarged == []
    assert "harpen" not in answer
    assert starting_picture().sent["form"]["sharpened"] is False  # type: ignore[index]


def test_a_copy_that_cannot_be_lined_up_keeps_the_drawing_and_is_told_and_recorded(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())
    # A drawing with no copy of the product in it.
    fake_model.draws(new_place.PURPOSE, lambda _: _plain_picture())

    _, answer = made(producer, fake_model, place_and_light=PLACE)

    assert "The product in this picture is the picture model's copy of library photo 2" in answer
    assert "not the photo's own pixels" in answer
    assert starting_picture().sent["form"]["lined_up"] is False  # type: ignore[index]
    assert any(
        "library item 2" in text
        for _, text in recorded(api, producer.session_id, kind="new_place_not_lined_up")
    )
    assert notices.NEW_PLACE_NOT_LINED_UP.for_owner is False
    # The picture holds none of the photo's own pixels, so its close frame counts none.
    assert starting_picture().sent["form"]["own_pixels"] is None  # type: ignore[index]


def _plain_picture() -> bytes:
    out = io.BytesIO()
    PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (120, 110, 90)).save(out, format="PNG")
    return out.getvalue()


def test_a_safety_filter_refusal_is_told_and_recorded(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())
    fake_model.respond(new_place.PURPOSE, BlockedBySafetyFilter("content_policy_violation"))

    used(producer, place_and_light=PLACE)
    producer.steps.run_next()

    answer = recent_results(fake_model)[-1].text
    assert "safety filter" in answer and "Library item 2" in answer
    assert recorded(api, producer.session_id, kind=notices.REFUSED_BY_THE_FILTER.name)
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()


def test_a_worker_restart_after_the_picture_call_does_not_pay_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())
    used(producer, place_and_light=PLACE)
    stopped = the_worker_stops(
        post_save,
        ModelCall,
        when=lambda call: (
            call.purpose == new_place.PURPOSE and call.outcome == ModelCall.Outcome.SUCCEEDED
        ),
        after_commit=True,
    )
    with stopped, pytest.raises(WorkerStopped):
        producer.steps.run_next()
    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    assert len(handoffs(new_place.PURPOSE)) == 1
    assert starting_picture().sent["form"]["lined_up"] is True  # type: ignore[index]
    assert recent_results(fake_model)[-1].pictures


def _previewed(
    producer: ScriptedProducer, fake_model: FakeModel, closeness: float
) -> tuple[str, list[Shown]]:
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
    return preview.result, list(preview.pictures)


def test_a_push_in_on_a_new_place_picture_ends_on_a_crop_of_it(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    sharpening: StandInSharpening,
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(1200))
    made(producer, fake_model, place_and_light=PLACE)
    start = starting_picture()

    answer, [close] = _previewed(producer, fake_model, 2)

    whole = opened(start.file)
    expected = np.asarray(
        PIL.Image.fromarray(whole[480:1440, 270:810]).resize(
            (FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS
        ),
        int,
    )
    # The drawn place is the plain crop; the product is pasted again from the photo at the
    # crop's size (spec #1640 part 8.5), so only the place is compared.
    left, top, right, bottom = starting_picture().sent["form"]["body_box"]  # type: ignore[index]
    place = np.ones((FRAME_HEIGHT, FRAME_WIDTH), bool)
    place[
        max(0, (top - 480) * 2 - 8) : (bottom - 480) * 2 + 8,
        max(0, (left - 270) * 2 - 8) : (right - 270) * 2 + 8,
    ] = False
    assert np.abs(opened(close.key).astype(int) - expected)[place].mean() < 2
    assert "600" in answer and "library photo 2's own pixels across" in answer
    assert sharpening.enlarged == []
    reference = int(answer.split()[2])
    producer.told(
        "Film the push in.", film(move=PUSH_IN, close_frame=reference), "The clip is filming."
    )
    producer.steps.run_next()
    (sent,) = handoffs("make_broll_clip")
    assert (sent["starting_picture"], sent["end_picture"]) == (start.file, close.key)


def test_a_new_place_close_frame_under_400_is_brought_back_and_said(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    # 700 own pixels across the frame: 2 times closer would keep 350.
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(700))
    made(producer, fake_model, place_and_light=PLACE)

    answer, [close] = _previewed(producer, fake_model, 2)

    assert "1.75 times closer" in close.label
    assert "Code lowered the closeness from 2 to 1.75" in answer
    assert "keeps 400 of library photo 2's own pixels across" in answer
    assert "Use this frame's number in film." in answer


def test_no_new_place_close_frame_when_even_the_least_closeness_is_under_400(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(560))
    made(producer, fake_model, place_and_light=PLACE)

    answer, _ = _previewed(producer, fake_model, 2)

    (preview,) = ToolCall.objects.filter(tool="show_close_frame")
    (whole,) = preview.pictures
    assert whole["key"] == starting_picture().file
    assert "No close frame" in answer
    assert "keeps 373 of library photo 2's own pixels" in answer
    assert "Film this shot from the starting picture alone." in answer
    assert NO_CLOSE_FRAME_PUSH_IN in answer


def test_use_shop_photo_tells_the_catalogue_page_fact_and_the_one_view() -> None:
    told = UseShopPhoto.model_json_schema()
    place_box = told["properties"]["place_and_light"]["description"]

    for text in (told["description"], place_box):
        assert new_place_photo.FACT in text
        assert "never" not in text.casefold()
    assert "photo_width" in told["properties"] and "photo_middle" in told["properties"]
    assert "method" not in told.get("required", [])


def test_a_plain_photo_starting_a_shot_with_a_person_or_hand_is_fitted_as_before(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo())
    Job.objects.get().scenes.filter(number=1).update(on_screen="using")

    refused = used(producer, place_and_light=PLACE)
    made(producer, fake_model, method="crop")

    assert refused.startswith("Refused:")
    assert "a person or a hand" in refused and "crop or extend" in refused
    assert not handoffs(new_place.PURPOSE)
    assert starting_picture().sent["form"]["how"] == "cropped"  # type: ignore[index]


def test_out_of_range_width_and_middle_are_brought_in_and_said(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(1200))

    told, _ = made(producer, fake_model, place_and_light=PLACE, photo_width=10, photo_middle=150)

    assert "Code set photo_width to 30." in told
    assert "Code set photo_middle to 100." in told
    placed = starting_picture().sent["form"]["placed"]  # type: ignore[index]
    assert placed[2] == 324 and placed[1] + placed[3] == FRAME_HEIGHT


def test_no_narrower_width_is_offered_when_it_cannot_help(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    # Too small at any width, and one whose product reaches its sides is laid full width.
    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(100))
    tiny = used(producer, place_and_light=PLACE)
    job = Job.objects.get()
    job.product.library.filter(number=2).update(
        file=file_store.save("wide.png", plain_photo(300, across=True))
    )
    reaching = used(producer, place_and_light=PLACE)

    for answer in (tiny, reaching):
        assert answer.startswith("Refused:") and "needs 400" in answer
        assert "photo_width" not in answer
