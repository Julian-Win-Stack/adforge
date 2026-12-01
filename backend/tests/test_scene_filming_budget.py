"""Each scene run can film two clips, through the chat with outside services faked."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel, turn

from .conftest import HeldSteps, paid_for, results_of
from .test_asked_changes import filed_note
from .test_producer_auto_fix import FLOATS, failing
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_scene_and_its_owner_requested_remake_each_get_two_clips(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    draw = ("draw_starting_picture", PICTURE_FORM)
    film = ("film", FILM)
    give_up = ("give_up", {"reason": "The mug is still wrong."})
    request = "Remake this scene from closer up."
    fake_model.answer_unscripted("check_clip_product", lambda _: failing(FLOATS))

    fake_model.respond(
        "scene_agent",
        turn(calls=[draw]),
        turn(calls=[film]),
        turn(calls=[draw]),
        turn(calls=[film, film, give_up]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    fake_model.respond(
        "scene_agent",
        turn(calls=[draw]),
        turn(calls=[film]),
        turn(calls=[draw]),
        turn(calls=[film, film, give_up]),
    )
    fake_model.respond(
        "produce",
        turn(calls=[filed_note(2, request, new_asked_change=request)]),
        turn(says="I’ll try a closer view."),
    )
    say(request)
    run(fake_model, steps)

    first, second, third, remake_first, remake_second, remake_third = results_of("film")
    for one, two, refused in ((first, second, third), (remake_first, remake_second, remake_third)):
        assert "clips 1 of 2." in one
        assert "clips 2 of 2." in two
        assert refused.startswith("Refused: This run has used both of its clips.")
    assert paid_for().count("make_broll_clip") == 4
    assert "try 1" in results_of("pass_note")[-1].lower()

    requests = [each for each in fake_model.turns_taken if each.purpose == "scene_agent"]
    for each in requests:
        assert each.instructions.count("If you film a second clip, change something") == 1
        assert "ladder" not in each.instructions
