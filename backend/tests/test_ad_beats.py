"""The clothes ad's beats: found once per track, told before the cuts, and each cut's place
against them in the set_cut_windows answer."""

import io
import wave
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone

from adforge import file_store
from agents import beat_note, changing_facts
from agents.loop import _conversation
from agents.models import SystemNote, ToolCall
from agents.producer import PRODUCER
from chat.models import Session
from gateway.fake import FakeModel
from gateway.types import Happened
from jobs import ad_beats, assembly, beats, notices, work
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import ScriptedProducer, given_to_the_producer, results_of
from .test_assembly import clip
from .test_beats import track
from .test_mixed_assembly import _finished_clip, _music_only_plan
from .test_plan_card_checks import ad  # noqa: F401 (a fixture)

TRY_ON = {"idea": {"title": "Clothes", "story_shape": "try-on"}}
OPENING = "Cutting the clothes ad. The beats of this ad's music, in seconds from the start"


def _music(job: Job, sound: bytes | None = None) -> ProducedItem:
    file = file_store.save("music.wav", track(10, 0.5) if sound is None else sound)
    return work._keep_music(job, file, "steady", 10)


def _scene(job: Job, number: int, *, filmed: bool, kept: bool = False) -> Scene:
    scene = job.scenes.create(
        number=number, kind=Scene.Kind.SILENT, sound="music", on_screen="person", seconds=2
    )
    if filmed:
        _film(scene)
    if kept:
        Scene.objects.filter(pk=scene.pk).update(status=Scene.Status.FINISHED)
    return scene


def _film(scene: Scene) -> None:
    assert scene.job.session is not None
    call = ToolCall.objects.create(
        session=scene.job.session,
        job=scene.job,
        agent="producer",
        tool="film",
        call_id=f"film-{scene.number}",
        arguments={},
        finished_at=timezone.now(),
    )
    scene.produced.create(
        job=scene.job,
        step=scene.steps.create(
            tool_call=call,
            kind=SceneStep.Kind.FILM_SCENE,
            status=SceneStep.Status.FINISHED,
            **SceneStep.snapshot(scene),
        ),
        kind=ProducedItem.Kind.CLIP,
        file="clips/one.mp4",
        seconds=3,
    )


def _clothes(job: Job) -> Session:
    job.chosen_plan = TRY_ON
    job.save(update_fields=["chosen_plan"])
    assert job.session is not None
    return job.session


def _before_a_turn(session: Session) -> list[Happened]:
    """What the next Producer turn is given, after the app added what changed."""
    conversation, read, _, _ = _conversation(PRODUCER, session)
    changing_facts.tell_changes(session, conversation, read)
    return _conversation(PRODUCER, session)[0]


def _notes(given: list[Happened]) -> list[str]:
    texts = [getattr(item, "text", "") for item in given]
    return [text for text in texts if OPENING in text or beat_note.NO_BEAT_NOTE in text]


@pytest.mark.django_db
def test_the_note_comes_once_when_the_music_is_last(ad: Job) -> None:  # noqa: F811
    session = _clothes(ad)
    _scene(ad, 1, filmed=True, kept=True)
    assert _notes(_before_a_turn(session)) == []

    music = _music(ad)
    given = _before_a_turn(session)

    [note] = _notes(given)
    assert getattr(given[-1], "text", "") == note
    # 2 planned seconds, the end card's 3.4 and 4 more. The first knock is at 0.3 of the file.
    told = note.split("start of the ad: ")[1].split(". That")[0].split(", ")
    assert len(told) in (18, 19) and float(told[-1]) <= 9.4
    assert "about 120 beats a minute" in note
    assert _before_a_turn(session) == given
    assert music.beats is not None


@pytest.mark.django_db
def test_the_note_comes_once_when_the_last_clip_is_last(ad: Job) -> None:  # noqa: F811
    """Before it is kept: one answer can keep the last clip and set the windows."""
    session = _clothes(ad)
    _music(ad)
    _scene(ad, 1, filmed=True, kept=True)
    last = _scene(ad, 2, filmed=False)
    assert _notes(_before_a_turn(session)) == []

    _film(last)
    assert len(_notes(_before_a_turn(session))) == 1
    Scene.objects.filter(pk=last.pk).update(status=Scene.Status.FINISHED)
    assert len(_notes(_before_a_turn(session))) == 1


@pytest.mark.django_db
def test_a_second_track_gets_its_own_note_at_the_end(ad: Job) -> None:  # noqa: F811
    session = _clothes(ad)
    _scene(ad, 1, filmed=True, kept=True)
    _music(ad)
    before = _before_a_turn(session)
    _music(ad, track(10, None))

    after = _before_a_turn(session)

    assert after[: len(before)] == before
    assert len(_notes(after)) == 2
    assert _notes(after)[-1].endswith(beat_note.NO_BEAT_NOTE)


@pytest.mark.django_db
def test_a_note_a_summary_cut_away_comes_back(ad: Job) -> None:  # noqa: F811
    session = _clothes(ad)
    _scene(ad, 1, filmed=True, kept=True)
    _music(ad)
    given = _before_a_turn(session)

    assert beat_note.tell(session, given) is False
    assert beat_note.tell(session, []) is True


@pytest.mark.django_db
def test_every_other_ad_hears_nothing_and_its_track_is_not_read(
    ad: Job,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ad_beats, "beats_from_first_sound", lambda _: pytest.fail("looked"))
    _scene(ad, 1, filmed=True, kept=True)
    music = _music(ad)
    assert ad.session is not None

    assert _notes(_before_a_turn(ad.session)) == []
    assert music.beats is None


