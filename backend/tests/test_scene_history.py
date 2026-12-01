"""Retired retry instructions are left out of reconstructed scene conversations."""

from agents.scene_agent.history import tool_result
from agents.scene_agent.lifecycle import CLIP_LIMIT_REACHED

TRIES = "Used in this run: starting pictures 6 of 9, end pictures 0 of 6, clips 6 of 6."
SWITCH = (
    "All 6 clips of this run are used and none passed. The run stays open for one more "
    "step: switch the scene to talking with change_scene (step 5), which gets "
    "2 clips of its own, or give up."
)


def test_old_film_results_preserve_the_judges_findings() -> None:
    finding = "Try 1.\nThe product moves after the hand stops."
    before = (
        f"{finding}\nFix it by where the clip first goes wrong. Draw a new picture."
        "\nIf it keeps failing, work down these steps before you give up:"
        "\n3. The movement fails: use a different action."
        "\n4. Still failing: show the result."
        "\n5. Still failing: switch the scene to a talking scene with change_scene. Keep the line."
        "\nIt fails."
        "\nClips the judge failed in this run: 1. Where did this one first go wrong? "
        "In the first frame: draw a new starting picture. At the end: make an end picture. "
        "During the move: take step 3 now: switch at once to a different action."
        f"\n{TRIES}\n{SWITCH}"
    )

    assert tool_result("film", before) == f"{finding}\nIt fails.\n{TRIES}"
    assert tool_result("film_silent", before) == f"{finding}\nIt fails.\n{TRIES}"
    assert tool_result("film", f"Refused: {SWITCH} Nothing was done.") == (
        f"Refused: {CLIP_LIMIT_REACHED} Nothing was done."
    )
    assert tool_result("look_at_library", before) == before


def test_old_picture_and_change_results_keep_the_check_and_saved_changes() -> None:
    finding = 'Starting picture 4: {"status": "failed", "says": "The mug floats."}'
    old_picture = (
        f"{finding}\nA picture failed its check. Fix it by what fails, and before you give up, "
        "work down these steps:\n1. From the first failed picture, make a bigger change."
        "\n2. The action can't physically happen: simplify it."
        "\nA B-roll scene never films a failed starting or end picture: follow the ladder."
        f"\n{TRIES}"
    )
    change = "The scene row changed: shows. Nothing was drawn or filmed."
    old_change = (
        f"{change} The changed scene gets 3 new starting-picture tries and 1 new end-picture try."
        " Used in this run: starting pictures 6 of 9, end pictures 6 of 7."
        " This run has no starting-picture tries left, so the talking scene can't draw a "
        "picture to film its clips: give up (step 6)."
    )

    assert tool_result("draw_starting_picture", old_picture) == f"{finding}\n{TRIES}"
    assert tool_result("change_scene", old_change) == change


def test_old_picture_check_refusals_replay_as_past_events() -> None:
    for reason in (
        "A B-roll scene never films a failed picture: change the scene with the ladder.",
        "A B-roll scene cannot film a failed picture.",
        "Film only after the selected starting picture has passed its check or gone unchecked.",
        "The end picture failed its check; make it again before filming. Only after all 6 "
        "end-picture tries are used may a talking scene film with the last failed end picture. "
        "Starting-picture tries do not use that budget.",
    ):
        saved = f"Refused: {reason} Nothing was done."
        assert tool_result("film", saved) == (
            "Refused: Earlier picture-check rules blocked this attempt. Nothing was done."
        )
    stale = "Refused: The starting picture is out of date; draw and check a new picture."
    assert tool_result("film", stale) == stale
