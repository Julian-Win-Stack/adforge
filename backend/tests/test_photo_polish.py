"""Polishing retains the fitted source and gets the design from the clearest real photos."""

from collections.abc import Sequence
from typing import Any

import pytest
from django.db import transaction
from pytest_django import Settings

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents.models import ToolCall
from agents.one_agent_scenes import polished_not_filmed
from agents.scene_agent.real_product_again import holds_own_photo
from chat.models import Session
from gateway import service_limits
from gateway.fake import FakeModel
from gateway.gateway import charged_to
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ModelRequestFailed
from jobs import photo_polish, photo_quality, product_look
from jobs.library import LibraryEntry, PagePhoto, entry
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep
from jobs.photo_quality import PhotoMeasure

from .conftest import WorkerStopped, photo, picture


@pytest.mark.parametrize(("width", "expected"), [(498, 249), (500, 250)])
def test_the_product_detail_uses_the_longer_dimension_before_enlargement(
    width: int, expected: int
) -> None:
    measured = PhotoMeasure(
        width=width,
        height=300,
        measured_width=width,
        measured_height=300,
        enlargement=2,
    )
    box = product_look.Box(left=0, right=1, top=0.2, bottom=0.7)
    assert photo_polish.pixels_across(box, measured) == expected


def test_polish_distinguishes_same_side_guides_from_other_sides() -> None:
    prompt = photo_polish.request("mug", guides=6, same_side=4)
    assert photo_polish.REQUEST.format(product="mug") in prompt
    assert (
        photo_polish.SAME_SIDE_SENTENCE.format(
            images="Images 2 to 5 show", them="them", others=photo_polish.OTHERS_SENTENCE
        )
        in prompt
    )


def test_polish_uses_the_fitted_photo_when_its_side_has_no_guide() -> None:
    assert photo_polish.NO_SIDE_SENTENCE in photo_polish.request("mug", 1, 0)
    assert photo_polish.request("mug", 0) == photo_polish.REQUEST.format(product="mug")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("verdict", "expected"), [("missing", 0), ("failed", None)])
def test_absence_and_an_unavailable_finder_have_different_eligibility(
    verdict: str, expected: int | None, fake_model: FakeModel
) -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="Mug"))
    item = _picture(job, 1, failed=True)
    if verdict == "missing":
        fake_model.respond(
            product_look.BOX_PURPOSE,
            {"box": {"left": 0, "right": 0, "top": 0, "bottom": 0}},
        )
    else:
        fake_model.respond(product_look.BOX_PURPOSE, ModelRequestFailed("finder unavailable"))

    calls = ModelCall.objects.filter(job=job, purpose=product_look.BOX_PURPOSE)
    with transaction.atomic():
        assert photo_polish.too_few(job, item) is None
        assert not calls.exists()
    assert photo_polish.too_few(job, item) == expected
    with transaction.atomic():
        assert photo_polish.list_line(job, item) == (
            photo_polish.TOO_SMALL_LINE if verdict == "missing" else photo_polish.KEPT_LINE
        )
        assert calls.count() == 1


