"""Make music, assemble the ad, and restore or report on earlier versions."""

from decimal import Decimal

from django.db.models import Q, QuerySet, Sum
from pydantic import Field

from chat import messages
from chat.models import Attachment, Message, Session
from gateway.models import ModelCall
from gateway.types import MusicHandoff
from jobs import (
    assembly,
    notices,
    owner_answers,
    product_shots,
    stale,
    work,
)
from jobs.assembly import AssemblyFailed, AssemblyTimedOut
from jobs.models import (
    Job,
    ProducedItem,
    Scene,
    SceneStep,
)
from jobs.notices import post_notice
from jobs.work import (
    NoSuchVersion,
    SceneBusy,
    TryNotOnOffer,
    assemble_ad,
    create_music,
    end_card_parts,
    go_back,
    go_back_is_free,
    keep_the_clip_before_it_failed,
    kept_before_it_failed,
    latest,
    music_mood,
    music_prompt,
    music_seconds,
    stale_clip_reason,
    tries_shown,
    try_name,
    use_music_again,
    use_try,
    versions,
    why_the_checks_havent_passed,
)

from .loop import Failed, Refused, Tool
from .models import ToolCall
from .money import dollars
from .producer_common import _a_planned_scene, _listed, _photos_in_use, _scenes, _the_job


class CreateMusic(Tool):
    """Create the ad's background music, in the mood you give, as long as the person's voice
    takes to say the script with a few seconds to spare. It is always instrumental. It isn't
    shown to the shop owner: they hear it in the finished ad. Only once the planning checks
    have passed."""

    name = "create_music"
    waits_for_the_plan_card = True

    mood: str = Field(
        min_length=1,
        description='What the music should feel like, in a few words, such as "light upbeat '
        'lo-fi". Only the mood: it is always instrumental.',
    )

    def run(self, call: ToolCall) -> str:
        job = _the_job(call)
        if job is None or not job.scenes.exists():
            raise Refused("the ad hasn't been planned yet, and the music is as long as its script.")
        not_passed = why_the_checks_havent_passed(job)
        if not_passed is not None:
            raise Refused(not_passed)
        mood = music_mood(self.mood)
        prompt, seconds = music_prompt(mood), music_seconds(job)
        if product_shots.is_product_shots(job):
            prompt, seconds = product_shots.music_prompt(mood), product_shots.music_seconds(job)
        made = job.produced.filter(kind=ProducedItem.Kind.MUSIC, text=prompt, seconds=seconds)
        music = made.order_by("version").last()
        cost = dollars(_spent_on_music(job, prompt, seconds))
        if music is not None and music == latest(job, ProducedItem.Kind.MUSIC):
            return (
                "The music was already made in this mood for this script (version "
                f"{music.version}, {seconds} seconds), so nothing was made or paid for again. "
                f"Making it cost {cost}."
            )
        if music is not None:
            again = use_music_again(job, music)
            return (
                "The music was already made in this mood for this script (version "
                f"{music.version}), so it is the ad's music again as version {again.version}, "
                f"and nothing was made or paid for again. Making it cost {cost}."
            )
        music = create_music(job, prompt, seconds)
        return (
            f"Made the music (version {music.version}, {seconds} seconds): {mood}, "
            "instrumental. It isn't shown to the shop owner: they hear it in the finished ad."
        )


def _clip_with_the_photos_in_use(
    scene: Scene, clips: QuerySet[ProducedItem]
) -> ProducedItem | None:
    """The newest of `clips` made with the shop owner's photos the scene uses now, if any."""
    using = {(row.file, row.thing.casefold()) for row in _photos_in_use(scene)}
    return next(
        (
            clip
            for clip in reversed(clips)
            if clip.step is not None and _photos_of(clip.step) == using
        ),
        None,
    )


