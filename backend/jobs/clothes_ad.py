"""The clothes ad: idea 1 for a page that sells clothes a person wears (spec #2160). An older chat
can hold a try-on instead, which keeps its own mark and its own words (agents/try_on.py)."""

from typing import Any

from .models import Job

# What a clothes-ad idea's story_shape holds on a saved card.
CLOTHES_AD = "clothes-ad"
# Set on a clothes-ad idea saved since Dec 30, 2026, when its shots got longer. An idea without it,
# and the ad made from it, keep the words their chat was already given (ADR 0026).
LONGER_SHOTS = "longer_shots"
# What the Producer is told a clothes ad's shot plays at least. The app's own floor is lower
# (assembly.py:minimum_film_seconds).
SHORTEST_SHOT_TOLD = 1.5

# The fix steps of a product that came out wrong in a shot, as the film request's fix_step box
# numbers them (agents/fix_steps.py).
STILL, END_PICTURE, ZOOM_IN = 1, 2, 3


def read_fix_step(value: Any) -> int | None:
    """The step a fix_step box names, in a call as it was sent or as it was read. Anything else is
    no step: a wrong value never stops a take."""
    return {"1": STILL, "2": END_PICTURE, "3": ZOOM_IN}.get(str(value))


def is_clothes_ad(idea: dict[str, Any] | str | None) -> bool:
    # Asked before every Producer turn of any chat: an idea saved as plain words is no clothes ad.
    return isinstance(idea, dict) and idea.get("story_shape") == CLOTHES_AD


def makes_clothes_ad(job: Job) -> bool:
    """Whether the idea this ad is made from is the clothes ad."""
    return is_clothes_ad((job.chosen_plan or {}).get("idea"))


def has_longer_shots(idea: dict[str, Any] | str | None) -> bool:
    """Whether a clothes-ad idea was saved since its shots got longer."""
    return isinstance(idea, dict) and is_clothes_ad(idea) and idea.get(LONGER_SHOTS) is True


def makes_longer_shots(job: Job) -> bool:
    """Whether the clothes-ad idea this ad is made from was saved since its shots got longer."""
    return has_longer_shots((job.chosen_plan or {}).get("idea"))
