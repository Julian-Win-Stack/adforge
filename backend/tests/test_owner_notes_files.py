"""How the owner-notes evals read round 4's ads from their folders and pace their picture
calls. Plain checks kept apart from tests/test_owner_notes.py so they run without a database."""

import time
from pathlib import Path
from typing import Any

import pytest

from agents.plan_tools import OneAgentWritePlan
from evals.owner_notes import provider as provider_module
from evals.owner_notes.provider import OwnerNotesProvider
from evals.owner_notes.saved_ads import saved_ads
from gateway.fake import FakeModel, turn
from gateway.types import TurnHandoff, TurnRequest

from .conftest import checked_plan
from .test_owner_notes import saved_round_4
from .test_producer_broll import (
    checked,  # noqa: F401 (a fixture)
)
from .test_producer_picture_then_clip import assembled  # noqa: F401 (a fixture)
from .test_write_plan import free_plan_from


def test_round_4s_ads_are_read_from_their_folders(tmp_path: Path) -> None:
    ads = saved_ads(saved_round_4(tmp_path))

    ad = ads["8"]
    assert (ad.product_name, ad.url, ad.answers) == (
        "Molly's Suds Cleaner",
        "https://shop.test/cleaner",
        ["It's in stock."],
    )
    talking, broll = ad.scenes
    assert (talking.number, talking.line, talking.talking) == (1, "Rings again?", True)
    assert (broll.shows, broll.motion_prompt, broll.picture_prompt) == (
        "A brush scrubs the ring.",
        "The brush scrubs the ring once.",
        "A white toilet.",
    )
    assert broll.picture == b"scene-2"
    # Le Duo is graded, but has no folder here.
    assert list(ads) == ["8"]


def test_the_first_version_writes_round_4s_scenes_on_the_current_plan_form(tmp_path: Path) -> None:
    ad = saved_ads(saved_round_4(tmp_path))["8"]
    producer = FakeModel()
    provider = OwnerNotesProvider(ad, real=producer)
    arguments = free_plan_from(checked_plan(product_photos=[1], music_mood="Upbeat acoustic"))
    producer.respond("produce", turn(calls=[("write_plan", arguments)]))
    request = TurnRequest(
        purpose="produce",
        model="producer",
        instructions="",
        handoff=TurnHandoff(conversation=[], tools=["write_plan"]),
        tools=(),
    )

    with provider.replay_first_version():
        [call] = provider.take_turn(request).turn.calls
        written = OneAgentWritePlan.model_validate(call.arguments)
    assert [scene.line for scene in written.scenes] == ["Rings again?", "It fights rings."]
    first, second = written.scenes
    assert first.product_motion is None and second.product_motion is None
    [presenter] = written.cast
    assert (first.people, first.speaker) == ([presenter.name], presenter.name)
    assert (second.people, second.speaker, second.shows) == ([], presenter.name, ad.scenes[1].shows)
    assert first.for_storage().sound == "speaking"
    assert second.for_storage().sound == "voice_over"
    assert written.music_mood == "Upbeat acoustic"
    assert written.product_photos == [1]

    provider.start_notes(3.6)
    producer.respond("produce", turn(calls=[("write_plan", arguments)]))
    [current] = provider.take_turn(request).turn.calls
    assert current.arguments == arguments


def test_the_first_version_keeps_round_4s_lines_through_the_fact_check(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from jobs.checks import FactCheckHandoff, LineToCheck, fact_check_for

    checker = FakeModel()
    provider = OwnerNotesProvider(saved_ads(saved_round_4(tmp_path))["8"], real=checker)
    handoff = FactCheckHandoff(
        page_text="",
        conversation=[],
        product_colour="white",
        lines=[
            LineToCheck(scene=1, line="Rings again?"),
            LineToCheck(scene=2, line="It fights rings.", shows="A brush scrubs the ring."),
        ],
        video_transcripts=[],
    )
    request: Any = SimpleNamespace(
        purpose="fact_check", handoff=handoff, output=fact_check_for([1, 2], showing=[2])
    )

    answer = provider.complete(request).output

    assert [line.verdict for line in answer.lines] == ["ok", "ok"]
    # The notes' fact checks are the real model's.
    checker.respond("fact_check", {**answer.model_dump(), "reason": "checked today"})
    provider.start_notes(2.0)
    assert provider.complete(request).output.reason == "checked today"


def test_pictures_for_the_notes_are_asked_for_one_at_a_time_and_spaced_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provider_module, "PICTURE_LOCK", tmp_path / "pictures.lock")
    monkeypatch.setattr(provider_module, "PICTURE_GAP_SECONDS", 0.5)
    provider = OwnerNotesProvider(saved_ads(saved_round_4(tmp_path))["8"], real=FakeModel())
    provider.start_notes(2.0)

    started = time.monotonic()
    for _ in range(3):
        provider.draw(model="pictures", prompt="A white toilet.")

    # The first is drawn at once, each after it waits out the gap.
    assert time.monotonic() - started >= 1.0
