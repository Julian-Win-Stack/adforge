"""A customer frame can widen into a shot after its face is replaced."""

import io
from collections.abc import Sequence
from decimal import Decimal

import PIL.Image
import pytest
from django.db.models.signals import post_save

from adforge import file_store
from agents import tasks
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
from .test_producer_restarts import WorkerStopped, the_worker_stops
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


def customer_frame(job: Job, *, verified: bool = True) -> LibraryEntry:
    last_video = job.product.videos.values_list("position", flat=True).order_by("position").last()
    last_photo = job.product.photos.values_list("position", flat=True).order_by("position").last()
    video = job.product.videos.create(
        position=(last_video or 0) + 1, kind="video", place="customer"
    )
    frame = file_store.save("customer-frame.png", plain_photo())
    if verified:
        job.product.photos.create(
            position=(last_photo or 0) + 1,
            file=frame,
            from_video=video,
            at_second=2.0,
            has_face=True,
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
    ("method", "person", "verified"),
    [
        ("crop", None, True),
        ("extend", None, True),
        ("draw_around", None, True),
        ("draw_around", "Unknown", True),
        ("crop", None, False),
        ("draw_around", None, False),
    ],
)
def test_a_customer_face_requires_draw_around_with_a_cast_portrait(
    method: str, person: str | None, verified: bool, fake_model: FakeModel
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
    photo = customer_frame(job, verified=verified)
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
def test_an_interrupted_head_edit_resumes_with_a_face_free_canvas_and_no_second_swap(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    from jobs import colour_look, customer_face, draw_around

    plain_photo_in_chat(producer, fake_model, product_page_url, plain_photo(), alone="no")
    job = Job.objects.get()
    original = customer_frame(job)
    job.cast = [{"name": "Sam", "looks": "short dark hair", "gender": "man", "voice": "calm"}]
    job.save(update_fields=["cast"])
    portrait = keep_cast_portrait(job, "Sam", file_store.save("sam.png", plain_photo(450)))
    fake_model.respond(customer_face.HEAD_PURPOSE, HEAD)
    fake_model.answer_unscripted(colour_look.PURPOSE, lambda _: {"colour": "same"})

    def no_op_drawing(pictures: Sequence[bytes]) -> bytes:
        with PIL.Image.open(io.BytesIO(pictures[0])) as laid:
            left, top, right, bottom = draw_around.laid_box((1200, 1200), 55, None)
            x = left + round(625 * (right - left) / 1200)
            y = top + round(240 * (bottom - top) / 1200)
            assert laid.getpixel((x, y)) == (128, 128, 128)
            assert laid.getpixel((left + 10, bottom - 10)) == (255, 255, 255)
        return pictures[0]

    fake_model.draws(draw_around.PURPOSE, no_op_drawing)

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
    stopped = the_worker_stops(
        post_save,
        ModelCall,
        when=lambda call: (
            call.purpose == customer_face.SWAP_PURPOSE and call.outcome == ModelCall.Outcome.STARTED
        ),
        after_commit=True,
    )
    with stopped, pytest.raises(WorkerStopped):
        producer.steps.run_next()
    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    (request,) = ModelCall.objects.filter(purpose=customer_face.SWAP_PURPOSE)
    assert request.outcome == ModelCall.Outcome.STARTED
    (draw,) = handoffs(draw_around.PURPOSE)
    assert draw_around.FACE_SWAP.format(nth="second") in draw["prompt"]
    assert draw_around.FACE_SWAP_END in draw["prompt"]
    assert draw["pictures"][-1] == portrait.file
    assert customer_face.FALLBACK.format(number=original.number, person="Sam") in (
        recent_results(fake_model)[-1].text
    )
    job.refresh_from_db()
    assert any(
        notice["kind"] == CUSTOMER_FACE_NOT_SWAPPED.name
        and "could not be confirmed" in notice["text"]
        for notice in warnings_for_ad(job)
    )


@pytest.mark.django_db
def test_a_billed_failed_head_edit_is_never_submitted_again(fake_model: FakeModel) -> None:
    from gateway.types import FaceSwapFailed
    from jobs import customer_face

    job = Job.objects.create(product=Product.objects.create())
    original = customer_frame(job)
    portrait = file_store.save("cast.png", plain_photo(450))
    fake_model.respond(customer_face.HEAD_PURPOSE, HEAD)
    fake_model.respond(
        customer_face.SWAP_PURPOSE, FaceSwapFailed("the output expired", billable_units=Decimal(1))
    )

    with pytest.raises(FaceSwapFailed, match="the output expired"):
        customer_face.swapped(job, original, portrait)
    with pytest.raises(FaceSwapFailed, match="previous head edit"):
        customer_face.swapped(job, original, portrait)

    (request,) = ModelCall.objects.filter(purpose=customer_face.SWAP_PURPOSE)
    assert request.cost_usd == Decimal("0.15")


@pytest.mark.django_db
def test_the_fallback_excludes_every_original_pixel_when_the_head_is_unknown(
    fake_model: FakeModel,
) -> None:
    from gateway.types import FaceSwapFailed
    from jobs import customer_face

    job = Job.objects.create(product=Product.objects.create())
    original = customer_frame(job, verified=False)
    fake_model.respond(customer_face.HEAD_PURPOSE, {**HEAD, "found": False})
    with pytest.raises(FaceSwapFailed, match="did not find") as failure:
        customer_face.swapped(job, original, file_store.save("cast.png", plain_photo(450)))

    safe = customer_face.safe_fallback(original, (1200, 1200), failure.value)
    assert safe.has_scene_pixels is False
    with PIL.Image.open(io.BytesIO(file_store.read(safe.file))) as canvas:
        assert canvas.getextrema() == ((128, 128), (128, 128), (128, 128))
    assert not ModelCall.objects.filter(purpose=customer_face.SWAP_PURPOSE).exists()


@pytest.mark.django_db
def test_a_missing_cached_edit_is_not_charged_again(fake_model: FakeModel) -> None:
    from gateway.types import FaceSwapFailed
    from jobs import customer_face

    job = Job.objects.create(product=Product.objects.create())
    original = customer_frame(job)
    portrait = file_store.save("cast.png", plain_photo(450))
    label = PictureLabel.model_validate(original.model_dump(include=set(PictureLabel.model_fields)))
    add_to_library(
        job, "missing-head-edit.png", label, FaceSwapped(of=original.number, portrait=portrait)
    )

    with pytest.raises(FaceSwapFailed, match="could not be read") as failure:
        customer_face.swapped(job, original, portrait)

    assert (
        customer_face.safe_fallback(original, (1200, 1200), failure.value).has_scene_pixels is False
    )
    assert not ModelCall.objects.filter(
        purpose__in=[customer_face.HEAD_PURPOSE, customer_face.SWAP_PURPOSE]
    ).exists()


@pytest.mark.django_db
def test_a_separately_stored_copy_of_the_customer_frame_is_not_used_as_a_fallback() -> None:
    from jobs import customer_face
    from jobs.library import PagePhoto

    job = Job.objects.create(product=Product.objects.create())
    original = customer_frame(job, verified=False)
    label = PictureLabel(
        kind="side", side="front", alone="yes", colour="green", label="The product alone."
    )
    duplicate = file_store.save("duplicate.png", file_store.read(original.file))
    safe = file_store.save("product.png", plain_photo(450))
    for position, file in enumerate((duplicate, safe), start=1):
        job.product.photos.create(position=position, file=file, has_face=False)
        add_to_library(job, file, label, PagePhoto(photo=position))

    assert customer_face.faceless_reference(job, original, "green") == safe


@pytest.mark.django_db
def test_a_crop_queued_before_customer_face_checks_cannot_keep_the_original(
    fake_model: FakeModel,
) -> None:
    from agents.one_agent_pictures import fit_photo
    from jobs.models import AgentFix, SceneAgentRun, SceneStep

    session = Session.objects.create()
    job = Job.objects.create(product=Product.objects.create(), session=session)
    scene = job.scenes.create(number=1)
    photo = customer_frame(job)
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        tool="use_shop_photo",
        call_id="saved-crop",
        arguments={"scene": 1, "library_item": photo.number, "method": "crop"},
    )
    step = scene.steps.create(
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        tool_call=call,
        pictures_sent=[photo.model_dump(mode="json")],
    )
    fix = AgentFix.objects.create(step=step, door=AgentFix.Door.OWNER)
    call.scene_run = SceneAgentRun.objects.create(agent_fix=fix, number=1, instruction="")
    call.save(update_fields=["scene_run"])

    with pytest.raises(Refused, match="draw_around"):
        fit_photo(step)

    assert not ModelCall.objects.filter(tool_call=call).exists()
