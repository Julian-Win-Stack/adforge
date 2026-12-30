"""The clothes ad's beats: found once per track, told before the cuts, and each cut's place
against them in the set_cut_windows answer."""

import io
import wave
from collections.abc import Iterable
from typing import Any

import pytest
from django.utils import timezone

from adforge import file_store
from agents import beat_note, changing_facts, plan_card
from agents.loop import _conversation
from agents.models import ToolCall
from agents.producer import PRODUCER
from chat import messages
from chat.models import Message, Session
from gateway.types import Happened
from jobs import ad_beats, assembly, beats, notices, picture_rules, work
from jobs.clothes_ad import CLOTHES_AD, LONGER_SHOTS
from jobs.clothes_ad_notes import CLOTHES_AD_PLAN_NOTE, DEC29_CLOTHES_AD_PLAN_NOTE
from jobs.models import Job, PlanCard, ProducedItem, Scene, SceneStep

from .test_beats import track
from .test_plan_card import CARD
from .test_plan_card_checks import ad  # noqa: F401 (a fixture)

OPENING = beat_note.BEATS_NOTE.split("{beats}")[0]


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


def _clothes(job: Job, story_shape: str = CLOTHES_AD, *, longer: bool = True) -> Session:
    idea = {"title": "Clothes", "story_shape": story_shape}
    job.chosen_plan = {"idea": {**idea, LONGER_SHOTS: True} if longer else idea}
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


def _said(times: Iterable[float]) -> str:
    """The note for these beats of a track with 120 a minute."""
    return beat_note.BEATS_NOTE.format(beats=", ".join(f"{t:.2f}" for t in times), tempo=120)


def _short_track(job: Job) -> None:
    """Beats at 0.5, 1 and 1.5 of a 2-second track, already found."""
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file="music/short.wav",
        seconds=2,
        beats={"times": [0.5, 1.0, 1.5], "track_seconds": 2},
    )


def _told(session: Session) -> list[str]:
    beat_note.tell(session, [])
    return list(session.system_notes.order_by("pk").values_list("text", flat=True))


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
    assert music.beats is not None
    assert note.endswith(_said(beat for beat in music.beats["times"] if beat <= 9.4))
    assert _before_a_turn(session) == given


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
def test_no_note_while_a_scene_with_a_clip_is_filmed_again(ad: Job) -> None:  # noqa: F811
    session = _clothes(ad)
    _short_track(ad)
    scene = _scene(ad, 1, filmed=True)
    filmed = scene.steps.get()
    again = scene.steps.create(
        tool_call=filmed.tool_call,
        kind=filmed.kind,
        status=SceneStep.Status.RUNNING,
        **SceneStep.snapshot(scene),
    )
    assert _told(session) == []

    again.status = SceneStep.Status.FAILED
    again.save(update_fields=["status"])
    assert len(_told(session)) == 1


@pytest.mark.django_db
def test_a_text_scene_needs_no_clip(ad: Job) -> None:  # noqa: F811
    session = _clothes(ad)
    _short_track(ad)
    _scene(ad, 1, filmed=True)
    ad.scenes.create(number=2, kind=Scene.Kind.TEXT, on_screen="text", seconds=2)

    assert len(_told(session)) == 1


@pytest.mark.django_db
def test_silent_clips_get_beats_from_each_play_of_a_short_track(ad: Job) -> None:  # noqa: F811
    session = _clothes(ad)
    _short_track(ad)
    _scene(ad, 1, filmed=True)

    # 2 planned seconds, the end card's 3.4 and 4 more.
    assert _told(session) == [_said(n / 2 for n in range(1, 19) if n % 4)]


@pytest.mark.django_db
def test_a_clip_heard_in_the_ad_gets_only_the_tracks_own_beats(ad: Job) -> None:  # noqa: F811
    session = _clothes(ad)
    _short_track(ad)
    scene = _scene(ad, 1, filmed=False)
    scene.sound = "speech"
    scene.save(update_fields=["sound"])
    _film(scene)

    assert _told(session) == [_said([0.5, 1, 1.5])]


@pytest.mark.django_db
def test_the_words_pages_end_card_length_is_counted(ad: Job) -> None:  # noqa: F811
    session = _clothes(ad)
    _short_track(ad)
    _scene(ad, 1, filmed=True)
    ad.words_page = {"end_card_seconds": 6}
    ad.save(update_fields=["words_page"])

    assert _told(session) == [_said(n / 2 for n in range(1, 25) if n % 4)]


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
def test_an_ad_from_an_older_idea_gets_the_older_note_again(ad: Job) -> None:  # noqa: F811
    """Cut with the older words, it is not told to cut longer shots when a summary took them."""
    session = _clothes(ad, longer=False)
    _short_track(ad)
    _scene(ad, 1, filmed=True)
    older = beat_note.DEC29_BEATS_NOTE.partition("{tempo}")[2]

    first, again = _told(session)[-1], _told(session)[-1]

    assert first == again and first.endswith(older)


