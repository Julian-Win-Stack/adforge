"""Picture and clip tools report the tries used in the active scene run."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel, turn

from .conftest import HeldSteps, results_of
from .test_producer_auto_fix import FLOATS, failing
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_end_pictures import END_PICTURE
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES, picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


START = ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]})
DRAW = ("draw_starting_picture", PICTURE_FORM)
END = ("make_end_picture", END_PICTURE)
FILM_IT = ("film", FILM)
GIVE_UP = turn(calls=[("give_up", {"reason": "Could not make the shot."})])
FAILED_PICTURE = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The mug floats."}}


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
    edit = ("edit_starting_picture", {**END_PICTURE, "picks": PICTURE_FORM["picks"]})
    fake_model.respond(
        "scene_agent",
        turn(calls=[DRAW]),
        turn(calls=[edit]),
        turn(calls=[END]),
        turn(calls=[END]),
        turn(calls=[FILM_IT]),
        turn(calls=[DRAW]),
        GIVE_UP,
    )
    calling(fake_model, say, START)
    run(fake_model, steps)

    def used(starting: int, end: int, clips: int) -> str:
        return (
            f"Used in this run: starting pictures {starting} of 6, end pictures {end} of 6, "
            f"clips {clips} of 2."
        )

    told = {
        tool: results_of(tool)
        for tool in ("draw_starting_picture", "edit_starting_picture", "make_end_picture", "film")
    }
    assert used(1, 0, 0) in told["draw_starting_picture"][0]
    assert used(2, 0, 0) in told["edit_starting_picture"][0]
    assert used(2, 1, 0) in told["make_end_picture"][0]
    assert used(2, 2, 0) in told["make_end_picture"][1]
    assert used(2, 2, 1) in told["film"][0]
    assert used(3, 2, 1) in told["draw_starting_picture"][1]


def test_a_try_a_note_superseded_mid_render_reports_the_new_runs_tries(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    def note_during_render() -> dict[str, object]:
        fake_model.respond(
            "produce",
            turn(
                calls=[
                    (
                        "pass_note",
                        {
                            "scenes": [
                                {
                                    "scene": 2,
                                    "instruction": "Keep the handle in view.",
                                    "quotes": ["Show its handle"],
                                }
                            ]
                        },
                    )
                ]
            ),
            turn(says="I passed it on."),
        )
        say("Show its handle")
        return {"state": "working"}

    fake_model.respond("collect_clip", note_during_render)
    fake_model.respond(
        "scene_agent", turn(calls=[DRAW]), turn(calls=[FILM_IT]), turn(calls=[FILM_IT]), GIVE_UP
    )
    calling(fake_model, say, START)
    fake_model.answer_unscripted("produce", lambda _: turn(says="The scene is ready."))
    steps.run_held()

    superseded, new_run = results_of("film")
    # The note's new run has used nothing yet: the old run's clip isn't counted to it.
    nothing_used = "Used in this run: starting pictures 0 of 6, end pictures 0 of 6, clips 0 of 2."
    assert nothing_used in superseded
    # Filming again belongs to the new run; the old clip is not counted to it.
    assert "clips 1 of 2" in new_run
    assert "starting pictures 0 of 6, end pictures 0 of 6" in new_run
