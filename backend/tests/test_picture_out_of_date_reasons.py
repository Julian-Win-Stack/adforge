"""A starting picture that no longer fits its scene says why, and the film step passes the
reason on so the Producer knows what to redraw. Outside services are faked."""

from collections.abc import Callable
from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from jobs import scene_pictures
from jobs.models import ProducedItem, Scene

from .archived_cards import PICTURE_PASSES, checked_cards, saved_picture  # noqa: F401
from .conftest import HeldSteps, paid_for, results_of
from .test_one_agent_film import film
from .test_producer_broll import calling
from .test_scene_picture_cards import change_source, make_start

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("checked_cards")]


@pytest.fixture(autouse=True)
def picture_checks(fake_model: FakeModel) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


def _scene() -> Scene:
    return Scene.objects.get(number=2)


def _picture(sent: dict[str, Any] | None = None) -> ProducedItem:
    return saved_picture(_scene(), sent=sent)


def test_a_picture_made_for_its_scene_as_it_stands_has_no_reason() -> None:
    picture = _picture()
    assert scene_pictures.mismatch(picture, _scene()) == ""
    assert scene_pictures.matches(picture, _scene())


def test_a_picture_with_no_record_of_its_plan() -> None:
    picture = _picture()
    picture.step = None
    assert scene_pictures.mismatch(picture, _scene()) == (
        "it has no record of the plan it was made for"
    )


@pytest.mark.parametrize("field", ["start_photo", "distance"])
def test_a_plan_choice_that_changed(field: str) -> None:
    picture = _picture()
    assert picture.step is not None
    picture.step.plan_choices[field] = "something else"
    assert scene_pictures.mismatch(picture, _scene()) == (
        f"the plan's {field} changed since it was made"
    )


def test_a_persons_portrait_that_changed() -> None:
    picture = _picture()
    assert picture.step is not None
    picture.step.plan_choices["cast_portraits"] = {"A woman": "old-portrait.png"}
    scene = _scene()
    scene.people = []
    assert scene_pictures.mismatch(picture, scene) == (
        "a person's portrait in the scene changed since it was made"
    )


def test_a_scene_field_that_changed() -> None:
    picture = _picture({"scene": {"line": "An older line."}})
    assert scene_pictures.mismatch(picture, _scene()) == (
        "the scene's line changed since it was made"
    )


def test_a_planned_colour_that_changed() -> None:
    picture = _picture({"planned_colour": "a colour the ad no longer has"})
    assert scene_pictures.mismatch(picture, _scene()) == (
        "the planned product colour changed since it was made"
    )


def test_a_place_picture_that_changed() -> None:
    picture = _picture({"photos": [{"file": "stored/an-old-place.png"}]})
    assert scene_pictures.mismatch(picture, _scene()) == (
        "the place picture it was drawn from changed"
    )


def test_a_library_photo_that_changed() -> None:
    picture = _picture({"photos": [{"library_number": 1, "file": "stored/an-old-photo.png"}]})
    assert scene_pictures.mismatch(picture, _scene()) == (
        "a library photo it was made from changed or is no longer in the library"
    )


def test_the_film_refusal_says_why_the_picture_is_out_of_date(
    fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None]
) -> None:
    make_start(fake_model, steps, say)
    change_source(1, remove=True)

    calling(fake_model, say, film(2))

    assert (
        "The starting picture is out of date: a library photo it was made from changed or is "
        "no longer in the library. Draw or fit a new one."
    ) in results_of("film")[-1]
    assert "make_broll_clip" not in paid_for()
