"""The clothes ad: idea 1 for a page that sells clothes a person wears (spec #2160). An older chat
can hold a try-on instead, which keeps its own mark and its own words (agents/try_on.py)."""

from typing import Any

from .models import Job

# What a clothes-ad idea's story_shape holds on a saved card.
CLOTHES_AD = "clothes-ad"


def is_clothes_ad(idea: dict[str, Any] | str | None) -> bool:
    # Asked before every Producer turn of any chat: an idea saved as plain words is no clothes ad.
    return isinstance(idea, dict) and idea.get("story_shape") == CLOTHES_AD


def makes_clothes_ad(job: Job) -> bool:
    """Whether the idea this ad is made from is the clothes ad."""
    return is_clothes_ad((job.chosen_plan or {}).get("idea"))
