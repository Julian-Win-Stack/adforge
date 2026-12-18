"""A customer frame can widen into a shot after its face is replaced."""

import io
from collections.abc import Sequence
from decimal import Decimal

import PIL.Image
import pytest

from adforge import file_store
from agents.loop import Refused
from agents.models import ToolCall
from agents.one_agent_pictures import UseShopPhoto
from chat.models import Session
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs.library import FaceSwapped, LibraryEntry, LookFrame, PictureLabel, add_to_library
from jobs.models import Job, Product
from jobs.notices import CUSTOMER_FACE_NOT_SWAPPED, warnings_for_ad
from jobs.work import keep_cast_portrait

from .conftest import ScriptedProducer, handoffs, results_of
from .test_one_agent_scene_pictures import recent_results
from .test_use_shop_photo_new_place import plain_photo, plain_photo_in_chat

HEAD = {
    "found": True,
    "left": 30,
    "top": 10,
    "right": 55,
    "bottom": 35,
    "product_over_head": True,
    "product_left": 40,
    "product_top": 28,
    "product_right": 46,
    "product_bottom": 35,
}


def customer_frame(job: Job) -> LibraryEntry:
    last_video = job.product.videos.values_list("position", flat=True).order_by("position").last()
    last_photo = job.product.photos.values_list("position", flat=True).order_by("position").last()
    video = job.product.videos.create(
        position=(last_video or 0) + 1, kind="video", place="customer"
    )
    frame = file_store.save("customer-frame.png", plain_photo())
    job.product.photos.create(
        position=(last_photo or 0) + 1, file=frame, from_video=video, at_second=2.0, has_face=True
    )
    return add_to_library(
        job,
        frame,
        PictureLabel(
            kind="in-use", side="front", alone="no", colour="green", label="A mug in use."
        ),
        LookFrame(video=video.position, second=2.0, customer=True),
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("method", "person"),
    [("crop", None), ("extend", None), ("draw_around", None), ("draw_around", "Unknown")],
)
def test_a_customer_face_requires_draw_around_with_a_cast_portrait(
    method: str, person: str | None, fake_model: FakeModel
) -> None:
    session = Session.objects.create()
    job = Job.objects.create(product=Product.objects.create(), session=session)
    scene = job.scenes.create(number=1)
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="use_shop_photo",
        call_id="fit",
        arguments={},
    )
    photo = customer_frame(job)
    tool = UseShopPhoto.model_validate(
        {
            "scene": scene.number,
            "library_item": photo.number,
            "method": method,
            "around": "a wider shot of the same moment",
            "person": person,
        }
    )
    with pytest.raises(Refused) as answer:
        tool.run(call)

    assert "draw_around" in str(answer.value)
    assert "person" in str(answer.value)
    assert "nothing was charged" in str(answer.value).lower()
    assert not call.scene_steps.exists()
    assert not ModelCall.objects.filter(tool_call=call).exists()


@pytest.mark.django_db
def test_the_product_and_surroundings_keep_their_pixels_and_the_masked_edit_is_paid_once(
    fake_model: FakeModel,
) -> None:
    from jobs import customer_face

    job = Job.objects.create(product=Product.objects.create())
    original = customer_frame(job)
    portrait = file_store.save("sam.png", plain_photo(450))
    fake_model.respond(customer_face.HEAD_PURPOSE, HEAD)

    def edit_head(images: Sequence[bytes]) -> bytes:
        photo, face, mask = images
        assert photo == file_store.read(original.file)
        assert face == file_store.read(portrait)
        with PIL.Image.open(io.BytesIO(mask)) as ellipse:
            assert ellipse.getpixel((625, 240)) == 0
            assert ellipse.getpixel((480, 360)) == 255
            assert ellipse.getpixel((800, 900)) == 255
        out = io.BytesIO()
        PIL.Image.new("RGB", (500, 500), (199, 80, 10)).save(out, format="PNG")
        return out.getvalue()

    fake_model.draws(customer_face.SWAP_PURPOSE, edit_head)
    made = customer_face.swapped(job, original, portrait)
    assert customer_face.swapped(job, original, portrait) == made

    with (
        PIL.Image.open(io.BytesIO(file_store.read(made.file))) as result,
        PIL.Image.open(io.BytesIO(file_store.read(original.file))) as starting,
    ):
        assert result.getpixel((625, 240)) == (199, 80, 10)
        for spot in ((480, 360), (800, 900), (200, 15)):
            assert result.getpixel(spot) == starting.getpixel(spot)

    assert made.source == FaceSwapped(of=original.number, portrait=portrait)
    assert ModelCall.objects.get(purpose=customer_face.SWAP_PURPOSE).cost_usd == Decimal("0.15")


@pytest.mark.django_db
def test_head_mostly_covered_by_product_is_not_sent_to_the_swap_provider(
    fake_model: FakeModel,
) -> None:
    from gateway.types import FaceSwapFailed
    from jobs import customer_face

    job = Job.objects.create(product=Product.objects.create())
    original = customer_frame(job)
    fake_model.respond(
        customer_face.HEAD_PURPOSE,
        {**HEAD, "product_left": 25, "product_top": 5, "product_right": 60, "product_bottom": 40},
    )
    with pytest.raises(FaceSwapFailed, match="half"):
        customer_face.swapped(job, original, file_store.save("portrait.png", plain_photo(450)))

    assert not ModelCall.objects.filter(purpose=customer_face.SWAP_PURPOSE).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_head_edit_failure_draws_the_cast_face_and_records_why(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    from gateway.types import FaceSwapFailed
    from jobs import colour_look, customer_face, draw_around

    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(), alone="no")
    job = Job.objects.get()
    original = customer_frame(job)
    job.cast = [{"name": "Sam", "looks": "short dark hair", "gender": "man", "voice": "calm"}]
    job.save(update_fields=["cast"])
    portrait = keep_cast_portrait(job, "Sam", file_store.save("sam.png", plain_photo(450)))
    fake_model.respond(customer_face.HEAD_PURPOSE, HEAD)
    fake_model.respond(customer_face.SWAP_PURPOSE, FaceSwapFailed("service refused"))
    fake_model.answer_unscripted(colour_look.PURPOSE, lambda _: {"colour": "same"})
    fake_model.draws(draw_around.PURPOSE, lambda pictures: pictures[0])

    producer.told(
        "Widen this shot.",
        (
            "use_shop_photo",
            {
                "scene": 1,
                "library_item": original.number,
                "method": "draw_around",
                "around": "a wider view of the table",
                "person": "Sam",
            },
        ),
        "Drawing around the photo.",
    )
    assert results_of("use_shop_photo")[-1].startswith("Started")
    producer.steps.run_next()

    (draw,) = handoffs(draw_around.PURPOSE)
    assert draw_around.FACE_SWAP.format(nth="second") in draw["prompt"]
    assert draw_around.FACE_SWAP_END in draw["prompt"]
    assert draw["pictures"][-1] == portrait.file
    assert customer_face.FALLBACK.format(number=original.number, person="Sam") in (
        recent_results(fake_model)[-1].text
    )
    job.refresh_from_db()
    assert any(
        notice["kind"] == CUSTOMER_FACE_NOT_SWAPPED.name and "service refused" in notice["text"]
        for notice in warnings_for_ad(job)
    )
