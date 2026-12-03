"""The logo sent with a scene's starting picture, through the chat."""

import io
from typing import Any

import PIL.Image
import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents import tasks
from agents.scene_agent import product_logo
from agents.scene_agent.product_logo import CROP_LINE, LOGO_SENTENCE, LogoSent
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs.models import Job, ProducedItem, Scene

from .conftest import ScriptedProducer, WorkerStopped, handoffs, photo, recorded, results_of
from .library_photos import label, page_photo
from .test_one_agent_scene_pictures import draw as draw_scene
from .test_one_agent_scene_pictures import saved_plan as saved_plan
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

PURPOSE = "describe_product_logo"
DESCRIPTION = "A small matte gold sun above the word SOL on the upper right."
FOUND = {"shown": True, "description": DESCRIPTION, "image": 2, "box": [250, 250, 750, 750]}
NO_LOGO = {"shown": False, "description": "", "image": 0, "box": []}
SENTENCE = LOGO_SENTENCE.format(description=DESCRIPTION)


@pytest.fixture(autouse=True)
def logo_scene(saved_plan: None, fake_model: FakeModel, settings: Settings) -> None:
    settings.QUALITY_CHECKS = True
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


def start_draw(producer: ScriptedProducer, scene: int = 2, **details: Any) -> None:
    producer.told(
        "Draw the starting picture.", draw_scene(scene, **details), "The drawing started."
    )
    assert results_of("draw_scene_picture")[-1].startswith("Started")


