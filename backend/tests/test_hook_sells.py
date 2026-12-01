"""The hook sells the product and the whole ad follows its story (Julian, Nov 9 2026, thread
"Make hooks sell the product": round 13 hooks named only a problem or a stock surprise and
never sold the product, and some bodies switched to a benefit the hook never set up. He
watched the filmed test of this wording and approved it). Through the chat, with outside
models scripted."""

import pytest

from agents.scene_forms import VideoForm

pytestmark = pytest.mark.django_db(transaction=True)


def flat(text: str) -> str:
    return " ".join(text.split())


def test_only_a_problem_hook_gets_a_gesture_for_the_problem() -> None:
    beats = flat(VideoForm.model_fields["beats"].description or "")
    assert "In the hook (part: hook) when its line names a problem, her free hand acts out" in beats
    assert "A hook that opens on the result instead gets no such gesture" in beats
    assert "surprise" not in beats
