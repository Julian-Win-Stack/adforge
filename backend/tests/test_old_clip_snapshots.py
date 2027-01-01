"""Clip snapshots older than 7 days are deleted every night (#1751), and whoever kept their
keys cuts fresh ones from the clip."""

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from celery.schedules import crontab
from pytest_django import Settings

from adforge import file_store
from agents import see
from agents.scene_agent import media
from jobs import clip_judge, tasks
from jobs.models import ProducedItem

_DAY = 24 * 60 * 60


def _stored(name: str, *, days_old: float) -> Path:
    path = file_store.path_of(file_store.save(name, b"x" * 1000))
    stamp = time.time() - days_old * _DAY
    os.utime(path, (stamp, stamp))
    return path


def test_the_nightly_clean_up_deletes_only_clip_snapshots_older_than_7_days() -> None:
    old = [
        _stored("clip_frame.jpg", days_old=8),
        _stored("clip_frame.jpg", days_old=9),  # stored with Django's unique suffix
        _stored("clip_frames.jpg", days_old=30),
    ]
    assert old[1].name.startswith("clip_frame_") and old[1].name != "clip_frame.jpg"
    kept = [
        _stored("clip_frames.jpg", days_old=6),
        _stored("starting_picture.jpg", days_old=30),
        _stored("new_clip_frame_ab12.jpg", days_old=30),
        _stored("clip_frames.json", days_old=30),
        _stored("clip.mp4", days_old=30),
        _stored("my_clip_frame.jpg", days_old=30),
    ]
    assert tasks.delete_old_clip_snapshots() == (3, 3000)
    assert [path.exists() for path in old] == [False] * len(old)
    assert [path.exists() for path in kept] == [True] * len(kept)
    # Run again, or after a stop halfway: nothing left to delete, nothing fails.
    assert tasks.delete_old_clip_snapshots() == (0, 0)


def test_the_clean_up_runs_once_a_night(settings: Settings) -> None:
    [entry] = [
        each
        for each in settings.CELERY_BEAT_SCHEDULE.values()
        if each["task"] == "jobs.tasks.delete_old_clip_snapshots"
    ]
    assert isinstance(entry["schedule"], crontab)
    schedule: Any = entry["schedule"]
    assert (schedule.hour, schedule.minute) == ({11}, {17})  # 3:17 AM Pacific


def _frame(name: str, at: float) -> dict[str, Any]:
    return {"times": [at], "key": file_store.save(name, b"frame")}


@pytest.fixture
def fresh(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """What cutting the clip again gives, cut only when asked for."""
    cut = [{"times": [0.0], "key": "fresh_frame.jpg"}]

    def cut_pictures(clip: str, *, beside: int, sets: Any = clip_judge.PICTURE_SETS) -> Any:
        return {name: cut for name in sets}

    monkeypatch.setattr(clip_judge, "cut_pictures", cut_pictures)
    monkeypatch.setattr(media, "_cut_each_second", lambda clip: cut)
    # The frames themselves, not the sheets joined from them.
    monkeypatch.setattr(media, "_four_to_a_picture", lambda kept, label: kept)
    return cut


def _clip(frames: list[dict[str, Any]]) -> ProducedItem:
    return ProducedItem(file="clip.mp4", ruling={"pictures": {"frames": frames}})


def test_see_and_the_scene_agent_reuse_kept_frames_while_every_file_is_there(
    fresh: list[dict[str, Any]],
) -> None:
    kept = [_frame("clip_frame.jpg", 0.0), _frame("clip_frame.jpg", 1.0)]
    clip = _clip(kept)
    assert see.frames(clip) == kept
    frames: list[Any] = media._frames(clip, "Clip")
    each_second: list[Any] = media.new_clip_frames(clip, "Clip")
    assert frames == each_second == kept


def test_see_and_the_scene_agent_cut_fresh_frames_when_a_kept_one_was_deleted(
    fresh: list[dict[str, Any]],
) -> None:
    kept = [_frame("clip_frame.jpg", 0.0), _frame("clip_frame.jpg", 1.0)]
    file_store.delete(kept[1]["key"])
    clip = _clip(kept)
    assert see.frames(clip) == fresh
    frames: list[Any] = media._frames(clip, "Clip")
    each_second: list[Any] = media.new_clip_frames(clip, "Clip")
    assert frames == each_second == fresh


def test_a_rejudge_cuts_fresh_pictures_when_a_kept_one_was_deleted(
    fresh: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    references = [{"label": "Image 1", "key": file_store.save("start.jpg", b"start")}]
    monkeypatch.setattr(clip_judge, "sent_references", lambda sent: references)
    kept = {
        "frames": [_frame("clip_frame.jpg", 0.0)],
        "sides": [_frame("clip_frame.jpg", 0.0)],
        "references": references,
    }
    clip = ProducedItem(file="clip.mp4", ruling={"pictures": kept})
    sent: Any = SimpleNamespace(starting_picture=None)
    assert clip_judge.judged_pictures(clip, sent) == kept

    file_store.delete(kept["sides"][0]["key"])
    assert clip_judge.judged_pictures(clip, sent) == {
        "frames": fresh,
        "sides": fresh,
        "references": references,
    }


def test_a_video_piece_whose_kept_frames_were_deleted_is_cut_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cuts: list[str] = []

    def cut_piece(piece: str, most: int) -> bytes:
        cuts.append(piece)
        return json.dumps([_frame("clip_frame.jpg", 0.0)]).encode()

    monkeypatch.setattr(clip_judge, "_cut_piece", cut_piece)
    first = clip_judge.piece_frames("piece.mp4")
    assert clip_judge.piece_frames("piece.mp4") == first
    assert len(cuts) == 1

    file_store.delete(first[0]["key"])
    again = clip_judge.piece_frames("piece.mp4")
    assert len(cuts) == 2
    assert file_store.exists(again[0]["key"])


def test_a_snapshot_still_shown_counts_its_age_from_then() -> None:
    old = _stored("clip_frame.jpg", days_old=8)
    clip = _clip([{"times": [0.0], "key": old.name}])
    assert clip_judge.kept_frames(clip)
    assert tasks.delete_old_clip_snapshots() == (0, 0)
    assert old.exists()
