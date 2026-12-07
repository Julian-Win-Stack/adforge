"""Owner requests filed through the Producer and read back for scoring."""

from collections.abc import Callable

import pytest

from agents import asked_changes, loop
from chat.models import Session
from evals.repeated_asks.cases import OwnerMessage
from gateway.fake import turn
from gateway.types import Turn

from .test_repeated_asks_eval import Playing, filed_note, playing, revise, tiny  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_bad_filings_open_no_runs_and_unknown_number_lists_filed_changes(
    playing: Playing,  # noqa: F811
) -> None:
    first = OwnerMessage("Show the brush at an angle.", "passes", "The angle is visible.")
    again = OwnerMessage("Put it on a table.", "passes", "A table is visible.")
    record = playing(
        tiny("healthy-01-brush", first, again),
        [
            revise(first, 2),
            [
                turn(calls=[filed_note(2, again.say)]),
                turn(calls=[filed_note(2, again.say, asked_change=1, new_asked_change=again.say)]),
                turn(calls=[filed_note(2, again.say, asked_change=999)]),
                turn(says="I haven't made that change yet."),
            ],
        ],
    )

    assert not record["error"]
    assert [len(ask["runs"]) for ask in record["asks"]] == [1, 0]
    missing, both, unknown = [call["result"] for call in record["asks"][1]["tool_calls"]]
    assert all(answer.lower().startswith("refused") for answer in (missing, both, unknown))
    assert "999" in unknown and "#1" in unknown and first.say in unknown


def test_a_reordered_scene_keeps_its_tries_and_a_scene_number_does_not(
    playing: Playing,  # noqa: F811
) -> None:
    first = OwnerMessage("Show the brush closer.", "passes", "It is closer.")
    move = OwnerMessage("Switch the first and second scenes.", "passes", "")
    again = OwnerMessage("Please get closer in the first scene.", "passes", "It fills the frame.")
    other = OwnerMessage("Also show it closer in the second scene.", "passes", "It is closer.")
    record = playing(
        tiny("healthy-01-brush", first, move, again, other),
        [
            revise(first, 2),
            [
                turn(calls=[("reorder_scenes", {"order": [2, 1, 3], "owner_asked": True})]),
                turn(says="Reordered."),
            ],
            revise(again, 1, new=False),
            revise(other, 2, new=False),
        ],
    )

    assert not record["error"]
    assert [len(ask["runs"]) for ask in record["asks"]] == [1, 0, 1, 1]
    covered = asked_changes.summary(Session.objects.get())[0]["scenes"]
    assert [(scene["scene"], scene["tries"]) for scene in covered] == [(1, 2), (2, 1)]


def test_a_change_is_filed_against_the_owner_message_read_before_the_turn(
    say: Callable[..., None],
    playing: Playing,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The later message lands just after the loop looked for one before the call, so the
    # call still runs (a message found first stops the batch: test_read_between_calls.py).
    monkeypatch.setattr(loop, "_owner_wrote_since", lambda *_: False)
    first = OwnerMessage("Move closer to the product.", "passes", "The product is closer.")
    later = "Keep the original music."

    def file_the_earlier_request() -> Turn:
        say(later)
        return turn(calls=[filed_note(2, first.say, new_asked_change=first.say)])

    record = playing(
        tiny("healthy-01-brush", first),
        [[file_the_earlier_request, turn(says="I'll keep the music.")]],
    )

    assert not record["error"]
    assert not record["asks"][0]["runs"]
    [change] = asked_changes.summary(Session.objects.get())
    [scene] = change["scenes"]
    assert [ask["message"] for ask in scene["asks"]] == [first.say]
