"""Use numbers for a model's fixed choices when their names come from a shop page."""

from collections.abc import Sequence
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator


def answer(names: Sequence[str], *, other: str | None = None) -> Any:
    """Accept a one-based choice number, or zero for `other`, and keep its name."""
    listed = tuple(names)
    numbers = tuple(range(1, len(listed) + 1))
    if other is not None:
        numbers = (*numbers, 0)

    def named(value: object) -> str:
        if type(value) is int and value in numbers:
            if value == 0 and other is not None:
                return other
            return listed[value - 1]
        # Old paid answers, and new ones when reused, are stored using the names.
        if isinstance(value, str) and (value in listed or value == other):
            return value
        raise ValueError("choose one of the listed numbers")

    return Annotated[str, BeforeValidator(named, json_schema_input_type=Literal[numbers])]


def listing(names: Sequence[str], *, other: str | None = None) -> str:
    """Give the model the shop's names alongside their answer numbers."""
    choices = [f"{number}. {name}" for number, name in enumerate(names, 1)]
    if other is not None:
        choices.append(f"0. {other}")
    return "\n".join(choices)
