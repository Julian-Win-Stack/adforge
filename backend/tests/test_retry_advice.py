"""What the Producer is told to try after failed tries. Advice to shrink the action, or to hold the
product still, once left a person frozen in the middle of a step."""

import pytest

from agents import playbooks
from agents.one_agent_filming import CLIP_TRIES, retry_advice
from jobs.models import Job, Scene


@pytest.mark.parametrize("number", range(1, CLIP_TRIES + 1))
def test_a_failed_take_is_never_told_to_shrink_the_action(number: int) -> None:
    # The advice is the same for every kind of ad: it reads only the idea and the purpose.
    scene = Scene(job=Job(idea="A walk home."), purpose="Show the whole look.")
    advice = retry_advice(scene, number)
    assert "smaller action" not in advice
    assert "simpler action" not in advice


def test_the_checking_tips_drop_the_simpler_action_and_the_held_still_move() -> None:
    checking = playbooks.read("checking")
    assert "simpler action" not in checking
    assert "a pinned move with the product held still" not in checking
