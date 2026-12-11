"""How the first Ideas card's words are saved as they stream in (agents/card_words.py): at
most about once a second plus once at the end, and never once the turn is over."""

import uuid
from typing import Any

import pytest

from agents import card_words
from gateway.types import ToolInputSoFar

SESSION = uuid.uuid4()


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    monkeypatch.setattr(card_words, "_save", lambda _, card: kept.append(card))
    return kept


def _at(monkeypatch: pytest.MonkeyPatch, seconds: list[float]) -> None:
    clock = iter(seconds)
    monkeypatch.setattr(card_words, "monotonic", lambda: next(clock))


def _so_far(opening: str, *, ended: bool = False) -> ToolInputSoFar:
    return ToolInputSoFar("show_plan_card", {"opening": opening}, ended=ended)


def test_words_are_saved_about_once_a_second_and_when_the_input_ends(
    saved: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at(monkeypatch, [10.0, 10.4, 10.9, 11.1, 11.3])
    words = card_words.CardWords(SESSION)

    for opening in ("T", "Th", "Thr", "Thre"):
        words(_so_far(opening))
    words(_so_far("Three", ended=True))

    assert [card["opening"] for card in saved] == ["T", "Thre", "Three"]


def test_no_words_are_saved_once_the_turn_is_over(
    saved: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at(monkeypatch, [10.0, 20.0])
    words = card_words.CardWords(SESSION)
    words(_so_far("Th"))

    words.stop()
    words(_so_far("Three", ended=True))

    assert [card["opening"] for card in saved] == ["Th"]


def test_other_tools_save_nothing(saved: list[dict[str, Any]]) -> None:
    card_words.CardWords(SESSION)(ToolInputSoFar("look", {"opening": "x"}, ended=True))

    assert saved == []
