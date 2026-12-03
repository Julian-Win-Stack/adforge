"""The Producer can change overlay words while a scene picture is pending."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel, turn
from jobs.models import Scene

from .conftest import HeldSteps, paid_for
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("during_check", [False, True], ids=["queued", "checking"])
def test_the_producer_edits_an_overlay_without_restarting_the_busy_scene(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    during_check: bool,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())

    def edit() -> None:
        before = paid_for()
        calling(fake_model, say, ("edit_scene", {"scene": 3, "overlay": "Free shipping"}))
        assert paid_for() == before
        assert Scene.objects.get(number=3).overlay == "Free shipping"

    def checked_picture() -> dict[str, object]:
        if during_check:
            edit()
        return dict(PICTURE_PASSES)

    fake_model.respond("check_scene_picture", checked_picture)
    calling(fake_model, say, draw(3))
    [queued] = steps.held
    if not during_check:
        edit()
        assert steps.held == [queued]
    steps.run_held()

    assert Scene.objects.get(number=3).overlay == "Free shipping"
    assert paid_for().count("draw_scene_picture") == 1
    assert "make_broll_clip" not in paid_for()