@pytest.mark.django_db
def test_a_failed_look_is_noticed_once_and_never_told_as_no_beat(
    ad: Job,  # noqa: F811
) -> None:
    session = _clothes(ad)
    _scene(ad, 1, filmed=True, kept=True)
    music = _music(ad, b"not music")

    assert _notes(_before_a_turn(session)) == []
    assert _notes(_before_a_turn(session)) == []
    assert music.beats == {"failed": "CalledProcessError"}
    ad.refresh_from_db()
    assert [w["kind"] for w in ad.ad_warnings].count(notices.BEATS_NOT_FOUND.name) == 1


def test_beats_count_from_the_first_sound_the_ad_plays() -> None:
    out = io.BytesIO()
    with wave.open(io.BytesIO(track(6, 0.5))) as song, wave.open(out, "wb") as late:
        late.setparams(song.getparams())
        late.writeframes(b"\0\0" * 8000 + song.readframes(song.getnframes()))

    on_the_ad, seconds = beats.beats_from_first_sound(out.getvalue())
    on_the_file = beats.find_beats(out.getvalue())

    assert on_the_ad is not None and on_the_file is not None
    assert abs(on_the_ad[0] - 0.3) < 0.05 and abs(on_the_file[0] - 1.3) < 0.05
    assert seconds == pytest.approx(6, abs=0.05)


def test_beats_past_the_tracks_end_only_come_from_a_repeat() -> None:
    short = ad_beats.TrackBeats([0.5, 1.5, 2.5], 3.2)

    assert short.through(6, repeats=False) == [0.5, 1.5, 2.5]
    assert short.through(6, repeats=True) == [0.5, 1.5, 2.5, 3.7, 4.7, 5.7]
    assert short.tempo == 60


def _timeline(*ends: float) -> work.AdTimeline:
    starts = [0.0, *ends[:-1]]
    cuts = [
        assembly.Cut(number, number, 0, end - at, at, end, "", 0, 0, 0, 0, sounded=False)
        for number, (at, end) in enumerate(zip(starts, ends, strict=True), start=1)
    ]
    return work.AdTimeline(cuts, [], [], [], [None] * len(cuts), ["Scene 1 was fitted."])


def test_each_cut_is_placed_against_the_nearest_beat_and_the_last_one_said_once() -> None:
    music = ProducedItem(beats={"times": [2.0, 4.81, 7.0], "track_seconds": 60})

    lines = ad_beats.timeline_lines(_timeline(2.05, 4.72, 7.3), music)

    assert lines[0] == "Scene 1 was fitted."
    assert lines[1].endswith("0 to 2.05. This cut is at 2.05, on the beat at 2.00.")
    assert lines[2].endswith("This cut is at 4.72, 0.09 before the beat at 4.81.")
    assert "This cut" not in lines[3]
    assert lines[4].startswith("End card starts at 7.3.")
    assert lines[4].endswith("This cut is at 7.30, 0.30 after the beat at 7.00.")


@pytest.mark.parametrize("saved", [None, {"times": None, "track_seconds": 9}, {"failed": "x"}])
def test_a_timeline_without_known_beats_reads_as_before(saved: dict[str, Any] | None) -> None:
    timeline = _timeline(2, 4)
    assert ad_beats.timeline_lines(timeline, ProducedItem(beats=saved)) == timeline.describe()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
@pytest.mark.parametrize("cuts_with", ["set_cut_windows", "assemble_ad"])
def test_the_producer_has_the_beats_before_it_cuts(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    cuts_with: str,
) -> None:
    job = _music_only_plan(producer, fake_model, product_page_url)
    job.chosen_plan = {**(job.chosen_plan or {}), **TRY_ON}
    job.save(update_fields=["chosen_plan"])
    for scene in job.scenes.order_by("number"):
        _finished_clip(scene, clip(tmp_path, f"s{scene.number}", seconds=5), 5, last_word=1.8)
    windows = [{"scene": n, "start": 0, "length": 2.25} for n in (1, 2)]
    producer.told(
        "Finish it.",
        ("create_music", {}),
        (cuts_with, {"windows": windows} if cuts_with == "set_cut_windows" else {}),
        "Done.",
    )

    turns = [
        [item.get("text") or item.get("result") or "" for item in given_to_the_producer(number)]
        for number in range(1, len(fake_model.turns_taken) + 1)
    ]
    made, cutting, after = turns[-3:]
    assert not any(OPENING in text for text in made)
    assert OPENING in cutting[-1]
    assert sum(OPENING in text for text in after) == 1
    assert after[: len(cutting)] == cutting
    assert SystemNote.objects.filter(fact__key="beats:1").count() == 1
    if cuts_with == "set_cut_windows":
        [answer] = results_of("set_cut_windows")
        assert OPENING not in answer
        assert "In the ad it plays from 0 to 2.25. This cut is at 2.25, " in answer
        assert "the beat at" in answer.splitlines()[-1]


def test_beats_the_finder_skipped_are_spaced_evenly_and_other_gaps_are_left() -> None:
    found = [0.0, 0.5, 1.0, 2.04, 2.54, 4.0, 4.5, 5.25, 5.75, 8.25]
    assert ad_beats.with_skipped_beats(found) == [
        *(0.0, 0.5, 1.0, 1.52, 2.04, 2.54, 3.027, 3.513, 4.0, 4.5, 5.25, 5.75, 8.25)
    ]
