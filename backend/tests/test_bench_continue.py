"""The test bench's continue from the Ideas card (spec #1590, ticket #1595): a faked chat is
brought to its open Ideas card, then `bench_continue` copies it, answers the copy's card,
and lets the Producer plan and draw in the command's own process with filming switched off.
The saved chat never changes, and the copies are gone afterwards unless kept."""

import io
import json
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models import Sum
from django.utils import timezone
from pytest_django import Settings

from agents.one_agent_filming import STOPPED_BEFORE_FILMING
from agents.plan_card import open_card
from bench import continue_from_ideas
from chat import session_copy
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ToolUse, Turn, TurnRequest
from jobs.models import Job, PlanCard, ProducedItem

from .conftest import ScriptedProducer, results_of
from .test_free_scene_plan import free_from_checked
from .test_one_agent_film import film, product_plan
from .test_one_agent_scene_pictures import draw
from .test_plan_card import _card_shown
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import free_plan_from

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

READY = "The pictures for every scene are ready."
QUESTION = "Should the mug be shown full of coffee, or empty?"
FAILS_PRODUCT = {
    **PICTURE_PASSES,
    "product_same": {"passes": False, "says": "The handle is on the wrong side."},
}


@pytest.fixture(autouse=True)
def bench_allowed(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setenv("BENCH_ALLOWED", "1")
    settings.STOP_BEFORE_FILMING = False
    # No Celery worker runs beside the tests.
    monkeypatch.setattr(continue_from_ideas, "a_worker_listens", lambda: False)


@pytest.fixture
def at_the_card(producer: ScriptedProducer, product_page_url: str, session_id: str) -> Session:
    """A chat that waits at its open Ideas card, nothing running."""
    _card_shown(producer, product_page_url)
    saved = Session.objects.get(pk=session_id)
    assert open_card(saved) is not None and not saved.producer_running
    return saved


def plan_and_draw(fake_model: FakeModel) -> None:
    """Every copy's Producer, after the card's answer, writes a two-scene plan and draws both
    pictures; woken by the pictures, it tries to film them, and then says they are ready.
    Each turn follows from where its own chat is, as copies work side by side."""
    arguments = product_plan() | {"idea": "Show the product in a familiar moment.", "key_moment": 1}
    arguments["scenes"] = [free_from_checked(scene) for scene in arguments["scenes"]]

    def where_it_is(request: TurnRequest) -> Turn:
        conversation = request.handoff.conversation
        used = {item.tool for item in conversation if isinstance(item, ToolUse)}
        if "write_plan" not in used:
            return turn(calls=[("write_plan", free_plan_from(arguments)), draw(), draw(2)])
        if "film" in used:
            return turn(says=READY)
        if isinstance(conversation[-1], ToolUse):
            return turn(says="I'm drawing both pictures.")
        return turn(calls=[film(), film(2)])

    fake_model.answer_unscripted("produce", where_it_is)


def snapshot(session: Session) -> dict[str, list[dict[str, Any]]]:
    return {
        model._meta.label: list(model._base_manager.filter(pk__in=pks).order_by("pk").values())
        for model, pks in session_copy.rows_of(session).items()
    }


def run_command(*args: str) -> str:
    printed = io.StringIO()
    call_command("bench_continue", *args, stdout=printed)
    return printed.getvalue()


def run_of(folder: Path) -> dict[str, Any]:
    kept: dict[str, Any] = json.loads((folder / "run.json").read_text())
    return kept


def test_the_copy_is_answered_with_the_producers_picks_and_draws_without_filming(
    at_the_card: Session, fake_model: FakeModel, tmp_path: Path
) -> None:
    saved = at_the_card
    before = snapshot(saved)
    sessions_before = set(Session.objects.values_list("pk", flat=True))
    plan_and_draw(fake_model)
    fake_model.answer_unscripted("check_scene_picture", lambda _: FAILS_PRODUCT)

    printed = run_command("--session", str(saved.pk), "--label", "new", "--out", str(tmp_path))

    folder = tmp_path / "new"
    run = run_of(folder)
    assert {key: run[key] for key in ("label", "command", "session", "times")} == {
        "label": "new",
        "command": "continue",
        "session": str(saved.pk),
        "times": 1,
    }
    pictures = [item for item in run["items"] if item["file"]]
    assert [(item["try_number"], item["ad"], item["scene"]) for item in pictures] == [
        (1, 1, 1),
        (1, 1, 2),
    ]
    assert all((folder / item["file"]).is_file() for item in pictures)
    assert [item["check"] for item in pictures] == [
        {"product_same": "fail", "reason": "The handle is on the wrong side."}
    ] * 2
    assert all(item["error"] is None for item in run["items"])
    # No clip was asked for: the film tool answered that filming is off (see the next test).
    assert fake_model.broll_clips_asked == []
    scenes = (folder / "scenes.md").read_text()
    assert "# Try 1" in scenes and "## Ad 1: Show the product in a familiar moment." in scenes
    for shows in ("in the light", "from a second angle"):
        assert shows in scenes
    assert scenes.count("- draw_scene_picture:") == 2 and '"real_size"' in scenes
    assert set(run["cost_split"]) == {"claude", "other"}
    assert run["cost_usd"] == pytest.approx(sum(run["cost_split"].values()))
    assert "new, 1 tries, product same: 0 of 2" in printed
    # The saved chat is unchanged, and its copy is gone.
    assert snapshot(Session.objects.get(pk=saved.pk)) == before
    assert set(Session.objects.values_list("pk", flat=True)) == sessions_before


def test_ideas_ticks_the_ideas_named_and_keep_copies_keeps_the_copy(
    at_the_card: Session, fake_model: FakeModel, tmp_path: Path
) -> None:
    plan_and_draw(fake_model)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    started = timezone.now()
    spent_before = ModelCall.objects.filter(session=at_the_card).aggregate(cost=Sum("cost_usd"))

    run_command(
        "--session",
        str(at_the_card.pk),
        "--label",
        "first",
        "--ideas",
        "0",
        "--keep-copies",
        "--out",
        str(tmp_path),
    )

    copy = Session.objects.exclude(pk=at_the_card.pk).get()
    card = PlanCard.objects.get(session=copy)
    assert card.answer is not None and card.answer["plan"] == [0]
    assert Job.objects.filter(session=copy).count() == 1
    assert results_of("film") == [STOPPED_BEFORE_FILMING] * 2
    assert fake_model.broll_clips_asked == []
    run = run_of(tmp_path / "first")
    assert run["what"] == "ideas 0"
    # Only the calls the try made are counted, not the saved chat's that the copy carries.
    assert spent_before["cost"] > 0
    made = ModelCall.objects.filter(created_at__gte=started)
    claude = made.filter(model__startswith="claude").aggregate(cost=Sum("cost_usd"))["cost"]
    other = made.exclude(model__startswith="claude").aggregate(cost=Sum("cost_usd"))["cost"]
    assert claude > 0 and other > 0
    assert run["cost_split"] == {
        "claude": pytest.approx(float(claude)),
        "other": pytest.approx(float(other)),
    }
    assert [item["check"]["product_same"] for item in run["items"]] == ["pass", "pass"]


def test_two_times_gives_two_independent_tries_and_the_sheet_lays_runs_side_by_side(
    at_the_card: Session, fake_model: FakeModel, tmp_path: Path
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    for label in ("old", "new"):
        plan_and_draw(fake_model)
        run_command(
            "--session", str(at_the_card.pk), "--label", label, "--times", "2",
            "--out", str(tmp_path),
        )  # fmt: skip

    runs = {label: run_of(tmp_path / label) for label in ("old", "new")}
    for run in runs.values():
        assert run["times"] == 2
        assert sorted(
            (item["try_number"], item["scene"]) for item in run["items"] if item["file"]
        ) == [(1, 1), (1, 2), (2, 1), (2, 2)]
        assert len({item["file"] for item in run["items"]}) == 4
    assert "# Try 1" in (tmp_path / "old" / "scenes.md").read_text()
    assert "# Try 2" in (tmp_path / "old" / "scenes.md").read_text()
    assert Session.objects.count() == 1

    printed = io.StringIO()
    out = tmp_path / "sheet.jpg"
    call_command("bench_sheet", str(tmp_path / "old"), str(tmp_path / "new"), "--out", str(out),
                 stdout=printed)  # fmt: skip
    lines = printed.getvalue().splitlines()
    assert lines[0].startswith("old, 2 tries, product same: 4 of 4")
    assert lines[1].startswith("new, 2 tries, product same: 4 of 4")
    assert out.is_file()


def test_a_producer_that_asks_the_owner_ends_its_try_with_the_question(
    at_the_card: Session, fake_model: FakeModel, tmp_path: Path
) -> None:
    fake_model.respond("produce", turn(says=QUESTION))

    printed = run_command(
        "--session", str(at_the_card.pk), "--label", "asks", "--out", str(tmp_path)
    )

    run = run_of(tmp_path / "asks")
    assert run["items"] == [
        {
            "file": None,
            "kind": "picture",
            "check": {"product_same": "not asked", "reason": ""},
            "same_as_saved": "not compared",
            "differences": [],
            "error": QUESTION,
            "seconds": None,
            "played": [],
            "try_number": 1,
            "ad": None,
            "scene": None,
            "what": None,
        }
    ]
    assert QUESTION in (tmp_path / "asks" / "scenes.md").read_text()
    assert "1 failed" in printed
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()


def test_a_chat_without_an_open_ideas_card_is_refused(
    producer: ScriptedProducer, session_id: str, tmp_path: Path
) -> None:
    producer.told("Hello there.", "Hi! Send me your product's link.")

    with pytest.raises(CommandError, match="no open Ideas card"):
        run_command("--session", session_id, "--label", "x", "--out", str(tmp_path))
    assert Session.objects.count() == 1
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize(
    ("allowed", "limit", "refusal"),
    [
        (None, "", "BENCH_ALLOWED=1"),
        ("1", "2026-12-10", "AD_LIMIT_FROM"),
    ],
)
def test_the_command_refuses_where_the_bench_isnt_allowed(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    tmp_path: Path,
    allowed: str | None,
    limit: str,
    refusal: str,
) -> None:
    if allowed is None:
        monkeypatch.delenv("BENCH_ALLOWED")
    settings.AD_LIMIT_FROM = limit

    with pytest.raises(CommandError, match=refusal):
        run_command("--session", "x", "--label", "x", "--out", str(tmp_path))


def test_ideas_the_card_doesnt_have_end_the_try_with_the_cards_refusal(
    at_the_card: Session, tmp_path: Path
) -> None:
    run_command(
        "--session", str(at_the_card.pk), "--label", "wrong", "--ideas", "7",
        "--out", str(tmp_path),
    )  # fmt: skip

    [item] = run_of(tmp_path / "wrong")["items"]
    assert item["file"] is None
    assert item["error"].startswith("The Ideas card refused the answer:")
    assert Session.objects.count() == 1


@pytest.mark.parametrize(
    ("arguments", "refusal"),
    [
        (["--times", "0"], "at least 1"),
        (["--ideas", "first"], "idea numbers from 0"),
    ],
)
def test_wrong_options_are_refused(
    at_the_card: Session, tmp_path: Path, arguments: list[str], refusal: str
) -> None:
    with pytest.raises(CommandError, match=refusal):
        run_command("--session", str(at_the_card.pk), "--label", "x", *arguments,
                    "--out", str(tmp_path))  # fmt: skip
    assert Session.objects.count() == 1


def test_a_chat_still_working_or_a_running_worker_is_refused(
    at_the_card: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Session.objects.filter(pk=at_the_card.pk).update(producer_running=True)
    with pytest.raises(CommandError, match="still working"):
        run_command("--session", str(at_the_card.pk), "--label", "x", "--out", str(tmp_path))

    Session.objects.filter(pk=at_the_card.pk).update(producer_running=False)
    monkeypatch.setattr(continue_from_ideas, "a_worker_listens", lambda: True)
    with pytest.raises(CommandError, match="Celery worker is running"):
        run_command("--session", str(at_the_card.pk), "--label", "x", "--out", str(tmp_path))
    assert Session.objects.count() == 1


def test_a_producer_that_asks_with_a_picture_missing_names_the_scene_left(
    at_the_card: Session, fake_model: FakeModel, tmp_path: Path
) -> None:
    arguments = product_plan() | {"idea": "Show the product in a familiar moment.", "key_moment": 1}
    arguments["scenes"] = [free_from_checked(scene) for scene in arguments["scenes"]]
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)

    def where_it_is(request: TurnRequest) -> Turn:
        used = {item.tool for item in request.handoff.conversation if isinstance(item, ToolUse)}
        if "write_plan" not in used:
            return turn(calls=[("write_plan", free_plan_from(arguments)), draw()])
        return turn(says=QUESTION)

    fake_model.answer_unscripted("produce", where_it_is)

    run_command("--session", str(at_the_card.pk), "--label", "half", "--out", str(tmp_path))

    items = run_of(tmp_path / "half")["items"]
    assert [(item["scene"], item["error"]) for item in items] == [
        (1, None),
        (None, f"{QUESTION} (No picture yet: ad 1 scene 2.)"),
    ]
