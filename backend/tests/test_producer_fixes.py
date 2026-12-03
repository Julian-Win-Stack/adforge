"""Keep a checked clip per scene and join the ad through the Producer."""

from collections.abc import Callable

import pytest

from chat.models import Attachment
from gateway.fake import FakeModel
from jobs.models import ProducedItem, Scene, SceneStep

from .conftest import HeldSteps, paid_for, results_of
from .test_producer_broll import assemble_through_the_chat, checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def shown(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> ProducedItem:
    """A delivered ad with two speaking scenes around a close view of the mug."""
    return assemble_through_the_chat(fake_model, steps, say)


def test_checked_clips_are_kept_once_and_joined_only_when_the_producer_assembles(
    shown: ProducedItem,
) -> None:
    filmed = SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE, scene__job=shown.job)
    assert list(filmed.order_by("scene__number").values_list("scene__number", flat=True)) == [
        1,
        2,
        3,
    ]
    assert all(
        step.status == SceneStep.Status.FINISHED and "It passes." in step.result for step in filmed
    )
    assert paid_for().count("make_broll_clip") == 3
    assert shown.job.scenes.filter(status=Scene.Status.FINISHED).count() == 3
    assert all(answer.startswith("Kept try 1") for answer in results_of("keep_clip"))
    assert len(results_of("keep_clip")) == 3
    assert shown.job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1
    assert len(results_of("assemble_ad")) == 1
    assert Attachment.objects.filter(file=shown.file).exists()
