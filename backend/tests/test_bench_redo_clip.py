"""The test bench's clip and join redo (spec #1590, ticket #1596): a faked ad is made through
the chat, then one scene's clip is filmed again, or the ad joined again, with the checked-out
code on copies of the chat, and the run says whether the clip's request is the saved one."""

import io
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from adforge import file_store
from agents import one_agent_filming
from bench import clip_request
from chat import session_copy
from chat.models import Session
from gateway.fake import FakeModel
from gateway.types import ClipFailed
from jobs import stale
from jobs.models import ProducedItem, Scene, SceneAgentRun

from .archived_cards import checked_cards, made_card_ad  # noqa: F401 (fixtures)

pytestmark = [pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def bench_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BENCH_ALLOWED", "1")


def snapshot(session: Session) -> dict[str, list[dict[str, Any]]]:
    return {
        model._meta.label: list(model._base_manager.filter(pk__in=pks).order_by("pk").values())
        for model, pks in session_copy.rows_of(session).items()
    }


def run_command(name: str, *args: str) -> str:
    printed = io.StringIO()
    call_command(name, *args, stdout=printed)
    return printed.getvalue()


def redo(out: Path, session: Session, *args: str) -> str:
    return run_command("bench_redo", "--session", str(session.pk), *args, "--out", str(out))


def run_of(folder: Path) -> dict[str, Any]:
    kept: dict[str, Any] = json.loads((folder / "run.json").read_text())
    return kept


def saved_clip(number: int) -> ProducedItem:
    clip = stale.current_clip(Scene.objects.get(job__number=1, number=number))
    assert clip is not None
    return clip


def redo_clip(out: Path, session: Session, label: str, *more: str) -> str:
    return redo(
        out, session, "--ad", "1", "--scene", "2", "--what", "clip", "--label", label, *more
    )


def test_a_clip_redone_on_unchanged_code_sends_the_saved_request(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    saved = saved_clip(2)
    assert saved.sent is not None
    (asked_before,) = [
        each for each in fake_model.broll_clips_asked if each["prompt"] == saved.sent["prompt"]
    ]
    asked = len(fake_model.broll_clips_asked)
    before = snapshot(session)
    sessions = Session.objects.count()

    printed = redo_clip(tmp_path, session, "main")

    # One clip per try, by default two, each asked for as the saved one was.
    assert fake_model.broll_clips_asked[asked:] == [asked_before] * 2
    folder = tmp_path / "main"
    run = run_of(folder)
    assert (run["command"], run["what"], run["ad"], run["scene"], run["times"]) == (
        "redo",
        "clip",
        1,
        2,
        2,
    )
    assert [item["file"] for item in run["items"]] == ["clips/01.mp4", "clips/02.mp4"]
    for item in run["items"]:
        assert item["error"] is None, item["error"]
        assert item["kind"] == "clip"
        assert (folder / item["file"]).is_file()
        assert item["same_as_saved"] is True, item["differences"]
        assert item["differences"] == []
        # The clip judge's ruling on the new clip, as the step ran it.
        assert item["check"]["product_same"] == "pass"
    # Each try paid for its clip, and the run says so.
    assert run["cost_usd"] > 0
    assert snapshot(session) == before
    assert Session.objects.count() == sessions
    assert "main, 2 tries, product same: 2 of 2" in printed
    assert "0 of 2 differ from the saved request" in printed


def test_a_changed_video_prompt_builder_shows_its_added_line(
    made_card_ad: ProducedItem,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    built = one_agent_filming._film_prompt

    def with_a_new_line(*args: Any, **kwargs: Any) -> str:
        return built(*args, **kwargs) + "\nThe camera holds still at the end."

    monkeypatch.setattr(one_agent_filming, "_film_prompt", with_a_new_line)

    redo_clip(tmp_path, session, "new", "--times", "1")

    (item,) = run_of(tmp_path / "new")["items"]
    assert item["error"] is None, item["error"]
    assert item["same_as_saved"] is False
    assert "+ The camera holds still at the end." in item["differences"]


def test_a_finished_scene_whose_clip_tries_are_used_up_is_filmed_again(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    SceneAgentRun.objects.filter(agent_fix__step__scene__number=2).update(clips=4)
    asked = len(fake_model.broll_clips_asked)

    redo_clip(tmp_path, session, "used", "--times", "1")

    (item,) = run_of(tmp_path / "used")["items"]
    assert item["error"] is None, item["error"]
    assert item["file"] == "clips/01.mp4"
    assert len(fake_model.broll_clips_asked) == asked + 1


def test_a_provider_failure_lands_in_error_and_the_other_tries_finish(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    fake_model.respond("make_clip", ClipFailed("The video service refused the picture."))

    printed = redo_clip(tmp_path, session, "old", "--times", "3")

    items = run_of(tmp_path / "old")["items"]
    failed = [item for item in items if item["error"] is not None]
    assert len(failed) == 1
    assert failed[0]["file"] is None
    assert "refused the picture" in failed[0]["error"]
    assert [item["same_as_saved"] for item in items if item["error"] is None] == [True, True]
    assert "1 failed" in printed


def test_a_refusal_from_the_film_tool_lands_in_error(
    made_card_ad: ProducedItem,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    checked = one_agent_filming.FilmScene.example_items
    refused = threading.Lock()

    def refuse_once(self: one_agent_filming.FilmScene, *args: Any, **kwargs: Any) -> Any:
        if refused.acquire(blocking=False):
            from agents.loop import Refused as ToolRefused

            raise ToolRefused("Choose example pictures for the product option.")
        return checked(self, *args, **kwargs)

    monkeypatch.setattr(one_agent_filming.FilmScene, "example_items", refuse_once)

    redo_clip(tmp_path, session, "old", "--times", "2")

    items = run_of(tmp_path / "old")["items"]
    (failed,) = [item for item in items if item["error"] is not None]
    assert "Choose example pictures for the product option." in failed["error"]
    assert failed["file"] is None


def test_the_ad_is_joined_again_without_a_paid_call(
    made_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    before = snapshot(session)
    sessions = Session.objects.count()
    asked = (
        len(fake_model.asked),
        len(fake_model.turns_taken),
        len(fake_model.clips_submitted),
        len(fake_model.edits_sent),
        len(fake_model.music),
    )

    printed = redo(tmp_path, session, "--ad", "1", "--what", "join", "--label", "joined")

    folder = tmp_path / "joined"
    run = run_of(folder)
    assert (run["what"], run["times"], run["scene"], run["cost_usd"]) == ("join", 1, None, 0.0)
    (item,) = run["items"]
    assert item["error"] is None, item["error"]
    assert item["file"] == "clips/01.mp4"
    assert (folder / item["file"]).is_file()
    assert item["seconds"] == pytest.approx(made_card_ad.seconds, abs=0.01)
    assert [part["scene"] for part in item["played"]] == [1, 2, 3]
    assert item["played"] == [
        {"scene": cut["scene"], "start": cut["start"], "end": cut["end"]}
        for cut in made_card_ad.cuts
    ]
    assert (
        len(fake_model.asked),
        len(fake_model.turns_taken),
        len(fake_model.clips_submitted),
        len(fake_model.edits_sent),
        len(fake_model.music),
    ) == asked
    assert snapshot(session) == before
    assert Session.objects.count() == sessions
    assert f"length {item['seconds']:.1f} s" in printed
    assert "scene 1 " in printed


def test_a_set_saved_without_clips_says_so(
    made_card_ad: ProducedItem,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    clips = {clip.file for clip in ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP)} | {
        made_card_ad.file
    }
    exists = file_store.exists
    monkeypatch.setattr(file_store, "exists", lambda key: key not in clips and exists(key))

    for what in ("clip", "join"):
        with pytest.raises(CommandError, match="saved without clips"):
            redo(tmp_path, session, "--ad", "1", "--scene", "2", "--what", what, "--label", what)


def test_a_clip_or_picture_redo_needs_a_scene(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    with pytest.raises(CommandError, match="--scene"):
        redo(tmp_path, session, "--ad", "1", "--what", "clip", "--label", "x")


def test_the_sheet_lays_two_clip_runs_side_by_side_as_frames(
    made_card_ad: ProducedItem,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    redo_clip(tmp_path, session, "old", "--times", "1")
    redo_clip(tmp_path, session, "new", "--times", "2")
    redo(tmp_path, session, "--ad", "1", "--what", "join", "--label", "joined")

    lines = run_command(
        "bench_sheet",
        str(tmp_path / "old"),
        str(tmp_path / "new"),
        str(tmp_path / "joined"),
        "--out",
        str(tmp_path / "s.jpg"),
    ).splitlines()

    assert lines[0].startswith("old, 1 tries")
    assert lines[1].startswith("new, 2 tries")
    assert any(line.startswith("joined, 1 tries") for line in lines)
    assert any("length" in line for line in lines)
    assert (tmp_path / "s.jpg").is_file()


def test_clip_differences_name_the_prompt_lines_and_other_settings() -> None:
    saved = clip_request.ClipRequest(
        prompt="A mug on a table.\nSoft light.",
        settings={"seconds": 5, "starting_picture": "a.png", "pictures": ["x.png"]},
    )
    sent = clip_request.ClipRequest(
        prompt="A mug on a table.\nHard light.",
        settings={"seconds": 6, "starting_picture": "a.png", "pictures": ["x.png", "y.png"]},
    )

    assert clip_request.differences(saved, saved) == []
    assert clip_request.differences(saved, sent) == [
        "- Soft light.",
        "+ Hard light.",
        "pictures: ['x.png'] -> ['x.png', 'y.png']",
        "seconds: 5 -> 6",
    ]


def test_a_copy_is_hidden_from_workers_while_its_clip_is_filmed(
    made_card_ad: ProducedItem,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    session = made_card_ad.job.session
    assert session is not None
    built = one_agent_filming._film_prompt
    hidden: list[bool] = []

    def watching(scene: Scene, *args: Any, **kwargs: Any) -> str:
        copy = scene.job.session
        assert copy is not None
        copy.refresh_from_db()
        hidden.append(copy.deleted_at is not None)
        return built(scene, *args, **kwargs)

    monkeypatch.setattr(one_agent_filming, "_film_prompt", watching)

    redo_clip(tmp_path, session, "hidden", "--times", "1")

    assert hidden and all(hidden)
    assert Session.objects.get(pk=session.pk).deleted_at is None
