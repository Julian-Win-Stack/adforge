"""The link reader can distinguish a requested running time from source material."""

import pytest

from agents.owner_duration import owner_ad_duration


@pytest.mark.parametrize(
    ("message", "seconds"),
    [
        ("Make me a 22-second ad.", 22),
        ("Make it 30 seconds.", 30),
        ("I want 30 seconds for this ad.", 30),
        ("The ad should last 30 seconds.", 30),
        ("Please make a short ad using our 30-second video.", None),
        ("Use our 30-second video to make an ad.", None),
        ("Create a 15-second ad using our 30-second video.", 15),
        ("I don't want a 30-second ad.", None),
        ("Make a 15-second ad or make it 30 seconds.", None),
        ("It takes 15 seconds to fold.", None),
    ],
)
def test_link_intake_reads_only_a_requested_ad_duration(message: str, seconds: int | None) -> None:
    assert owner_ad_duration(message) == seconds


def test_card_approval_can_name_the_idea_and_its_duration_together() -> None:
    assert owner_ad_duration("Make idea 2 and make it 30", answering_card=True) == 30


@pytest.mark.parametrize(
    ("message", "seconds"),
    [
        ("Plan a 10-second vertical video", 10),
        ("plan a 10-second vertical video for my shop", 10),
        ("Make a 15 second short product video", 15),
        ("Create a 20-second square ad", 20),
        ("Make a 12 second quick social clip", 12),
        ("Make a 15 second long horizontal video", 15),
        # Three shape words is more than the reader takes.
        ("Make a 15 second short quick social video", None),
        ("Plan around the 30-second video we have.", None),
    ],
)
def test_plan_and_shape_words_read_as_a_requested_length(message: str, seconds: int | None) -> None:
    assert owner_ad_duration(message) == seconds


@pytest.mark.parametrize("words", ["about 30 seconds", "About 30", "Go with around 30 seconds."])
def test_a_card_answer_can_use_the_buttons_own_words(words: str) -> None:
    assert owner_ad_duration(words, answering_card=True) == 30
