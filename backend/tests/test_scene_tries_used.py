"""Picture and clip results report the tries used in the current Producer run."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel, turn
from jobs.models import Scene, SceneAgentRun

from .conftest import HeldSteps
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_auto_fix import FLOATS, failing
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_end_pictures import end_picture
from .test_scene_pictures import PICTURE_PASSES, picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)
FAILED_PICTURE = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The mug floats."}}


def used(starting: int, end: int, clips: int) -> str:
    return (
        f"Used in this run: starting pictures {starting} of 6, end pictures {end} of 6, "
        f"clips {clips} of 4."
    )


def test_every_picture_and_film_result_says_the_tries_the_run_has_used(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "check_scene_picture",
        FAILED_PICTURE,
        PICTURE_PASSES,
        FAILED_PICTURE,
        PICTURE_PASSES,
        PICTURE_PASSES,
    )
    fake_model.respond("check_clip_product", failing(FLOATS))
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=2).line})
    edit = (
        "edit_scene_picture",
        {"scene": 2, "change": "Set it on the table", "keep": ["The mug"]},
    )
    for call, count in (
        (draw(2), used(1, 0, 0)),
        (edit, used(2, 0, 0)),
        (end_picture(2), used(2, 1, 0)),
        (end_picture(2), used(2, 2, 0)),
        (film(2), used(2, 2, 1)),
        (draw(2), used(3, 2, 1)),
    ):
        calling(fake_model, say, call)
        run(fake_model, steps)
        assert count in recent_results(fake_model)[-1].text


def test_the_current_owner_request_uses_its_own_budget_after_an_in_flight_clip(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    words = "Show its handle."

    def note_during_render() -> dict[str, object]:
        fake_model.respond(
            "produce",
            turn(
                calls=[
                    (
                        "file_scene_change",
                        {
                            "product_looks_wrong": False,
                            "scene": 2,
                            "instruction": "Frame its handle.",
                            "quotes": [words],
                            "new_asked_change": words,
                        },
                    )
                ]
            ),
            turn(),
        )
        say(words)
        return {"state": "working"}

    fake_model.answer_unscripted(
        "transcribe_line", lambda _: {"text": Scene.objects.get(number=2).line}
    )
    fake_model.respond("collect_clip", note_during_render)
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2))
    run(fake_model, steps)
    assert used(1, 0, 1) in recent_results(fake_model)[-1].text
    calling(fake_model, say, keep(2))

    calling(
        fake_model,
        say,
        film(
            2,
            owner_asked=True,
            description="Frame its handle.",
            same_picture_reason="The handle is visible in the opening. Hold the camera there.",
        ),
    )
    run(fake_model, steps)

    assert used(0, 0, 1) in recent_results(fake_model)[-1].text
    earlier, owner_run = SceneAgentRun.objects.order_by("pk")
    assert earlier.asked_filing_id is None
    assert owner_run.quotes[0]["text"] == words
    assert (earlier.clips, owner_run.clips) == (1, 1)
