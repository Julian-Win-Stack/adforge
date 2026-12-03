"""The Producer can choose drawing references while respecting owner exclusions."""

from collections.abc import Callable

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel
from jobs import notices
from jobs.models import Job, ProducedItem, Scene

from .conftest import HeldSteps, paid_for, recorded
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_starting_picture_can_use_a_reference_outside_the_plans_product_photos(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    Job.objects.update(product_photos=[1])
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    side = {"library_item": 2, "take": "Copy the handle."}
    front = {"library_item": 1, "take": "Copy the glaze."}
    calling(fake_model, say, draw(2, picks=[side]))
    run(fake_model, steps)
    calling(fake_model, say, draw(2, picks=[side, front]))
    run(fake_model, steps)

    first, second = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).order_by(
        "version"
    )
    assert first.sent is not None and second.sent is not None
    assert first.sent["photos"][0]["library_number"] == 2
    assert [photo["library_number"] for photo in second.sent["photos"]][:2] == [2, 1]
    assert paid_for().count("draw_scene_picture") == 2


def test_a_starting_picture_is_drawn_without_product_photos_the_owner_excluded_with_a_notice(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    Job.objects.update(product_photos=[1])
    Scene.objects.filter(number=2).update(excluded=[1])
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    calling(fake_model, say, draw(2, picks=[{"library_item": 2, "take": "Copy the handle."}]))
    run(fake_model, steps)

    picture = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert picture.sent is not None
    assert {photo["library_number"] for photo in picture.sent["photos"]} == {2}
    assert (
        "problem",
        "Scene 2's starting picture was drawn without the plan's product photos (1): the "
        "owner excluded them for this scene or the library no longer holds them.",
    ) in recorded(api, session_id)
    assert notices.NO_PRODUCT_PHOTO_TO_PICK.for_owner is False
