"""A checked plan used by the scene work integration tests."""

import pytest

from .test_producer_broll import checked  # noqa: F401


@pytest.fixture
def scene_agent_ready(checked: None) -> None:  # noqa: F811
    """A checked plan and the saved presenter's portrait."""