class AssembleAd(Tool):
    """Assemble the finished ad from every scene's clip, in order, with each scene's overlay,
    the music and the end card, and show it to the shop owner in the chat. A person-talking
    ad has captions of the written line timed from its transcript and the music under the
    voice; a product-shots ad has each clip cut on the music's beat nearest its planned
    length and the music alone. Only once every scene is finished and the music is made.
    Costs nothing."""

    name = "assemble_ad"
    waits_for_the_plan_card = True
    runs_while_paused = True

    def run(self, call: ToolCall) -> str:
        job = _the_job(call)
        if job is None or not job.scenes.exists():
            raise Refused("the ad hasn't been planned yet, and it is assembled from its scenes.")
        ad, again = assemble_the_ad(call.session, job)
        if again:
            return (
                f"The ad was already assembled from these clips, overlays, this music and "
                "end card "
                f"(version {ad.version}, {ad.seconds:g} seconds) and shown to the shop "
                "owner, so nothing was made again. Assembling costs nothing."
            )
        first, *rest = ad.cuts
        plays = [
            f"Scene {first['scene']} plays from {first['start']:g} to {first['end']:g} seconds"
        ]
        plays += [f"scene {cut['scene']} from {cut['start']:g} to {cut['end']:g}" for cut in rest]
        if ad.end_card is not None:
            plays.append(f"the end card from {ad.end_card['start']:g} to {ad.end_card['end']:g}")
        how = (
            "each clip cut on the music's beat nearest its planned length with no sound of its "
            "own, the music alone, "
            if product_shots.is_product_shots(job)
            else f"each clip with its own sound, up to {assembly.AFTER_LAST_WORD_SECONDS:g} "
            "seconds after its last word, with captions of the written line, the music under "
            "the voice, "
        )
        return (
            f"Assembled the ad (version {ad.version}, {ad.seconds:g} seconds) from "
            f"{how}each scene's overlay and the end card, and showed "
            f"it to the shop owner in the chat. {_listed(plays)}."
            f"{_spent_since_the_ad_before(call.session, ad)} Tell the shop owner."
        )


def _spent_since_the_ad_before(session: Session, ad: ProducedItem) -> str:
    """What every model call of the session cost since the ad before `ad` was assembled, the
    producer's own turns too, as a sentence to follow another (spec #247 point 10: after a
    change the shop owner is told in one line what it cost). Blank for the first ad."""
    before = (
        ProducedItem.objects.filter(
            job=ad.job, kind=ProducedItem.Kind.FINISHED_AD, version__lt=ad.version
        )
        .order_by("version")
        .last()
    )
    if before is None:
        return ""
    spent: Decimal | None = session.model_calls.filter(created_at__gt=before.created_at).aggregate(
        cost=Sum("cost_usd")
    )["cost"]
    return (
        f" The changes since ad version {before.version} cost {dollars(spent or Decimal(0))}:"
        " tell the shop owner in one line what changed and what it cost."
    )


class UseVersion(Tool):
    """Use one of a scene's versions again, numbered as the scene's card and read_ad number
    them (v1 is its first), for nothing: its clip is brought back as the scene's newest
    version, with nothing made, judged or paid for, and once an ad has been shown it is
    assembled again with it. Restores the original scene row too. If the voice or presenter
    changed, quote the refilm cost and wait for agreement first."""

    name = "use_version"
    # Spends nothing.
    runs_while_paused = True

    scene: int = Field(description="The number of the scene.")
    version: int = Field(description="The number of the version to use: 1 for v1, and so on.")

    cost_quote: int | None = Field(
        default=None,
        description="The earlier use_version cost quote, only after the owner agrees to refilm.",
    )
    confirmation: str | None = Field(
        default=None,
        description="The full later owner reply agreeing to the quoted refilm cost.",
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene)
        number = scene.number
        made = versions(scene)
        if not 1 <= self.version <= len(made):
            raise Refused(
                f"scene {number} has versions 1 to {len(made)}, not {self.version}."
                if made
                else f"scene {number} has no versions yet: none of its clips has been made."
            )
        chosen = made[self.version - 1]
        if not go_back_is_free(scene, self.version):
            if chosen.clip is None:
                raise Refused(f"Scene {number}'s v{self.version} has no clip yet.")
            from . import version_refilms

            offered = version_refilms.consent(
                scene, chosen, call, self.cost_quote, self.confirmation
            )
            if offered is not None:
                return offered
            try:
                go_back(scene, self.version)
            except SceneBusy as busy:
                raise Refused(str(busy)) from busy
            return (
                f"Scene {number}'s v{self.version} is restored for the agreed refilm. "
                "No filming has been paid for yet. Start its scene agent to draw a current picture "
                "and film it with the current voice and presenter, then assemble the ad."
            )
        in_use = _current_clip_in_use(scene)
        if (
            in_use is not None
            and chosen.clip is not None
            and in_use.file == chosen.clip.file
            and all(
                getattr(scene, field) == value
                for field, value in work.version_scene_row(chosen).items()
            )
        ):
            return (
                f"Scene {number}'s clip in use is already the one of {chosen.label}, so nothing "
                "changed."
            )
        try:
            gone = go_back(scene, self.version)
        except SceneBusy as busy:
            raise Refused(
                f"{busy}. You'll be told when it's ready; use the version then."
            ) from busy
        # Refused above unless the version is free, so its clip came back with it.
        assert not gone.clip_to_make, "a free version brings its clip back"
        return (
            f"Scene {number} uses {chosen.label} again, as {gone.version.label}: its clip was "
            f"brought back, and nothing was made or paid for.{_assembled_again(call)}"
        )


