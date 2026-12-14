"""The test bench's redo (spec #1590, ticket #1594): a faked ad is made through the chat, then
one scene's starting or end picture step is run again with the checked-out code on copies of
the chat, and the run says whether the request the code sent is the saved one. Also the
helper that hands a saved chat's pictures to a new step and records what it made."""

import io
import json
import threading
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models import Max, Sum
from django.utils import timezone
from pytest_django import Settings as SettingsWrapper

from adforge import file_store
from agents import one_agent_changes, one_agent_scenes
from agents.loop import Refused
from agents.models import ToolCall
from bench import new_steps
from chat import session_copy
from chat.models import Session
from gateway.fake import FakeModel
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs.models import ProducedItem, Scene, SceneAgentRun

from .archived_cards import PICTURE_PASSES, checked_cards, made_card_ad  # noqa: F401 (fixtures)
from .conftest import HeldSteps
from .test_producer_broll import calling

pytestmark = [pytest.mark.django_db(transaction=True)]

FAILS_PRODUCT = {
    **PICTURE_PASSES,
    "product_same": {"passes": False, "says": "The handle is on the wrong side."},
}


@pytest.fixture(autouse=True)
def bench_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BENCH_ALLOWED", "1")


@pytest.fixture
def end_ad(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
) -> ProducedItem:
    """A finished ad whose scenes all hold a clip, and whose scene 2 has an end picture."""
    calling(
        fake_model,
        say,
        ("make_end_picture", {"scene": 2, "change": "The mug is lifted.", "keep": ["the mug"]}),
    )
    steps.run_held()
    return ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)


def snapshot(session: Session) -> dict[str, list[dict[str, Any]]]:
    return {
        model._meta.label: list(model._base_manager.filter(pk__in=pks).order_by("pk").values())
        for model, pks in session_copy.rows_of(session).items()
    }


def scene_picture(number: int) -> ProducedItem:
    return ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=number)


def saved_request(picture: ProducedItem) -> dict[str, Any]:
    handoff: dict[str, Any] = ModelCall.objects.get(output__file=picture.file).handoff
    return handoff


def run_command(name: str, *args: str) -> str:
    printed = io.StringIO()
    call_command(name, *args, stdout=printed)
    return printed.getvalue()


def redo(out: Path, session: Session, *args: str) -> str:
    return run_command("bench_redo", "--session", str(session.pk), *args, "--out", str(out))


def run_of(folder: Path) -> dict[str, Any]:
    kept: dict[str, Any] = json.loads((folder / "run.json").read_text())
    return kept


def test_a_redo_on_unchanged_code_sends_the_saved_request_and_leaves_the_chat_as_it_was(
    end_ad: ProducedItem, fake_model: FakeModel, tmp_path: Path
) -> None:
    session = end_ad.job.session
    assert session is not None
    picture = scene_picture(2)
    saved = saved_request(picture)
    before = snapshot(session)
    sessions = Session.objects.count()
    last_call = ModelCall.objects.aggregate(last=Max("pk"))["last"]
    edits_before = len(fake_model.edits_sent)
    fake_model.answer_unscripted("check_scene_picture", lambda _: FAILS_PRODUCT)

    printed = redo(
        tmp_path,
        session,
        "--ad",
        "1",
        "--scene",
        "2",
        "--what",
        "picture",
        "--label",
        "main",
        "--times",
        "3",
    )

    drawn = [sent for sent in fake_model.edits_sent[edits_before:] if sent[0] == saved["prompt"]]
    photos = [file_store.read(key) for key in saved["pictures"]]
    assert drawn == [(saved["prompt"], photos)] * 3
    folder = tmp_path / "main"
    run = run_of(folder)
    assert {
        key: run[key] for key in ("label", "command", "session", "ad", "scene", "what", "times")
    } == {
        "label": "main",
        "command": "redo",
        "session": str(session.pk),
        "ad": 1,
        "scene": 2,
        "what": "picture",
        "times": 3,
    }
    assert set(run["commit"]) == {"sha", "dirty"}
    assert [item["file"] for item in run["items"]] == [f"pictures/0{n}.png" for n in (1, 2, 3)]
    for item in run["items"]:
        assert (folder / item["file"]).is_file()
        assert item["error"] is None, item["error"]
        assert item["same_as_saved"] is True
        assert item["differences"] == []
        # The verdict the step's own picture check gave.
        assert item["check"] == {
            "product_same": "fail",
            "reason": "The handle is on the wrong side.",
        }
    # The saved chat is as it was, and no copy is left, nor any of its model calls.
    assert snapshot(session) == before
    assert Session.objects.count() == sessions
    assert ModelCall.objects.aggregate(last=Max("pk"))["last"] == last_call
    assert "main, 3 tries, product same: 0 of 3" in printed
    assert "0 of 3 differ from the saved request" in printed


