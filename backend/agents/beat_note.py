"""Tell the Producer where the beats of the clothes ad's music are before it cuts the ad.

Checked before each Producer turn with the other facts (`changing_facts.tell_changes`), so the
note is saved at the end of the conversation (ADR 0026) whichever of the music and the last clip
came last, and comes back when a summary cut it away."""

from collections.abc import Sequence

from chat.models import Session
from gateway.types import Happened
from jobs import ad_beats, assembly, stale, work
from jobs.clothes_ad import makes_clothes_ad, makes_longer_shots
from jobs.clothes_ad_notes import with_one_change
from jobs.models import Job, ProducedItem, SceneStep

from . import one_agent_note
from .models import SystemNote

BEATS_NOTE = (
    "Cutting the clothes ad. The beats of this ad's music, in seconds from the start of the "
    "ad: {beats}. That is about {tempo} beats a minute.\n"
    "Give every shot a cut window with set_cut_windows, so that every cut between two shots, "
    "and the start of the end card, lands on one of these beats. A shot's length is the time "
    "from the beat it starts on (the first shot starts at 0) to the beat it ends on. You choose "
    "the beats, and you count a shot's length in seconds, not in beats: a look plays 2 to 3 "
    "seconds and a close shot or a proof 1.5 to 2, each from one beat to a later beat. No shot "
    "plays under 1.5 seconds, a few hundredths less to land on its beat aside: an ad of shorter "
    "shots feels rushed. A line on screen shows while its own shot plays, so the shot that "
    "carries a line plays long enough for a viewer to read the line. That takes the place of the "
    "general advice of 2 clean seconds a shot and 1.5 for the opening. Inside each clip, choose "
    "the stretch where the piece looks best and the movement is clearest, and leave out a first or "
    "last moment that looks stiff or wrong.\n"
    "The app never moves a cut. Its answer says how far each cut is from the nearest beat, so "
    "you can adjust and call it again. In this ad a cut may trim the key moment: the app says so "
    "and keeps your cut."
)
# Sent until the clothes ad's shots got longer (Dec 30, 2026). An ad from an idea saved before then
# still gets it, so one already cut is not told to cut again when a summary took the note away.
DEC29_BEATS_NOTE = with_one_change(
    BEATS_NOTE,
    "You choose the beats, and you count a shot's length in seconds, not in beats: a look plays 2 "
    "to 3 seconds and a close shot or a proof 1.5 to 2, each from one beat to a later beat. No "
    "shot plays under 1.5 seconds, a few hundredths less to land on its beat aside: an ad of "
    "shorter shots feels rushed. A line on screen shows while its own shot plays, so the shot that "
    "carries a line plays long enough for a viewer to read the line.",
    "You choose the beats: a look can hold 3 or 4 beats, a close shot or a proof 2, and no shot is "
    "so short that its movement can't be read. A line on screen shows while its own shot plays, so "
    "the shot that carries a line needs enough beats for a viewer to read the line. In this ad a "
    "shot may play as short as 1 second.",
)
NO_BEAT_NOTE = (
    "The app found no steady beat in this track. You can make a new track with a clearer beat, "
    "or cut by eye."
)


def tell(session: Session, shown: Sequence[Happened]) -> bool:
    """Add the note, once for each track, for each clothes ad whose music is ready and whose
    clips can be cut, when the conversation as it will be shown lacks it. Says whether one was
    added."""
    jobs = list(session.jobs.order_by("number"))
    in_view = {item.source_id for item in shown}
    told = [
        note.fact or {}
        for note in session.system_notes.filter(kind=SystemNote.Kind.CHANGING_FACT)
        if f"note:{note.pk}" in in_view
    ]
    added = False
    for job in jobs:
        if not makes_clothes_ad(job):
            continue
        music = work.latest(job, ProducedItem.Kind.MUSIC)
        if music is None:
            continue
        fact = {"key": f"beats:{job.number}", "music_version": music.version}
        if fact in told or not _can_be_cut(job) or not (text := _note(job, music)):
            continue
        SystemNote.objects.create(
            session=session,
            kind=SystemNote.Kind.CHANGING_FACT,
            text=f"Ad {job.number}: {text}" if len(jobs) > 1 else text,
            fact=fact,
        )
        added = True
    return added


def _can_be_cut(job: Job) -> bool:
    """Whether every scene has its clip. A filmed clip counts before it is kept: the Producer
    may keep the last one and set the windows in the same answer."""
    scenes = list(job.scenes.all())
    return bool(scenes) and all(
        one_agent_note.scene_settled(scene)
        or (
            not scene.steps.filter(status=SceneStep.Status.RUNNING).exists()
            and stale.current_clip(scene) is not None
        )
        for scene in scenes
    )


def _note(job: Job, music: ProducedItem) -> str:
    track = ad_beats.of_track(music)
    if track is None:
        return ""
    if not track.times:
        return NO_BEAT_NOTE
    scenes = list(job.scenes.all())
    planned = sum(scene.seconds or 0 for scene in scenes) + work.end_card_seconds_of(job)
    repeats = assembly.music_can_repeat(
        has_words_layer=bool(job.words_page),
        has_speech=any(work.plays_clip_sound(scene, stale.current_clip(scene)) for scene in scenes),
    )
    beats = track.through(planned + ad_beats.PAST_THE_AD_SECONDS, repeats=repeats)
    if not beats:
        return ""
    words = BEATS_NOTE if makes_longer_shots(job) else DEC29_BEATS_NOTE
    return words.format(beats=", ".join(f"{beat:.2f}" for beat in beats), tempo=track.tempo)