class KeepTry(Tool):
    """Put one of the tries at a scene's clip in the ad instead of the one there, for nothing:
    its first clip or a try the fixing agent filmed after the clip judge failed it, as the chat
    showed the shop owner every try to pick from; or, as try 0, the clip a clip step made
    before it ended without finishing the scene. Once an ad has been shown it is assembled
    again with it."""

    name = "keep_try"
    # Spends nothing.
    runs_while_paused = True

    scene: int = Field(description="The number of the scene.")
    try_number: int = Field(description="Which try: 0 for the first clip, 1 for try 1, and so on.")

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene)
        number = scene.number
        unfinished = kept_before_it_failed(scene)
        if unfinished is not None and self.try_number == 0:
            try:
                keep_the_clip_before_it_failed(unfinished)
            except (SceneBusy, NoSuchVersion) as refused:
                raise Refused(f"{refused}.") from refused
            return (
                f"Scene {number}'s clip (version {unfinished.version}), made before its step "
                "ended, is the scene's clip now: nothing was made or paid for, and scene "
                f"{number} is finished.{_assembled_again(call)}"
            )
        step = (
            scene.steps.filter(kind=SceneStep.Kind.CLIP, tries_shown__isnull=False)
            .distinct()
            .order_by("id")
            .last()
        )
        if step is None:
            raise Refused(
                f"scene {number} has no tries to pick from: there are tries only of a clip the "
                "clip judge failed and the fixing agent filmed again. Use use_version for its "
                "versions."
            )
        shown = tries_shown(step)
        picked = next(
            (each.clip for each in shown.tries if (each.clip.remake or 0) == self.try_number),
            None,
        )
        if picked is None:
            names = _listed([each.name.lower() for each in shown.tries])
            raise Refused(f"scene {number}'s tries are its {names}, not {self.try_number}.")
        try:
            use_try(picked)
        except TryNotOnOffer as refused:
            raise Refused(str(refused)) from refused
        # A try swapped in moves the scene past any question its fixing agent asked about it.
        owner_answers.withdraw(scene)
        return (
            f"Scene {number}'s {try_name(picked)} is in the ad now, as "
            f"{versions(scene)[-1].label}: nothing was made or paid for."
            f"{_assembled_again(call)}"
        )


def _assembled_again(call: ToolCall) -> str:
    """Once an ad has been shown, assemble it again from the scenes as they stand and say so,
    as a sentence to follow another; or say why it wasn't. Blank before the first ad: the
    producer assembles that one once every scene is made."""
    return assembled_again(call.session, _the_job(call))


def assembled_again(session: Session, job: Job | None) -> str:
    """`_assembled_again` for the session's `job`, as code does after a version swapped in
    from a scene's card."""
    if job is None or not job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists():
        return ""
    try:
        ad, _ = assemble_the_ad(session, job)
    except Refused as held:
        return f" The ad wasn't assembled again yet: {held} Assemble it once it can be."
    except Failed as failed:
        return f" The ad couldn't be assembled again with it: {failed}"
    return (
        f" The ad was assembled again with it (version {ad.version}, {ad.seconds:g} seconds) "
        "and shown to the shop owner. Tell them in one line what changed: it cost nothing."
    )


