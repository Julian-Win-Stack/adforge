"""The picture check of a tiny product (#1626): code finds the drawn product's main part in the
picture to check, keeps its height and the picture's on the ruling, and under CHECK_BELOW px
also shows the check an enlarged cut of it, then the enlarged real guides, with one more
paragraph. Never blocks. Through the chat, outside services faked."""

import io
import json
from typing import Any

import PIL.Image
import pytest
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from agents.pause import StoppedByPause
from agents.scene_agent import picture_check, product_redraw
from agents.scene_agent.draw_starting_picture import DRAW_PURPOSE
from agents.scene_agent.photos import SelectedPhoto
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import notices, product_guides, product_look
from jobs.models import Job, ProducedItem, Product, SceneStep

from .conftest import DRAWN_PRODUCT_FOUND, ScriptedProducer, handoffs, recorded
from .test_product_guides import FIND, box_of, drawn_scene, finding, size_of, sized, tiny
from .test_product_guides import saved_plan as saved_plan
from .test_scene_end_pictures import end_picture
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

assert tiny  # the fixture, imported for its name

CHECK = "check_scene_picture"
WIDTH, HEIGHT = 1152, 2048
CUT_LABEL = picture_check.ENLARGED_CUT_LABEL
GUIDE_LABEL = picture_check.ENLARGED_GUIDE_LABEL
PARAGRAPH = picture_check.ENLARGED_CHECK_PARAGRAPH


def plain(_pictures: Any) -> bytes:
    made = io.BytesIO()
    PIL.Image.new("RGB", (WIDTH, HEIGHT), (200, 180, 160)).save(made, format="PNG")
    return made.getvalue()


def tall(pixels: int) -> dict[str, Any]:
    """A box in the picture to check whose height holds `pixels` of HEIGHT."""
    top = 0.4
    return {"box": {"left": 0.48, "top": top, "right": 0.5, "bottom": top + pixels / HEIGHT}}


def checked_finds(fake_model: FakeModel, found: dict[str, Any] | Exception | None) -> None:
    """The drawn-product finder's answer for the picture check; DRAWN_PRODUCT_FOUND for any
    other search. None is a box of zero size."""

    def answer(request: Any) -> dict[str, Any]:
        if request.handoff.model_dump().get("searching") != product_redraw.CHECKED:
            return DRAWN_PRODUCT_FOUND
        if isinstance(found, BaseException):
            raise found
        return found or {"box": {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5}}

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, answer)


@pytest.fixture
def drawing(tiny: Product, fake_model: FakeModel) -> None:
    fake_model.answer_unscripted(FIND, finding({2: box_of(2, 300), 1: box_of(1, 100)}))
    fake_model.draws(DRAW_PURPOSE, plain)
    fake_model.draws("make_end_picture", plain)


def last_check() -> ModelCall:
    call = ModelCall.objects.filter(purpose=CHECK).last()
    assert call is not None and call.system_prompt is not None
    return call


def labels(call: ModelCall) -> list[str]:
    return [image["label"] for image in call.images]


def keys(call: ModelCall) -> list[str]:
    return [image["key"] for image in call.images]


def starting_picture() -> ProducedItem:
    picture = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).last()
    assert picture is not None
    return picture


def checked_searches() -> list[dict[str, Any]]:
    return [
        handoff
        for handoff in handoffs(product_look.BOX_PURPOSE)
        if handoff.get("searching") == product_redraw.CHECKED
    ]


def as_on_main(call: ModelCall) -> None:
    """The check request has no enlarged picture and no paragraph."""
    assert call.system_prompt is not None
    assert PARAGRAPH not in call.system_prompt.instructions
    assert CUT_LABEL not in labels(call)
    assert not any(label.startswith(GUIDE_LABEL) for label in labels(call))
    assert len(call.images) == 1 + len(call.handoff["photos"])


