"""The Producer can keep and change the framing of older speaking scenes."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel, turn
from jobs.models import Job, ProducedItem, Scene
from jobs.plan_form import EARLIER_PRESENTER

from .conftest import FACTS_OK, NO_CHOICES, HeldSteps, handoffs, results_of
from .legacy_ads import save_legacy_ad
from .test_free_scene_plan import free_scene
from .test_h3_planning import h3_plan
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, run
from .test_scene_pictures import picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def talking_ready(
    page_read: str,
    fake_model: FakeModel,
    say: Callable[..., None],
) -> None:
    save_legacy_ad(h3_plan())
    fake_model.respond("fact_check", FACTS_OK)
    calling(fake_model, say, ("create_person", {}), ("run_planning_checks", NO_CHOICES))


def test_draws_use_the_archived_portrait_only_for_the_scene_that_shows_it(
    talking_ready: None,
    fake_model: FakeModel,
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    portrait = Job.objects.get().produced.get(kind=ProducedItem.Kind.PORTRAIT)
    describing_talking = "The presenter holds the mug beside her face, with its handle visible."
    describing_product = "The mug on the table fills slowly from the edge of the frame."
    calling(fake_model, say, draw(1, description=describing_talking))
    run(fake_model, steps)
    calling(fake_model, say, draw(2, description=describing_product))
    run(fake_model, steps)

    talking, product = handoffs("draw_scene_picture")
    assert describing_talking in talking["prompt"] and portrait.file in talking["pictures"]
    assert describing_product in product["prompt"] and portrait.file not in product["pictures"]
    assert len(handoffs("check_scene_picture")) == 2


@pytest.mark.parametrize("number", [1, 3], ids=["opener", "closing"])
def test_an_archived_talking_scene_can_show_only_the_product_and_keep_its_plan_position(
    talking_ready: None,
    fake_model: FakeModel,
    say: Callable[..., None],
    number: int,
) -> None:
    earlier = Scene.objects.get(number=number)
    Scene.objects.filter(pk=earlier.pk).update(part="result")
    action = Scene.objects.get(number=2).shows
    edit = free_scene(shows=action, line=earlier.line, speaker=EARLIER_PRESENTER, seconds=10)
    calling(fake_model, say, ("edit_scene", {"scene": number, "scene_plan": edit}))

    [result] = results_of("edit_scene")
    assert not result.startswith("Refused:")
    earlier.refresh_from_db()
    assert (earlier.number, earlier.part) == (number, "result")
    assert (earlier.sound, earlier.shows) == ("voice_over", action)
    assert earlier.people == []
    assert earlier.speaker == EARLIER_PRESENTER and earlier.line == edit["line"]