@pytest.mark.django_db
def test_music_used_again_keeps_the_beats_already_found(
    ad: Job,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clothes(ad)
    music = _music(ad)
    assert music.beats is not None
    monkeypatch.setattr(ad_beats, "beats_from_first_sound", lambda _: pytest.fail("looked"))

    again = work.use_music_again(ad, music)

    assert (again.version, again.beats) == (2, music.beats)


@pytest.mark.django_db
def test_music_used_again_is_looked_at_afresh_after_a_failed_look(ad: Job) -> None:  # noqa: F811
    _clothes(ad)
    music = _music(ad)
    music.beats = {"failed": "OSError"}
    music.save(update_fields=["beats"])

    again = work.use_music_again(ad, music)

    assert again.beats is not None and again.beats["times"]


@pytest.mark.django_db
def test_the_note_names_its_ad_when_the_chat_has_more_than_one(ad: Job) -> None:  # noqa: F811
    session = _clothes(ad)
    _scene(ad, 1, filmed=True, kept=True)
    _music(ad)
    session.jobs.create(number=2, product=ad.product)

    [note] = _notes(_before_a_turn(session))

    assert f"Ad 1: {OPENING}" in note


@pytest.mark.django_db
@pytest.mark.parametrize("story_shape", ["try-on", "A problem solved"])
def test_every_other_ad_hears_nothing_and_its_track_is_not_read(
    ad: Job,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    story_shape: str,
) -> None:
    session = _clothes(ad, story_shape)
    monkeypatch.setattr(ad_beats, "beats_from_first_sound", lambda _: pytest.fail("looked"))
    _scene(ad, 1, filmed=True, kept=True)
    music = _music(ad)

    assert _notes(_before_a_turn(session)) == []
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


def test_beats_the_finder_skipped_are_spaced_evenly_and_other_gaps_are_left() -> None:
    found = [0.0, 0.5, 1.0, 2.04, 2.54, 4.0, 4.5, 5.25, 5.75, 8.25]
    assert ad_beats.with_skipped_beats(found) == [
        *(0.0, 0.5, 1.0, 1.52, 2.04, 2.54, 3.027, 3.513, 4.0, 4.5, 5.25, 5.75, 8.25)
    ]


@pytest.mark.django_db
def test_a_chat_given_the_older_words_reads_the_same_on_its_next_turn(ad: Job) -> None:  # noqa: F811
    """An 8-shot ad made before the shots got longer: every word it was sent stays, and nothing
    new tells it about the longer ones."""
    session = _clothes(ad, longer=False)
    assert ad.chosen_plan is not None
    older_go = DEC29_CLOTHES_AD_PLAN_NOTE
    older_closings = [
        picture_rules.DEC29_CLOTHES_BEFORE_IDEAS,
        picture_rules.DEC29_CLOTHES_AD_PEOPLE_FILM_FACT,
    ]
    calls = [
        ToolCall.objects.create(
            session=session,
            agent="producer",
            tool=tool,
            call_id=tool,
            arguments={},
            finished_at=timezone.now(),
            result=f"Done.\n\n{closing}",
        )
        for tool, closing in zip(("read_page", "check_steps"), older_closings, strict=True)
    ]
    idea = {**CARD["ideas"][0], "seconds": 15, **ad.chosen_plan["idea"]}
    plan = {"key": "plan", "asks": "Which idea?", "choices": [idea], "pick": 0}
    card = PlanCard.objects.create(
        session=session,
        tool_call=calls[0],
        card={"questions": [plan], "pick_why": ""},
        answer={"plan": 0, "ads": [ad.number], plan_card._PLAN_GUIDANCE: older_go},
        answered_at=timezone.now(),
    )
    messages.add(session, role=Message.Role.USER, text="Go.", answers_plan_card=card.pk)
    _music(ad)
    _scene(ad, 1, filmed=True, kept=True)

    given = _before_a_turn(session)

    assert _before_a_turn(session) == given
    said = "\n".join(str(item) for item in map(vars, given))
    for words in (older_go, *older_closings, *_notes(given)):
        assert repr(words)[1:-1] in said
    for words in (
        CLOTHES_AD_PLAN_NOTE,
        picture_rules.CLOTHES_BEFORE_IDEAS,
        picture_rules.CLOTHES_AD_PEOPLE_FILM_FACT,
        beat_note.BEATS_NOTE.partition("{tempo}")[2],
    ):
        assert repr(words)[1:-1] not in said
    [note] = _notes(given)
    assert note.endswith(beat_note.DEC29_BEATS_NOTE.partition("{tempo}")[2])