def test_draw_sends_the_logo_from_an_unpicked_page_view(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    job = Job.objects.get()
    pick = job.product.library.get(number=1).file
    view = file_store.save("marked-side.png", photo(7))
    job.product.library.filter(number=2).update(file=view)
    fake_model.respond(PURPOSE, FOUND)
    start_draw(producer, description="The counter tiles are blue. The mug sits in the middle.")
    producer.steps.run_next()

    [logo] = [request for request in fake_model.asked if request.purpose == PURPOSE]
    [draw] = handoffs("draw_scene_picture")
    picture = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
    assert picture.sent is not None
    record = picture.sent["logo"]
    assert record["image"] == 2
    assert record["source_file"] == view
    assert [image.key for image in logo.images] == [pick, view]
    assert [image.label for image in logo.images] == [
        photo["line"] for photo in picture.sent["photos"][:2]
    ]
    crop = record["crop_file"]
    assert draw["pictures"][:2] == [pick, view]
    assert draw["pictures"][-1] == crop
    assert picture.text == draw["prompt"]
    assert record["sentence"] == SENTENCE
    assert draw["prompt"] == (
        f"{logo.handoff.model_dump()['prompt']} {SENTENCE} "
        f"{CROP_LINE.format(number=len(draw['pictures']))}"
    )
    assert crop not in [
        image["key"] for image in ModelCall.objects.get(purpose="check_scene_picture").images
    ]
    assert not job.product.library.filter(file=crop).exists()

    with PIL.Image.open(io.BytesIO(file_store.read(view))) as source:
        width, height = source.size
        # The model's middle half of the photo plus a quarter of that box on each side.
        expected = source.crop((width // 8, height // 8, width * 7 // 8, height * 7 // 8))
        expected = expected.resize((819, 1024), PIL.Image.Resampling.LANCZOS)
    with PIL.Image.open(io.BytesIO(file_store.read(crop))) as sent:
        assert sent.size == expected.size
        assert sent.tobytes() == expected.convert("RGB").tobytes()


def test_no_logo_leaves_the_words_and_pictures_as_they_were(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    api: APIClient,
) -> None:
    fake_model.respond(PURPOSE, NO_LOGO)
    start_draw(producer)
    producer.steps.run_next()

    [vision] = handoffs(PURPOSE)
    [draw] = handoffs("draw_scene_picture")
    picture = ProducedItem.objects.get(kind="starting_picture")
    assert picture.sent is not None
    assert picture.sent["logo"] == {"status": "none"}
    assert draw["prompt"] == vision["prompt"]
    assert draw["pictures"] == [photo["file"] for photo in picture.sent["photos"]]
    assert not any(
        text.startswith("Scene 2's starting picture gets")
        for _, text in recorded(api, producer.session_id)
    )


@pytest.mark.parametrize(
    ("answer", "status", "notice"),
    [
        (OutsideServiceDown("The vision service is down"), "call_failed", "vision call failed"),
        (
            BlockedBySafetyFilter("Refused", of_what_was_made=True),
            "refused",
            "vision safety filter refused",
        ),
        ({**FOUND, "image": 3}, "bad_photo", "was not a product photo sent"),
        ({**FOUND, "box": [250, 250, 250, 750]}, "bad_box", "unusable logo box"),
    ],
)
def test_logo_problems_leave_the_draw_running_and_record_a_notice(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    api: APIClient,
    settings: Settings,
    answer: dict[str, Any] | Exception,
    status: str,
    notice: str,
) -> None:
    settings.OPENAI_TEXT_ON_AZURE = True
    fake_model.respond(PURPOSE, answer, provider="azure")
    fake_model.answer_unscripted(PURPOSE, lambda _: FOUND, provider="openai")
    start_draw(producer)
    producer.steps.run_next()

    [vision] = handoffs(PURPOSE)
    [draw] = handoffs("draw_scene_picture")
    picture = ProducedItem.objects.get(kind="starting_picture")
    assert picture.sent is not None
    assert picture.sent["logo"]["status"] == status
    assert "crop_file" not in picture.sent["logo"]
    assert draw["pictures"] == [photo["file"] for photo in picture.sent["photos"]]
    assert draw["prompt"] == (
        vision["prompt"] if isinstance(answer, Exception) else f"{vision['prompt']} {SENTENCE}"
    )
    assert any(notice in text for _, text in recorded(api, producer.session_id))


def test_edit_uses_its_numbered_product_photos_and_keeps_the_crop_out_of_evidence(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    fake_model.respond(PURPOSE, FOUND, {**FOUND, "image": 3})
    start_draw(producer)
    producer.steps.run_next()
    change = {"scene": 2, "change": "Lower the mug slightly.", "keep": ["the hand and lighting"]}
    producer.told(
        "Adjust the starting picture.", ("edit_scene_picture", change), "I started the edit."
    )
    assert results_of("edit_scene_picture")[-1].startswith("Started")
    producer.steps.run_next()
    producer.told("Make the end frame.", ("make_end_picture", change), "I started the end frame.")
    assert results_of("make_end_picture")[-1].startswith("Started")
    producer.steps.run_next()

    original, edited = ProducedItem.objects.filter(kind="starting_picture").order_by("version")
    assert original.sent is not None and edited.sent is not None
    crop = edited.sent["logo"]["crop_file"]
    first_crop = original.sent["logo"]["crop_file"]
    _, edit = handoffs("draw_scene_picture")
    _, vision = [request for request in fake_model.asked if request.purpose == PURPOSE]
    assert edit["pictures"] == [original.file, *(i.key for i in vision.images), crop]
    assert [i.label.split(":")[0] for i in vision.images] == ["Image 2", "Image 3"]
    assert edited.sent["logo"]["image"] == 3
    assert edited.sent["logo"]["source_file"] == edit["pictures"][2]
    assert edit["prompt"] == (
        f"{vision.handoff.model_dump()['prompt']} {SENTENCE} {CROP_LINE.format(number=4)}"
    )
    [end] = handoffs("make_end_picture")
    assert first_crop not in end["pictures"] and crop not in end["pictures"]
    assert all(
        {first_crop, crop}.isdisjoint(i["key"] for i in check.images)
        for check in ModelCall.objects.filter(purpose="check_scene_picture")
    )


def test_talking_logo_uses_the_packaging_photo_and_excludes_the_portrait_and_room(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    job = Job.objects.get()
    box = page_photo(job, label("state", "front", "green", "The box front."))
    job.cast = [
        {"name": "presenter", "looks": "Dark hair", "gender": "woman", "voice": "Warmly spoken"}
    ]
    job.save(update_fields=["cast"])
    Scene.objects.filter(number=1).update(
        kind=Scene.Kind.TALKING,
        people=["presenter"],
        speaker="presenter",
        saved_person_in_shot=True,
        on_screen="talking",
        starts_from="drawn",
        sound="speaking",
        packaging_photo=box,
        product_state="beside its box",
    )
    producer.told(
        "Make the presenter and set the location.",
        ("create_person", {"name": "presenter"}),
        ("set_place", {"scene": 1, "new_place": "A pale kitchen with a large window."}),
        "The portrait and place are ready.",
    )
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    place = job.produced.get(kind=ProducedItem.Kind.SCENE_ROOM)
    fake_model.respond(PURPOSE, FOUND)
    start_draw(producer, 1, picks=[{"picture": place.pk, "take": "Use this location."}])
    producer.steps.run_next()

    [vision] = [request for request in fake_model.asked if request.purpose == PURPOSE]
    [draw] = handoffs("draw_scene_picture")
    picture = ProducedItem.objects.get(kind="starting_picture")
    assert picture.sent is not None
    assert vision.images[1].key == job.product.library.get(number=box).file
    assert [i.key for i in vision.images] == draw["pictures"][:-3]
    assert set(draw["pictures"][-3:-1]) == {portrait.file, place.file}
    assert picture.sent["logo"]["source_file"] == vision.images[1].key


def test_full_picture_list_keeps_every_picture_and_sends_the_logo_sentence(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    api: APIClient,
) -> None:
    job = Job.objects.get()
    pouring = label("in-use", "none", "green", "The mug at a pouring angle.")
    picks = [{"library_item": 1, "take": "Match the glaze."}] + [
        {"library_item": page_photo(job, pouring), "take": "Use this angle."} for _ in range(14)
    ]
    fake_model.respond(PURPOSE, {**FOUND, "image": 1})
    start_draw(producer, picks=picks)
    producer.steps.run_next()

    [vision] = handoffs(PURPOSE)
    [draw] = handoffs("draw_scene_picture")
    picture = ProducedItem.objects.get(kind="starting_picture")
    assert picture.sent is not None
    assert picture.sent["logo"]["status"] == "picture_limit"
    assert len(draw["pictures"]) == 16
    assert draw["pictures"] == [photo["file"] for photo in picture.sent["photos"]]
    assert draw["prompt"] == f"{vision['prompt']} {SENTENCE}"
    assert any("already had 16 pictures" in text for _, text in recorded(api, producer.session_id))


def stop_after_logo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Interrupt after the paid logo result, before the image request is submitted."""
    describe = product_logo.describe
    stopped = False

    def then_stop(*args: Any, **kwargs: Any) -> LogoSent:
        nonlocal stopped
        result = describe(*args, **kwargs)
        if not stopped:
            stopped = True
            raise WorkerStopped()
        return result

    monkeypatch.setattr(product_logo, "describe", then_stop)


@pytest.mark.parametrize("interrupted_at", ["after_logo", "check_scene_picture"])
def test_a_retried_tool_call_reuses_the_logo_answer_and_records_what_was_sent(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    monkeypatch: pytest.MonkeyPatch,
    interrupted_at: str,
) -> None:
    fake_model.respond(PURPOSE, FOUND)
    if interrupted_at == "after_logo":
        stop_after_logo(monkeypatch)
    else:
        fake_model.respond(interrupted_at, WorkerStopped())
    start_draw(producer)
    with pytest.raises(WorkerStopped):
        producer.steps.run_next()
    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    assert len(handoffs(PURPOSE)) == 1
    [draw] = handoffs("draw_scene_picture")
    picture = ProducedItem.objects.get(kind="starting_picture")
    assert picture.sent is not None
    assert picture.sent["logo"]["status"] == "found"
    assert picture.sent["logo"]["crop_file"] == draw["pictures"][-1]
    assert picture.text == draw["prompt"]


def test_a_retried_draw_does_not_pay_again_for_a_logo_refused_after_billing(
    fake_model: FakeModel, producer: ScriptedProducer, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_model.respond(
        PURPOSE,
        BlockedBySafetyFilter("Refused", of_what_was_made=True, input_tokens=100, output_tokens=20),
    )
    fake_model.answer_unscripted(PURPOSE, lambda _: FOUND)
    stop_after_logo(monkeypatch)
    start_draw(producer)
    with pytest.raises(WorkerStopped):
        producer.steps.run_next()
    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    called = ModelCall.objects.get(purpose=PURPOSE)
    assert called.cost_usd and called.cost_usd > 0
    [draw] = handoffs("draw_scene_picture")
    assert draw["prompt"] == called.handoff["prompt"]
    picture = ProducedItem.objects.get(kind="starting_picture")
    assert picture.sent is not None
    assert picture.sent["logo"] == {"status": "refused"}
