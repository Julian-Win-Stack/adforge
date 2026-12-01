"""Output checks for an owner-approved shortening."""

import pytest
from pydantic import ValidationError

from jobs.checks import RewrittenLine


def test_the_shortened_line_must_still_say_something() -> None:
    with pytest.raises(ValidationError, match="can't be empty"):
        RewrittenLine.model_validate({"line": "  "})