class CostSoFar(Tool):
    """What the ad has cost so far, in all and by part: each scene's steps, with the fixing
    agent's work on them; each of your other tools; and your own turns. Costs nothing."""

    name = "cost_so_far"
    # Reads what is kept; spends nothing.
    runs_while_paused = True

    def run(self, call: ToolCall) -> str:
        from .producer import PRODUCER

        paid = call.session.model_calls.all()
        total = _summed(paid)
        job = _the_job(call)
        scenes = list(job.scenes.order_by("number")) if job is not None else []
        by_scene = {
            scene.number: _summed(
                paid.filter(
                    Q(tool_call__scene_steps__scene=scene)
                    | Q(tool_call__agent_fix__step__scene=scene)
                ).distinct()
            )
            for scene in scenes
        }
        rest = (
            paid.exclude(purpose=PRODUCER.purpose)
            .filter(tool_call__agent=PRODUCER.name, tool_call__scene_steps__isnull=True)
            .values_list("tool_call__tool")
            .annotate(cost=Sum("cost_usd"))
            .order_by("tool_call__tool")
        )
        turns = _summed(paid.filter(purpose=PRODUCER.purpose))
        counted = sum(by_scene.values(), Decimal(0)) + turns
        counted += sum((cost or Decimal(0) for _, cost in rest), Decimal(0))
        parts = [
            *(f"scene {number} {dollars(cost)}" for number, cost in by_scene.items()),
            *(f"{tool} {dollars(cost or Decimal(0))}" for tool, cost in rest),
            f"your own turns {dollars(turns)}",
            # Anything charged to none of those, as the app's own model calls on messages, so
            # the parts add up to the total.
            *([f"the rest {dollars(total - counted)}"] if total != counted else []),
        ]
        return f"The ad has cost {dollars(total)} so far: {_listed(parts)}."


def _summed(calls: QuerySet[ModelCall]) -> Decimal:
    """What `calls` cost, together."""
    cost: Decimal | None = calls.aggregate(cost=Sum("cost_usd"))["cost"]
    return cost or Decimal(0)


def assemble_the_ad(session: Session, job: Job, made_for: str = "") -> tuple[ProducedItem, bool]:
    """Assemble the finished ad from every scene's clip and the music, and show it in the
    chat, unless it was already assembled from them: then it is shown if it isn't yet, and
    nothing is made again. Gives the ad, and whether it was already assembled. Refuses,
    saying why, until every scene is finished and the music is made. Costs nothing. A fix
    plan's ad is shown labelled with what it was `made_for`, as "scene 2 v2 black toilet"."""
    scenes = list(job.scenes.all())
    being_made = [
        scene.number
        for scene in scenes
        if scene.steps.filter(
            kind__in=[SceneStep.Kind.CLIP, SceneStep.Kind.SCENE_AGENT],
            status=SceneStep.Status.RUNNING,
        ).exists()
    ]
    if being_made:
        is_, it = ("clip is", "it's") if len(being_made) == 1 else ("clips are", "they're")
        raise Refused(
            f"{_scenes(being_made)}'s {is_} still being made. You'll be told when {it} "
            "ready; assemble the ad then."
        )
    unfinished = [scene.number for scene in scenes if scene.status != Scene.Status.FINISHED]
    if unfinished:
        isnt, them = ("isn't", "it") if len(unfinished) == 1 else ("aren't", "them")
        raise Refused(
            f"{_scenes(unfinished)} {isnt} finished: a scene is finished once its clip is "
            f"made. Finish {them}, then assemble the ad."
        )
    music = latest(job, ProducedItem.Kind.MUSIC)
    if music is None:
        raise Refused(
            "the music hasn't been made yet, and it plays through the ad. Create the "
            "music, then assemble the ad."
        )
    scene_clips = [_clip_and_transcript(scene) for scene in scenes]
    # An ad made from the same clips, overlays, music and end card would be this one again:
    # anything on the card, its accent colour included, makes a new one (spec #783). One
    # made before end cards were parts has none to compare, so it is made again.
    made_from = [
        (clip.pk, scene.overlay) for scene, (clip, _) in zip(scenes, scene_clips, strict=True)
    ]
    # Only compared here: what the card's photo is is said when the ad is joined.
    card = end_card_parts(job, say=False).record()
    # One made before clips were cut after their last word (#442) keeps that silence, so it
    # is made again.
    beats = product_shots.music_beats(music) if product_shots.is_product_shots(job) else None
    kept_to = (
        [
            cut.clip_end
            for cut in product_shots.cuts([clip for clip, _ in scene_clips], beats.times)[0]
        ]
        if beats is not None
        else [
            assembly.closing_silence_end(
                assembly.last_word_end(transcript.words if transcript is not None else []),
                clip.seconds or 0.0,
            )
            for clip, transcript in scene_clips
        ]
    )
    for ad in job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by("-version"):
        was_made_from = [(cut["clip"], cut.get("overlay")) for cut in ad.cuts]
        if (
            was_made_from == made_from
            and [cut["clip_end"] for cut in ad.cuts] == kept_to
            and ad.made_from_id == music.pk
            and ad.end_card is not None
            and ad.end_card.get("card") == card
        ):
            _show(session, ad, made_for)
            return ad, True
    try:
        ad = assemble_ad(job, scene_clips, music, beats)
    except AssemblyFailed as failed:
        post_notice(
            job,
            notices.ASSEMBLY_FAILED,
            f"ffmpeg couldn't put the ad together from scenes "
            f"{', '.join(str(scene.number) for scene in scenes)}' clips and the music, so no "
            f"new ad was made and the producer was told it failed. ffmpeg said: {failed}",
            Message.Level.PROBLEM,
        )
        raise Failed(
            "the clips and music couldn't be put together into the ad, as ffmpeg failed: "
            f"{_last_line(str(failed))} No clip or music was paid for again, and every clip "
            "and the music are kept."
            + (
                ""
                if isinstance(failed, AssemblyTimedOut)
                else " Assembling the same clips again fails the same way."
            )
        ) from failed
    _show(session, ad, made_for)
    return ad, False