@pytest.mark.usefixtures("drawing")
def test_a_tiny_product_drawn_small_is_checked_enlarged_beside_its_guides(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    checked_finds(fake_model, tall(60))
    drawn_scene(producer)

    call = last_check()
    guides = product_guides.of_job(Job.objects.get())
    assert len(guides) == 2
    shown = labels(call)
    assert shown[-3:] == [CUT_LABEL, GUIDE_LABEL, GUIDE_LABEL]
    assert keys(call)[-2:] == [guide.file for guide in guides]
    assert size_of(keys(call)[-3]) == (1024, 1024)
    assert call.system_prompt is not None
    assert call.system_prompt.instructions.endswith(f"\n\n{PARAGRAPH}")

    [search] = checked_searches()
    found = ModelCall.objects.filter(purpose=product_look.BOX_PURPOSE).last()
    assert found is not None
    assert [image["key"] for image in found.images] == [
        *(guide.file for guide in guides),
        starting_picture().file,
    ]
    assert search["picture"] == starting_picture().file

    ruling = starting_picture().ruling or {}
    assert (ruling["product_height_px"], ruling["picture_height_px"]) == (60, 2048)


@pytest.mark.usefixtures("drawing")
def test_a_tiny_product_drawn_big_enough_is_measured_but_not_enlarged(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    checked_finds(fake_model, tall(300))
    drawn_scene(producer)

    as_on_main(last_check())
    ruling = starting_picture().ruling or {}
    assert (ruling["product_height_px"], ruling["picture_height_px"]) == (300, 2048)


@pytest.mark.parametrize(
    "found", [None, OutsideServiceDown("the finder is down")], ids=["not found", "find fails"]
)
@pytest.mark.usefixtures("drawing")
def test_a_product_not_found_or_a_failed_find_checks_as_on_main(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
    found: Exception | None,
) -> None:
    checked_finds(fake_model, found)
    drawn_scene(producer)

    as_on_main(last_check())
    ruling = starting_picture().ruling or {}
    assert ruling["status"] == "passed"
    assert "product_height_px" not in ruling and "picture_height_px" not in ruling
    [(_, text)] = recorded(api, session_id, kind=notices.ENLARGED_CHECK_SKIPPED.name)
    assert text.startswith("Scene 1's picture was checked without the enlarged product")


@pytest.mark.usefixtures("drawing")
def test_a_product_not_tiny_makes_no_find_call_and_checks_as_on_main(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    sized(fake_model, 40)
    checked_finds(fake_model, tall(60))
    drawn_scene(producer)

    assert checked_searches() == []
    as_on_main(last_check())
    assert "product_height_px" not in (starting_picture().ruling or {})


@pytest.mark.usefixtures("drawing")
def test_an_end_picture_is_measured_and_checked_enlarged_the_same_way(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    checked_finds(fake_model, tall(60))
    drawn_scene(producer)
    producer.told("Make the end picture.", end_picture(), "Started.")
    producer.steps.run_next()

    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    call = last_check()
    assert keys(call)[0] == end.file
    assert labels(call)[-3:] == [CUT_LABEL, GUIDE_LABEL, GUIDE_LABEL]
    assert call.system_prompt is not None
    assert call.system_prompt.instructions.endswith(f"\n\n{PARAGRAPH}")
    ruling = end.ruling or {}
    assert (ruling["product_height_px"], ruling["picture_height_px"]) == (60, 2048)
    assert len(checked_searches()) == 2


@pytest.mark.usefixtures("drawing")
def test_the_producer_is_not_told_the_measurement(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    checked_finds(fake_model, tall(60))
    drawn_scene(producer)

    told = json.dumps(handoffs("produce"))
    assert f"Starting picture {starting_picture().pk}" in told
    assert picture_check.PRODUCT_HEIGHT not in told
    assert picture_check.PICTURE_HEIGHT not in told
    assert picture_check.PRODUCT_HEIGHT in (starting_picture().ruling or {})


@pytest.mark.usefixtures("drawing")
def test_a_check_refused_with_the_enlarged_cut_is_asked_again_without_it(
    fake_model: FakeModel, producer: ScriptedProducer, api: APIClient, session_id: str
) -> None:
    checked_finds(fake_model, tall(60))
    fake_model.respond(CHECK, BlockedBySafetyFilter("bare skin"), PICTURE_PASSES)
    drawn_scene(producer)

    refused, asked = ModelCall.objects.filter(purpose=CHECK).order_by("created_at", "id")
    assert CUT_LABEL in labels(refused)
    as_on_main(asked)
    ruling = starting_picture().ruling or {}
    assert ruling["status"] == "passed" and ruling["product_height_px"] == 60
    [(_, text)] = recorded(api, session_id, kind=notices.ENLARGED_CHECK_SKIPPED.name)
    assert "safety filter" in text


@pytest.mark.usefixtures("drawing")
def test_a_picture_not_drawn_or_checked_without_library_photos_is_not_measured(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    checked_finds(fake_model, tall(60))
    drawn_scene(producer)
    searches = len(checked_searches())
    picture = starting_picture()
    step = SceneStep.objects.filter(scene=picture.scene).last()
    assert step is not None
    job = Job.objects.get()
    library = [
        SelectedPhoto(file=product_guides.of_job(job)[0].file, line="A photo", library_number=1)
    ]
    elsewhere = [SelectedPhoto(file=picture.file, line="A picture")]

    for photos, drawn in ((library, False), (elsewhere, True)):
        ruling = picture_check.check(
            job, picture.file, photos, scene_step=step, starting=picture.scene, drawn=drawn
        )
        assert picture_check.PRODUCT_HEIGHT not in ruling
        as_on_main(last_check())
    assert len(checked_searches()) == searches


@pytest.mark.usefixtures("drawing")
def test_a_pause_while_finding_the_product_stops_the_step_unchecked(
    fake_model: FakeModel, producer: ScriptedProducer, api: APIClient, session_id: str
) -> None:
    checked_finds(fake_model, StoppedByPause("paused while checking"))
    drawn_scene(producer)

    assert not ModelCall.objects.filter(purpose=CHECK).exists()
    assert recorded(api, session_id, kind=notices.ENLARGED_CHECK_SKIPPED.name) == []
