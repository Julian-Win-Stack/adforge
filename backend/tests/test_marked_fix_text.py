"""Descriptions of the moments and boxes the owner marked."""

import pytest

from chat.marked_fix_text import FixDescription, VideoDescription, box_place, write_block


@pytest.mark.parametrize(
    ("centre_x", "centre_y", "place"),
    [
        (0.15, 0.15, "upper left"),
        (0.5, 0.15, "upper centre"),
        (0.85, 0.15, "upper right"),
        (0.15, 0.5, "middle left"),
        (0.5, 0.5, "centre"),
        (0.85, 0.5, "middle right"),
        (0.15, 0.85, "lower left"),
        (0.5, 0.85, "lower centre"),
        (0.85, 0.85, "lower right"),
    ],
)
def test_the_box_location_comes_from_its_centre(
    centre_x: float, centre_y: float, place: str
) -> None:
    assert box_place(centre_x, centre_y) == place


def test_a_finished_ad_groups_repeated_scenes_by_the_first_fix_and_lists_exact_cuts() -> None:
    video = VideoDescription(label="Ad 2", length=16, finished_ad=True, newest_label="Ad 2, v2")
    fixes = [
        FixDescription(1, 5.0, "Make the knit easier to see.", 2, 1.0, (4, 6)),
        FixDescription(2, 7.2, "Add a cup of tea.", 3, 1.2, (6, 8)),
        FixDescription(3, 9.1, "  Make it brighter.\nKeep the colour.  ", 2, 1.1, (8, 12)),
        FixDescription(4, 14, "Move the end card text.", None, None, None),
    ]

    result, order = write_block(video, fixes)

    assert order == [1, 3, 2, 4]
    assert result.splitlines()[0] == (
        "The owner marked 4 fixes on Ad 2 (the finished video, 0:16 long). "
        "Times are in this video. "
        "This is an earlier version; the newest is Ad 2, v2."
    )
    assert "SCENE 2 (0:04 to 0:06, 0:08 to 0:12): 2 fixes" in result
    assert "SCENE 3 (0:06 to 0:08): 1 fix" in result
    assert "OUTSIDE THE SCENES: 1 fix\n\nFix 4\n  When:  0:14" in result
    assert "  When:  0:07 (1.2 s into scene 3)" in result
    assert '  Owner\'s words: "  Make it brighter.\nKeep the colour.  "' in result


def test_a_clips_fixes_use_its_own_clock_without_headings() -> None:
    video = VideoDescription(label="Scene 3 clip", length=5, finished_ad=False)
    fixes = [
        FixDescription(
            1,
            2.1,
            "Make the cup clearer.",
            3,
            2.1,
            (0, 5),
            pictures=("Fix 1: whole picture", "Fix 1: owner's photo (owner photo 3)"),
        )
    ]

    result, order = write_block(video, fixes)

    assert order == [1]
    assert result == (
        "The owner marked 1 fix on the Scene 3 clip (0:05 long). Times are in this clip.\n\n"
        "Fix 1\n"
        "  When:  0:02 (2.1 s into scene 3)\n"
        "  Where: no box\n"
        '  Owner\'s words: "Make the cup clearer."\n'
        "  Pictures: Fix 1: whole picture. Fix 1: owner's photo (owner photo 3)."
    )