def _last_line(said: str) -> str:
    """The last line of what a tool said, cut to a sentence's length, for the producer."""
    last = said.strip().splitlines()[-1] if said.strip() else "it gave no reason"
    return last[:300].rstrip(".") + "."


def _photos_of(step: SceneStep) -> set[tuple[str, str]]:
    """The shop owner's photos a step was made with, as (file, thing)."""
    return {(row.file, row.thing.casefold()) for row in step.reference_photos.all()}


def _clip_and_transcript(scene: Scene) -> tuple[ProducedItem, ProducedItem | None]:
    """The current clip and its transcript: from the clip for H3, its line audio for older
    clips. Clips can play without captions when transcription failed.
    """
    clip = (
        scene.produced.filter(
            kind=ProducedItem.Kind.CLIP,
            step__status=SceneStep.Status.FINISHED,
            **SceneStep.made_for(scene, through="step__"),
        )
        .order_by("version")
        .last()
    )
    if clip is None:
        raise Refused(f"scene {scene.number} has no up-to-date clip and needs filming again.")
    transcript = work.clip_transcript(clip)
    if not stale.current_clip(scene) == clip:
        raise Refused(
            stale_clip_reason(scene, clip)
            or f"scene {scene.number} needs filming with its current picture first."
        )
    if clip.made_from_id is None:
        return clip, transcript
    assert transcript is not None, "a clip is only made from audio that was transcribed"
    if not transcript.words:
        raise Refused(
            f"no words were heard in scene {scene.number}'s audio, so there is nothing to cut "
            "its clip to. Make the line's audio again, then its clip."
        )
    return clip, transcript


def _show(session: Session, ad: ProducedItem, made_for: str = "") -> None:
    """Show the finished ad in the chat, unless it already is, as after a restart: with
    what it was made for, if given, so two of them can be told apart."""
    if not Attachment.objects.filter(message__session=session, file=ad.file).exists():
        messages.add(
            session,
            role=Message.Role.AGENT,
            text=f"Ad version {ad.version}, with {made_for}." if made_for else "",
            carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, ad.file)],
        )


def _current_clip_in_use(scene: Scene) -> ProducedItem | None:
    """The scene's newest clip, when it is made for the scene as it stands, with the shop
    owner's photos it uses now, and no clip is being made: the clip a scene tool asked for an
    unchanged clip hands back."""
    newest = _latest_clip(scene)
    if (
        newest is None
        or newest != stale.current_clip(scene)
        or scene.steps.filter(
            kind__in=[SceneStep.Kind.CLIP, SceneStep.Kind.SCENE_AGENT],
            status=SceneStep.Status.RUNNING,
        ).exists()
    ):
        return None
    return _clip_with_the_photos_in_use(scene, scene.produced.filter(pk=newest.pk))


def _latest_clip(scene: Scene) -> ProducedItem | None:
    """The scene's newest finished clip, if it has one."""
    return (
        scene.produced.filter(kind=ProducedItem.Kind.CLIP, step__status=SceneStep.Status.FINISHED)
        .order_by("version")
        .last()
    )


def _spent_on_music(job: Job, prompt: str, seconds: int) -> Decimal:
    """What making the job's music as `prompt` asks, `seconds` long, cost."""
    spent: Decimal | None = job.model_calls.filter(
        purpose="make_music", handoff=MusicHandoff(prompt=prompt, seconds=seconds).model_dump()
    ).aggregate(cost=Sum("cost_usd"))["cost"]
    return spent or Decimal(0)
