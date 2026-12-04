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
