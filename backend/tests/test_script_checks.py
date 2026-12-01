"""Checks that still apply to historical speech and scene edits."""

import re

import pytest
from pydantic import ValidationError


def test_owner_requested_shortening_keeps_the_brand() -> None:
    from jobs.checks import rewritten_line_for

    dropped = {"line": "Yours for twelve bucks, honestly just get one."}
    kept = {"line": "Yours for twelve bucks from Kiln & Co, honestly just get one."}
    said = 'The last scene\'s line must say the brand, "Kiln & Co", in its casual ask.'

    with pytest.raises(ValidationError, match=re.escape(said)):
        rewritten_line_for("Kiln & Co").model_validate(dropped)
    assert rewritten_line_for("Kiln & Co").model_validate(kept).line == kept["line"]


def test_a_change_to_the_last_line_is_held_to_the_brand_only_if_it_said_it() -> None:
    from jobs.script_words import brand_dropped

    said = "Yours for twelve bucks from Kiln & Co."
    plain = "Yours for twelve bucks."
    assert brand_dropped(said, plain, "Kiln & Co") is not None
    assert brand_dropped(said, said, "Kiln & Co") is None
    # A plan whose last line didn't say it before is held only to what it kept.
    assert brand_dropped(plain, plain, "Kiln & Co") is None
    assert brand_dropped(said, plain, "") is None
