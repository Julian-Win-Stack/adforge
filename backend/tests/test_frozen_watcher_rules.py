"""Approved product video watcher rules, pinned to their wording and behavior."""

from gateway.catalog import (
    MODEL_FOR_PURPOSE,
)
from jobs import watcher

WATCHER_LONGEST_MOMENT = (
    "A moment lasts at most 15 seconds, the longest piece of video the video model takes: "
    "split a longer action at a natural point, such as where one step ends and the next begins."
)


def test_the_watcher_is_told_the_video_apis_15_second_limit() -> None:
    assert WATCHER_LONGEST_MOMENT in watcher.INSTRUCTIONS
    assert MODEL_FOR_PURPOSE["watch_video"] == MODEL_FOR_PURPOSE["check_clip_product"]


# What the planner and the fact check are told of the product's videos, each line Julian's
