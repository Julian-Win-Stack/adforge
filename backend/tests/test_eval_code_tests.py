"""The code tests (`evals.code_tests`): the demo floor and the ending, counted over a finished
ad made through the chat, and the counting rules on their own."""

import json
import uuid
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from rest_framework.test import APIClient

from evals import code_tests
from evals.code_tests import Scene, Shipped, demo_floor, end_card, name_said
from gateway.fake import FakeModel, turn
from jobs import work
from jobs.models import Job, ProducedItem
from jobs.pace import END_CARD_SECONDS
from jobs.plan_form import EARLIER_PRESENTER

from .conftest import FACTS_OK, NO_CHOICES, HeldSteps, checked_plan
from .test_producer_assemble import assemble, finish
from .test_write_plan import free_plan_from

# Each request commits on its own, as on the real server; the counting rules need no database.
chat_test = pytest.mark.django_db(transaction=True)


@pytest.fixture
def checked_demo(fake_model: FakeModel, page_read: str, say: Callable[..., None]) -> None:
    """A direct plan with the presenter demonstrating the product over an off-camera line."""
    plan = free_plan_from(checked_plan())
    plan["cast"].append({**plan["cast"][0], "name": "Narrator"})
    plan["scenes"][1].update(
        people=[EARLIER_PRESENTER],
        speaker="Narrator",
        shows="The presenter turns the mug in their hands to show its shape and handle.",
    )
    fake_model.respond("fact_check", FACTS_OK)
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", plan)]),
        turn(calls=[("create_person", {"name": EARLIER_PRESENTER})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(says="The script is checked."),
    )
    say("Plan and check the ad.")
    assert list(Job.objects.get().scenes.order_by("number").values_list("kind", flat=True)) == [
        "talking",
        "broll",
        "talking",
    ]


@pytest.fixture
def made(
    fake_model: FakeModel, checked_demo: None, steps: HeldSteps, say: Callable[..., None]
) -> None:
    """A finished ad with a filmed demonstration between two talking scenes."""
    finish(fake_model, steps, say)
    assemble(fake_model, say)


@chat_test
def test_a_finished_ad_passes_both_tests_and_the_command_says_why(
    made: None, session_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert code_tests.main([session_id]) == 0

    out = capsys.readouterr().out
    assert f"{session_id} [TBT]: demo floor pass: demo scene 2 (B-roll); the ending pass" in out
    assert (
        f"the ending pass (pass: end card held {END_CARD_SECONDS:.2f} s; "
        'pass: "Kiln & Co" said in scene 1)'
    ) in out
    assert "demo floor: 1/1 pass" in out
    assert "the ending: 1/1 pass" in out


@chat_test
def test_the_ads_manifest_skips_a_hidden_session(
    api: APIClient, session_id: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert api.delete(f"/api/sessions/{session_id}/").status_code == 204
    ads = tmp_path / "ads.json"
    ads.write_text(json.dumps({"hidden": session_id}))

    assert code_tests.main(["--ads", str(ads)]) == 0
    assert "0 of 0 ads finished" in capsys.readouterr().out


@chat_test
def test_an_ad_whose_names_are_never_heard_fails_the_ending(
    made: None, session_id: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    for clip in ProducedItem.objects.filter(kind="clip"):
        transcript = work.clip_transcript(clip)
        assert transcript is not None
        transcript.text = "It is lovely to hold."
        transcript.save(update_fields=["text"])
        # An old word result cannot replace what the transcript heard.
        clip.ruling = {**(clip.ruling or {}), "word_check": {"said": "Kiln & Co Stoneware Mug"}}
        clip.save(update_fields=["ruling"])

    ads = tmp_path / "ads.json"
    ads.write_text(json.dumps({"mug": session_id}))

    assert code_tests.main(["--ads", str(ads)]) == 1

    out = capsys.readouterr().out
    assert "mug [TBT]: demo floor pass: demo scene 2 (B-roll); the ending FAIL" in out
    assert '"Kiln & Co" or "Stoneware Mug" never heard' in out
    assert "name said: 0/1 pass" in out


@chat_test
def test_a_session_with_no_finished_ad_fails_and_is_named(
    checked: None, session_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert Job.objects.get().produced.filter(kind="finished_ad").count() == 0

    assert code_tests.main([session_id]) == 1

    assert f"{session_id}: no finished ad" in capsys.readouterr().out


@chat_test
def test_a_session_id_with_no_ad_at_all_is_named(capsys: pytest.CaptureFixture[str]) -> None:
    unknown = str(uuid.uuid4())

    assert code_tests.main([unknown]) == 1

    assert f"{unknown}: no finished ad" in capsys.readouterr().out


def ad(
    *scenes: tuple[str, str], heard: str | None = "", card: float | None = END_CARD_SECONDS
) -> Shipped:
    return Shipped(
        key="ad",
        scenes=[
            Scene(number, kind, style, heard)
            for number, (kind, style) in enumerate(scenes, start=1)
        ],
        brand="Hyperice",
        product_name="Hypervolt 2",
        end_card_seconds=card,
        end_card_photo=True,
    )


def test_a_talking_scene_in_the_doing_it_style_is_a_demo_and_other_styles_are_not() -> None:
    doing = ad(("talking", "selfie"), ("talking", "talking while doing it"), ("talking", ""))
    assert demo_floor(doing) == code_tests.Verdict(True, "demo scene 2 (talking while doing it)")
    # Talking all through, as a plan before talking styles had them: only B-roll counts.
    assert not demo_floor(ad(("talking", "selfie"), ("talking", ""), ("talking", ""))).passed


def test_the_end_card_must_play_its_photo_for_at_least_one_and_a_half_seconds() -> None:
    assert end_card(ad(card=1.5)).passed
    assert end_card(ad(card=1.49)) == code_tests.Verdict(False, "end card held 1.49 s, under 1.5 s")
    assert end_card(ad(card=None)) == code_tests.Verdict(False, "no end card")
    assert end_card(replace(ad(), end_card_photo=False)) == code_tests.Verdict(
        False, f"end card {END_CARD_SECONDS:.2f} s with no product photo"
    )


def test_either_name_counts_ignoring_case_punctuation_and_numbers_said_as_words() -> None:
    assert name_said(ad(("talking", ""), heard="Meet the hypervolt two.")).passed
    assert name_said(ad(("talking", ""), heard="From HYPER-ICE, today.")).passed
    unheard = name_said(ad(("talking", ""), ("broll", ""), heard=None))
    assert unheard == code_tests.Verdict(
        False, '"Hyperice" or "Hypervolt 2" never heard (scene 1, 2 has no transcript)'
    )


def test_a_scene_said_over_the_one_before_is_heard_but_is_no_demo() -> None:
    hidden = Shipped(
        key="ad",
        scenes=[
            Scene(1, "talking", "selfie", "Meet it."),
            Scene(2, "broll", "", "The Hypervolt 2 from Hyperice.", plays=False),
        ],
        brand="Hyperice",
        product_name="Hypervolt 2",
        end_card_seconds=2.0,
        end_card_photo=True,
    )

    assert not demo_floor(hidden).passed
    assert name_said(hidden).why == '"Hyperice" said in scene 2'


def test_a_name_is_heard_only_as_whole_words() -> None:
    ring = replace(ad(("talking", ""), heard="I bring it everywhere."), brand="Ring")
    assert not name_said(replace(ring, product_name="Video Doorbell")).passed
    assert name_said(ad(("talking", ""), heard="Liquid IV helps.")).passed is False
    liquid = replace(ad(("talking", ""), heard="Liquid IV helps."), brand="Liquid I.V.")
    assert name_said(liquid).passed


def test_a_plan_with_no_brand_says_so_and_one_with_no_names_fails() -> None:
    old = replace(ad(("talking", ""), heard="The hypervolt two."), brand="")
    assert name_said(old).why == '"Hypervolt 2" said in scene 1 (the plan has no brand)'
    nameless = replace(old, product_name="")
    assert name_said(nameless) == code_tests.Verdict(False, "the plan has no brand or product name")
