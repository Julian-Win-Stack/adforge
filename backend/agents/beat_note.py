"""Tell the Producer where the beats of the clothes ad's music are before it cuts the ad.

Checked before each Producer turn with the other facts (`changing_facts.tell_changes`), so the
note is saved at the end of the conversation (ADR 0026) whichever of the music and the last clip
came last, and comes back when a summary cut it away."""

from collections.abc import Sequence

from chat.models import Session
from gateway.types import Happened
from jobs import ad_beats, stale, work
from jobs.library import OWNER_FOOTAGE
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.pace import END_CARD_SECONDS

from . import one_agent_note, try_on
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
    "the stretch where the piece looks best and the movement is clearest, and leave out a first "
    "or last moment that looks stiff or wrong.\n"
    "The app never moves a cut. Its answer says how far each cut is from the nearest beat, so "
    "you can adjust and call it again. In this ad a cut may trim the key moment: the app says so "
    "and keeps your cut."
)
NO_BEAT_NOTE = (
    "The app found no steady beat in this track. You can make a new track with a clearer beat, "
    "or cut by eye."
)
# The beats told run this far past the ad's planned length, end card included.
PAST_THE_PLAN_SECONDS = 4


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
        if not try_on.makes_try_on(job):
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
    end_card = job.words_page["end_card_seconds"] if job.words_page else END_CARD_SECONDS
    planned = sum(scene.seconds or 0 for scene in job.scenes.all()) + end_card
    # As the join decides it (`assembly.music_can_repeat`): no repeat under speech.
    repeats = bool(job.words_page) or not any(_speaks(scene) for scene in job.scenes.all())
    beats = track.through(planned + PAST_THE_PLAN_SECONDS, repeats=repeats)
    if not beats:
        return ""
    return BEATS_NOTE.format(beats=", ".join(f"{beat:.2f}" for beat in beats), tempo=track.tempo)


def _speaks(scene: Scene) -> bool:
    if scene.kind == Scene.Kind.TEXT:
        return False
    clip = stale.current_clip(scene)
    if clip is not None and (footage := (clip.sent or {}).get(OWNER_FOOTAGE)) is not None:
        return bool(footage["sound"])
    return work._keeps_clip_sound(scene)