@pytest.mark.django_db(transaction=True)
def test_the_polish_vision_and_edit_use_the_capped_ranked_references(
    session_id: str, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = Session.objects.get(pk=session_id)
    product = Product.objects.create(session=session, product_name="Mug")
    job = Job.objects.create(session=session, product=product)
    item = _picture(job, 1, failed=True)
    candidates = {number: _picture(job, number) for number in range(2, 16)}
    widths = {item.file: 500, **{each.file: 500 + n for n, each in candidates.items()}}

    def measured(_job: Job, file: str) -> PhotoMeasure:
        width = widths[file]
        return PhotoMeasure(width, width, width, width, 1)

    monkeypatch.setattr(photo_quality, "measure_file", measured)
    fake_model.respond(
        product_look.BOX_PURPOSE,
        {"box": {"left": 0.2, "right": 0.7, "top": 0.1, "bottom": 0.2}},
    )
    fake_model.respond(photo_polish.SIDE_PURPOSE, {"numbers": [5, 7, 9, 11, 15, 99, 5]})
    fake_model.draws(photo_polish.PURPOSE, lambda _images: picture(100, 200, (80, 120, 130)))
    step = _step(job, session)
    fitted = file_store.save("fitted.png", picture(100, 200, (180, 120, 90)))

    with charged_to(step.tool_call, save_picture_intent=True):
        assert photo_polish.for_step(step, fitted, item) == photo_polish.Shot(fitted)
        assert not step.tool_call.model_calls.exists()
        step.pictures_sent = [{photo_polish.ENABLED: True}]
        shot = photo_polish.for_step(step, fitted, item)
        repeated = photo_polish.for_step(step, fitted, item)

    assert shot.file == repeated.file and shot.file != fitted
    assert shot.form == {
        "polished_from": 1,
        "unpolished_file": fitted,
        "polish_reason": "Dim light",
    }
    vision = ModelCall.objects.get(job=job, purpose=photo_polish.SIDE_PURPOSE)
    assert [image["key"] for image in vision.images] == [
        fitted,
        *(candidates[number].file for number in range(15, 3, -1)),
    ]
    (edit,) = ModelCall.objects.filter(job=job, purpose=photo_polish.PURPOSE)
    assert edit.handoff["pictures"] == [
        fitted,
        *(candidates[number].file for number in (5, 7, 9, 11, 14, 13)),
    ]
    assert photo_polish.request("Mug", guides=6, same_side=4) == edit.handoff["prompt"]
    assert ModelCall.objects.filter(job=job, purpose=product_look.BOX_PURPOSE).count() == 1
    assert not step.tool_call.model_calls.filter(purpose=product_look.BOX_PURPOSE).exists()

    product.library.filter(number=item.number).update(alone="yes")
    form: dict[str, object] = {"how": "cropped", "real_photo": item.number}
    result = ProducedItem(job=job, sent={"form": form})
    assert holds_own_photo(result)
    assert shot.form is not None
    form.update(shot.form)
    assert not holds_own_photo(result)

    other = Job.objects.create(session=session, product=product, number=2)
    assert photo_polish.product_pixels(other, item) == 250
    assert not ModelCall.objects.filter(job=other, purpose=product_look.BOX_PURPOSE).exists()


def _picture(job: Job, number: int, *, failed: bool = False) -> LibraryEntry:
    file = file_store.save(f"photo-{number}.png", photo(number))
    row = job.product.library.create(
        number=number,
        file=file,
        source=PagePhoto(photo=number).model_dump(),
        kind="side",
        side="front",
        alone="yes",
        colour="green",
        label="The mug.",
        on_screen="no" if failed else "yes",
        on_screen_note="Dim light." if failed else "",
    )
    return entry(row)


def _step(job: Job, session: Session) -> SceneStep:
    scene = job.scenes.create(number=1, kind=Scene.Kind.SILENT)
    call = ToolCall.objects.create(
        job=job,
        session=session,
        agent="producer",
        call_id="polish",
        tool="use_shop_photo",
        arguments={},
    )
    return scene.steps.create(kind=SceneStep.Kind.DRAW_SCENE_PICTURE, tool_call=call)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "failure",
    [BlockedBySafetyFilter("polish refused", of_what_was_made=True), OutsideServiceDown("503")],
    ids=["safety-filter", "provider-outage"],
)
def test_a_refused_polish_keeps_the_fit_without_sending_another_edit(
    session_id: str, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    session = Session.objects.get(pk=session_id)
    product = Product.objects.create(session=session, product_name="Mug")
    job = Job.objects.create(session=session, product=product)
    item = _picture(job, 1, failed=True)
    monkeypatch.setattr(
        photo_quality, "measure_file", lambda *_: PhotoMeasure(500, 500, 500, 500, 1)
    )
    fake_model.respond(
        product_look.BOX_PURPOSE,
        {"box": {"left": 0, "right": 1, "top": 0, "bottom": 1}},
    )

    def refused(_images: Sequence[bytes]) -> bytes:
        raise failure

    fake_model.draws(photo_polish.PURPOSE, refused)
    step = _step(job, session)
    fitted = file_store.save("fitted.png", picture(100, 200, (180, 120, 90)))
    with charged_to(step.tool_call, save_picture_intent=True):
        for _ in range(2):
            shot = photo_polish.polish(step, fitted, item)
            assert shot.file == fitted
            assert shot.note == photo_polish.NOT_MADE
    assert ModelCall.objects.filter(job=job, purpose=photo_polish.PURPOSE).count() == 1


@pytest.mark.django_db
def test_only_the_newest_unfilmed_polish_is_told_again_before_film() -> None:
    job = Job.objects.create(product=Product.objects.create(product_name="Mug"))
    scene = job.scenes.create(number=1, kind=Scene.Kind.SILENT)
    scene.produced.create(
        job=job,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file="polished.png",
        sent={"form": {"polished_from": 4}},
    )
    assert polished_not_filmed(job) == photo_polish.SCENE_POLISHED.format(scene=1, number=4)

    scene.produced.create(job=job, kind=ProducedItem.Kind.CLIP, file="clip.mp4")
    assert polished_not_filmed(job) == ""

    scene.produced.create(
        job=job,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file="newer.png",
        version=2,
        sent={"form": {"polished_from": 5}},
    )
    assert polished_not_filmed(job) == photo_polish.SCENE_POLISHED.format(scene=1, number=5)

    scene.produced.create(
        job=job,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file="unpolished.png",
        version=3,
    )
    assert polished_not_filmed(job) == ""


@pytest.mark.django_db
def test_a_polish_stopped_after_azure_refused_it_is_asked_for_again(
    session_id: str, fake_model: FakeModel, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
    session = Session.objects.get(pk=session_id)
    product = Product.objects.create(session=session, product_name="Mug")
    job = Job.objects.create(session=session, product=product)
    item = _picture(job, 1, failed=True)
    monkeypatch.setattr(
        photo_quality, "measure_file", lambda *_: PhotoMeasure(500, 500, 500, 500, 1)
    )
    fake_model.respond(
        product_look.BOX_PURPOSE, {"box": {"left": 0, "right": 1, "top": 0, "bottom": 1}}
    )
    take_place = service_limits.azure_picture_model
    places: list[None] = []

    def place(*args: Any, **kwargs: Any) -> str | None:
        places.append(None)
        if len(places) == 2:
            raise WorkerStopped
        return take_place(*args, **kwargs)

    monkeypatch.setattr(service_limits, "azure_picture_model", place)
    fake_model.respond(photo_polish.PURPOSE, BlockedBySafetyFilter("refused"))
    step = _step(job, session)
    fitted = file_store.save("fitted.png", picture(100, 200, (180, 120, 90)))

    with charged_to(step.tool_call, save_picture_intent=True):
        with pytest.raises(WorkerStopped):
            photo_polish.polish(step, fitted, item)
        shot = photo_polish.polish(step, fitted, item)

    assert shot.file != fitted
