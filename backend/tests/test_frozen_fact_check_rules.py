"""Approved fact check rules, pinned to their wording and behavior."""

from jobs.checks import FACT_CHECK_INSTRUCTIONS

FACT_CHECK_VIDEO_WORDS = (
    "What the product's video says counts as the shop's own words, like the page's text."
)


def test_the_product_videos_lines_are_as_approved() -> None:
    assert " ".join(FACT_CHECK_VIDEO_WORDS.split()) in " ".join(FACT_CHECK_INSTRUCTIONS.split())