def test_a_changed_prompt_builder_shows_its_added_line(
    made_card_ad: ProducedItem,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    monkeypatch.setattr(
        one_agent_scenes,
        "REAL_SIZE_LINE",
        one_agent_scenes.REAL_SIZE_LINE + "\nThe mug sits in the left third.",
    )

    redo(
        tmp_path,
        session,
        "--ad",
        "1",
        "--scene",
        "2",
        "--what",
        "picture",
        "--label",
        "new",
        "--times",
        "2",
    )

    for item in run_of(tmp_path / "new")["items"]:
        assert item["error"] is None, item["error"]
        assert item["same_as_saved"] is False
        assert item["differences"] == ["+ The mug sits in the left third."]


def test_an_end_picture_is_redone_and_a_scene_without_one_says_so(
    end_ad: ProducedItem, fake_model: FakeModel, tmp_path: Path
) -> None:
    session = end_ad.job.session
    assert session is not None
    saved = saved_request(end_ad)
    edits_before = len(fake_model.edits_sent)

    redo(
        tmp_path,
        session,
        "--ad",
        "1",
        "--scene",
        "2",
        "--what",
        "end-picture",
        "--label",
        "end",
        "--times",
        "2",
    )

    run = run_of(tmp_path / "end")
    assert run["what"] == "end-picture"
    for item in run["items"]:
        assert item["error"] is None, item["error"]
        assert item["file"] is not None
        assert item["same_as_saved"] is True
        assert item["check"]["product_same"] == "pass"
    assert [prompt for prompt, _ in fake_model.edits_sent[edits_before:]] == [saved["prompt"]] * 2

    with pytest.raises(CommandError, match="Ad 1, scene 1 has no end picture"):
        redo(
            tmp_path,
            session,
            "--ad",
            "1",
            "--scene",
            "1",
            "--what",
            "end-picture",
            "--label",
            "none",
        )


def test_a_scene_whose_picture_and_clip_tries_are_used_up_is_redone(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    picture = scene_picture(2)
    assert picture.step is not None and picture.step.tool_call.scene_run is not None
    SceneAgentRun.objects.filter(agent_fix__step__scene__number=2).update(
        starting_pictures=1, starting_picture_limit=1, clips=4
    )

    redo(
        tmp_path,
        session,
        "--ad",
        "1",
        "--scene",
        "2",
        "--what",
        "picture",
        "--label",
        "used",
        "--times",
        "1",
    )

    (item,) = run_of(tmp_path / "used")["items"]
    assert item["error"] is None, item["error"]
    assert item["file"] == "pictures/01.png"


def test_a_failed_try_lands_in_error_and_the_others_finish(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    fake_model.respond("draw_scene_picture", BlockedBySafetyFilter("content_policy_violation"))

    printed = redo(
        tmp_path,
        session,
        "--ad",
        "1",
        "--scene",
        "2",
        "--what",
        "picture",
        "--label",
        "old",
        "--times",
        "3",
    )

    items = run_of(tmp_path / "old")["items"]
    failed = [item for item in items if item["error"] is not None]
    assert len(failed) == 1
    assert failed[0]["file"] is None
    assert "safety" in failed[0]["error"].lower()
    assert [item["same_as_saved"] for item in items if item["error"] is None] == [True, True]
    assert "1 failed" in printed


def test_copies_are_kept_when_asked(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    sessions = Session.objects.count()
    started = timezone.now()

    printed = redo(
        tmp_path,
        session,
        "--ad",
        "1",
        "--scene",
        "2",
        "--what",
        "picture",
        "--label",
        "kept",
        "--times",
        "2",
        "--keep-copies",
    )

    copies = Session.objects.exclude(pk=session.pk)
    assert Session.objects.count() == sessions + 2
    for copied in copies:
        assert f"Copy kept: {copied.pk}" in printed
        # Hidden from workers while the bench worked in it, shown again once kept.
        assert copied.deleted_at is None
    # Each copy holds the calls its try made, and those are what the run cost.
    # (The copies' rows of the saved chat's calls keep their old times.)
    made = ModelCall.objects.filter(session__in=copies, created_at__gte=started)
    assert made.filter(purpose="draw_scene_picture").count() == 2
    run = run_of(tmp_path / "kept")
    assert Decimal(str(run["cost_usd"])) == made.aggregate(cost=Sum("cost_usd"))["cost"]


def test_the_sheet_lays_a_resend_and_a_redo_of_the_same_picture_side_by_side(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    run_command(
        "bench_resend",
        str(scene_picture(2).pk),
        "--label",
        "resend",
        "--times",
        "2",
        "--out",
        str(tmp_path),
    )
    redo(
        tmp_path,
        session,
        "--ad",
        "1",
        "--scene",
        "2",
        "--what",
        "picture",
        "--label",
        "redo",
        "--times",
        "2",
    )

    lines = run_command(
        "bench_sheet",
        str(tmp_path / "resend"),
        str(tmp_path / "redo"),
        "--out",
        str(tmp_path / "s.jpg"),
    ).splitlines()

    assert lines[0].startswith("resend, 2 tries, product same: 2 of 2")
    assert lines[1].startswith("redo, 2 tries, product same: 2 of 2")
    assert lines[1].endswith("0 of 2 differ from the saved request")
    assert (tmp_path / "s.jpg").is_file()


def test_the_helper_gives_flagged_pictures_to_a_new_step_and_records_its_run(
    end_ad: ProducedItem, tmp_path: Path
) -> None:
    session = end_ad.job.session
    assert session is not None
    flagged = scene_picture(2)
    flagged.ruling = {"status": "failed", "answers": FAILS_PRODUCT}
    flagged.save(update_fields=["ruling"])

    every = list(new_steps.saved_pictures(str(session.pk)))
    only_flagged = list(new_steps.saved_pictures(str(session.pk), flagged=True))

    assert sorted((saved.scene, saved.what) for saved in every) == [
        (1, "picture"),
        (2, "end-picture"),
        (2, "picture"),
        (3, "picture"),
    ]
    (one,) = only_flagged
    assert (one.ad, one.scene, one.what, one.item_id) == (1, 2, "picture", flagged.pk)
    assert one.file == flagged.file
    assert one.check.product_same == "fail"
    assert one.check.reason == "The handle is on the wrong side."
    assert one.references == tuple(saved_request(flagged)["pictures"])

    def redraw(saved: new_steps.SavedPicture) -> new_steps.Made:
        return new_steps.Made(data=file_store.read(saved.file))

    folder = new_steps.record_run(
        [(saved, redraw(saved)) for saved in only_flagged]
        + [(one, new_steps.Made(error="The finder found no product."))],
        label="redraw",
        out=tmp_path,
    )

    run = run_of(folder)
    assert run["command"] == "custom"
    assert run["session"] == str(session.pk)
    assert [item["file"] for item in run["items"]] == ["pictures/01.png", None]
    assert run["items"][1]["error"] == "The finder found no product."
    printed = run_command("bench_sheet", str(folder), "--out", str(tmp_path / "s.jpg"))
    assert printed.startswith("redraw, 2 tries, 1 failed")


def test_the_redo_refuses_where_it_is_not_allowed(
    monkeypatch: pytest.MonkeyPatch, settings: SettingsWrapper, tmp_path: Path
) -> None:
    args = [
        "--session",
        "any",
        "--ad",
        "1",
        "--scene",
        "1",
        "--what",
        "picture",
        "--label",
        "x",
        "--out",
        str(tmp_path),
    ]
    monkeypatch.delenv("BENCH_ALLOWED")
    with pytest.raises(CommandError, match="BENCH_ALLOWED"):
        call_command("bench_redo", *args)
    monkeypatch.setenv("BENCH_ALLOWED", "1")
    settings.AD_LIMIT_FROM = "2026-12-10"
    with pytest.raises(CommandError, match="AD_LIMIT_FROM"):
        call_command("bench_redo", *args)


def test_a_refusal_from_the_tool_lands_in_error_and_the_others_finish(
    made_card_ad: ProducedItem,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    checked = one_agent_changes.refuse_until_look_checked
    refused = threading.Lock()

    def refuse_once(scene: Scene) -> None:
        if refused.acquire(blocking=False):
            raise Refused("The look line hasn't been checked yet.")
        checked(scene)

    monkeypatch.setattr(one_agent_changes, "refuse_until_look_checked", refuse_once)

    printed = redo(
        tmp_path,
        session,
        "--ad",
        "1",
        "--scene",
        "2",
        "--what",
        "picture",
        "--label",
        "old",
        "--times",
        "3",
    )

    items = run_of(tmp_path / "old")["items"]
    failed = [item for item in items if item["error"] is not None]
    assert len(failed) == 1
    assert "The look line hasn't been checked yet." in failed[0]["error"]
    assert failed[0]["file"] is None
    assert [item["same_as_saved"] for item in items if item["error"] is None] == [True, True]
    assert "1 failed" in printed


def test_more_tries_than_the_bench_runs_at_once_are_refused(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    with pytest.raises(CommandError, match="--times must be from 1 to 8"):
        redo(
            tmp_path,
            session,
            "--ad",
            "1",
            "--scene",
            "2",
            "--what",
            "picture",
            "--label",
            "many",
            "--times",
            "9",
        )


def test_a_picture_saved_before_the_one_step_box_is_redone(
    end_ad: ProducedItem, fake_model: FakeModel, tmp_path: Path
) -> None:
    session = end_ad.job.session
    assert session is not None
    for call in ToolCall.objects.filter(session=session, tool="draw_scene_picture"):
        call.arguments = {k: v for k, v in call.arguments.items() if k != "one_step_because"}
        call.save(update_fields=["arguments"])
    saved = saved_request(scene_picture(2))
    fake_model.answer_unscripted("check_scene_picture", lambda _: FAILS_PRODUCT)

    redo(
        tmp_path,
        session,
        "--ad",
        "1",
        "--scene",
        "2",
        "--what",
        "picture",
        "--label",
        "old",
        "--times",
        "1",
    )

    [item] = run_of(tmp_path / "old")["items"]
    assert item["error"] is None, item["error"]
    assert item["same_as_saved"] is True
    assert saved["prompt"] in [sent[0] for sent in fake_model.edits_sent]
