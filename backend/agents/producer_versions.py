"""Make music, assemble the ad, and restore or report on earlier versions."""

from decimal import Decimal

from django.db import transaction
from django.db.models import Q, QuerySet, Sum
from pydantic import Field

from chat import messages
from chat.models import Attachment, Message, Session
from gateway.models import ModelCall
from gateway.types import MusicHandoff
from jobs import (
    assembly,
    card_versions,
    notices,
    owner_answers,
    stale,
    step_lines,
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
    music_prompts_for,
    music_seconds,
    stale_clip_reason,
    tries_shown,
    try_name,
    use_music_again,
    use_try,
    versions,
    why_the_checks_havent_passed,
)

from .ad_approvals import VERSION_RESTORED
from .loop import Failed, Refused
from .models import ToolCall
from .money import dollars
from .producer_common import AdTool, _a_planned_scene, _listed, _photos_in_use, _scenes, _the_ad

_KEPT_CARD_CLIP = "kept-card-clip:v1 "


class CreateMusic(AdTool):
    """Create background music for the plan and its end card. Use the ad's planned music
    description unless it needs to change. Only once the planning checks have passed."""

    name = "create_music"

    mood: str | None = Field(
        default=None,
        min_length=1,
        description="Leave empty to use the music described in the plan. Describe the music "
        "if it should change or if none is planned.",
    )

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or not job.scenes.exists():
            raise Refused("the ad hasn't been planned yet, and the music is as long as its script.")
        not_passed = why_the_checks_havent_passed(job)
        if not_passed is not None:
            raise Refused(not_passed)
        mood = music_mood(self.mood if self.mood is not None else job.music_mood)
        if not mood:
            raise Refused("describe how the music should sound for this plan.")
        seconds = music_seconds(job)
        made = job.produced.filter(
            kind=ProducedItem.Kind.MUSIC, text__in=music_prompts_for(mood), seconds__gte=seconds
        )
        music = made.order_by("version").last()
        if music is not None:
            assert music.seconds is not None
            cost = dollars(_spent_on_music(job, music.text, round(music.seconds)))
            if music == latest(job, ProducedItem.Kind.MUSIC):
                return (
                    "The music was already made in this mood for this script (version "
                    f"{music.version}, {music.seconds:g} seconds), so nothing was made or paid "
                    f"for again. Making it cost {cost}."
                )
            again = use_music_again(job, music)
            return (
                "The music was already made in this mood for this script (version "
                f"{music.version}), so it is the ad's music again as version {again.version}, "
                f"and nothing was made or paid for again. Making it cost {cost}."
            )
        music = create_music(job, mood, seconds)
        assert music.seconds is not None
        return (
            f"Made the music (version {music.version}, {music.seconds:g} seconds): {mood}. "
            "It isn't shown to the shop owner: they hear it in the finished ad."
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


class AssembleAd(AdTool):
    """Assemble the finished ad from every scene's clip, in order, with each scene's overlay,
    the music and the end card, and show it to the shop owner in the chat. Speaking and
    voice-over clips keep their sound and have captions timed from the words. Music-only
    clips play at their planned length with the music alone. If every cut is music-only,
    the cuts follow the music's beats. Only once every scene is finished and the music is
    made. Costs nothing."""

    name = "assemble_ad"
    runs_while_paused = True

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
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
        sounded = [cut["sounded"] for cut in ad.cuts]
        if all(sounded):
            how = (
                f"each clip with its own sound, up to {assembly.AFTER_LAST_WORD_SECONDS:g} "
                "seconds after its last word, with captions of the written line, the music under "
                "the voice, "
            )
        elif any(sounded):
            how = "speech and captions on the spoken cuts, the music alone on the other cuts, "
        else:
            how = "clips timed to the music's beats where possible, with the music alone, "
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
    spent = _summed(_paid_for_the_ad(session, ad.job).filter(created_at__gt=before.created_at))
    return (
        f" The changes since ad version {before.version} cost {dollars(spent)}:"
        " tell the shop owner in one line what changed and what it cost."
    )


class UseVersion(AdTool):
    """Use one of a scene's versions again, numbered as the scene's card and read_ad number
    them (v1 is its first), for nothing: its clip is brought back as the scene's newest
    version, with nothing made, judged or paid for, and once an ad has been shown it is
    assembled again with it. Restores the original scene row too. If the voice or presenter
    changed, quote the refilm cost and wait for agreement first."""

    name = "use_version"
    # Spends nothing.
    runs_while_paused = True

    scene: int = Field(description="The number of the scene.")
    version: int = Field(
        description="The clip number from the scene card or the version number from read_ad. "
        "Use 1 for Clip 1 or v1."
    )

    cost_quote: int | None = Field(
        default=None,
        description="The earlier use_version cost quote, only after the owner agrees to refilm.",
    )
    confirmation: str | None = Field(
        default=None,
        description="The full later owner reply agreeing to the quoted refilm cost.",
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        number = scene.number
        made = versions(scene)
        chosen = made[self.version - 1] if 1 <= self.version <= len(made) else None
        if chosen is None or chosen.clip is None:
            raise Refused(
                card_versions.missing_clip(
                    scene, self.version, card_versions.shown(scene, made=made)
                )
            )
        if not go_back_is_free(scene, self.version):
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
                f"Scene {number}'s v{self.version} {VERSION_RESTORED} "
                "No filming has been paid for yet. Start its scene agent to draw a current picture "
                "and film it with the current voice and presenter, then assemble the ad."
            )
        in_use = _current_clip_in_use(scene)
        if (
            in_use is not None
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


class KeepTry(AdTool):
    """Keep a clip the shop owner names on the scene card, even if it failed a check. Pass
    its clip number as version. Once an ad has been shown, assemble it again with that clip."""

    name = "keep_try"
    # Spends nothing.
    runs_while_paused = True

    scene: int = Field(description="The number of the scene.")
    version: int | None = Field(
        default=None, description="The number on the scene card. Use 1 for Clip 1 or v1."
    )
    try_number: int | None = Field(
        default=None,
        description="Use when a background step or older saved instruction gives a try number. "
        "Try 0 can keep a clip saved before its step failed.",
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        number = scene.number
        if (self.version is None) == (self.try_number is None):
            raise Refused("give one clip number from the scene card.")
        if self.version is not None:
            _keep_card_clip(call, scene, self.version)
            return (
                f"Scene {number} keeps clip {self.version}."
                f"{assembled_again(call.session, scene.job)}"
            )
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


def _keep_card_clip(call: ToolCall, scene: Scene, number: int) -> None:
    """Commit the selection with its checkpoint before joining the ad."""
    with transaction.atomic():
        call.refresh_from_db(fields=["result"], from_queryset=ToolCall.objects.select_for_update())
        if call.result.startswith(_KEPT_CARD_CLIP):
            latest_clip = _latest_clip(scene)
            if latest_clip is None or call.result != f"{_KEPT_CARD_CLIP}{latest_clip.pk}":
                raise Refused(f"scene {scene.number}'s clip changed since this selection.")
            return
        try:
            gone = card_versions.use(scene, number)
        except card_versions.CantUse as refused:
            raise Refused(str(refused)) from refused
        clip = gone.version.clip
        assert clip is not None and not gone.clip_to_make, "keeping a clip restores the saved clip"
        call.result = f"{_KEPT_CARD_CLIP}{clip.pk}"
        call.save(update_fields=["result"])


def _assembled_again(call: ToolCall) -> str:
    """Once an ad has been shown, assemble it again from the scenes as they stand and say so,
    as a sentence to follow another; or say why it wasn't. Blank before the first ad: the
    producer assembles that one once every scene is made."""
    return assembled_again(call.session, call.job)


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


class CostSoFar(AdTool):
    """What the ad has cost so far, in all and by part: each scene's steps, with the fixing
    agent's work on them; each of your other tools; and your own turns. Costs nothing."""

    name = "cost_so_far"
    # Reads what is kept; spends nothing.
    runs_while_paused = True

    def run(self, call: ToolCall) -> str:
        from .producer import PRODUCER

        job = _the_ad(call, self.ad)
        paid = _paid_for_the_ad(call.session, job)
        total = _summed(paid)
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


def _paid_for_the_ad(session: Session, job: Job | None) -> QuerySet[ModelCall]:
    paid = session.model_calls.all()
    if job is not None and session.jobs.exclude(pk=job.pk).exists():
        return paid.filter(Q(job=job) | Q(tool_call__job=job))
    return paid


def _summed(calls: QuerySet[ModelCall]) -> Decimal:
    """What `calls` cost, together."""
    cost: Decimal | None = calls.aggregate(cost=Sum("cost_usd"))["cost"]
    return cost or Decimal(0)


def assemble_the_ad(session: Session, job: Job, made_for: str = "") -> tuple[ProducedItem, bool]:
    """Assemble the finished ad from every scene's clip and the music, and show it in the
    chat. An earlier matching render can be kept as the ad again without rendering it again.
    Gives the ad, and whether it was already assembled. Refuses,
    saying why, until every scene is finished and the music is made. Costs nothing. A fix
    plan's ad is shown labelled with what it was `made_for`, as "scene 2 v2 black toilet"."""
    try:
        with step_lines.showing(job, step_lines.JOINING_AD), transaction.atomic():
            # Keep the choices, current version and message on the same job lock as
            # cut-window edits and card swaps.
            job = Job.objects.select_for_update().get(pk=job.pk)
            scene_clips, music = assembly_inputs(job)
            assert music is not None
            timeline = work.ad_timeline(scene_clips, music)
            # Only compared here. The card's photo is described when the ad is joined.
            card = end_card_parts(job, say=False).record()
            current = latest(job, ProducedItem.Kind.FINISHED_AD)
            for ad in job.produced.filter(
                kind=ProducedItem.Kind.FINISHED_AD, made_from=music
            ).order_by("-version"):
                if timeline.matches(ad.cuts) and (ad.end_card or {}).get("card") == card:
                    if current is not None and ad != current:
                        ad = job.produced.create(
                            kind=ProducedItem.Kind.FINISHED_AD,
                            version=current.version + 1,
                            file=ad.file,
                            made_from=ad.made_from,
                            seconds=ad.seconds,
                            cuts=ad.cuts,
                            captions=ad.captions,
                            end_card=ad.end_card,
                        )
                    _show(session, ad, made_for)
                    return ad, True
            ad = assemble_ad(job, scene_clips, music, timeline)
            _show(session, ad, made_for)
            return ad, False
    except AssemblyFailed as failed:
        post_notice(
            job,
            notices.ASSEMBLY_FAILED,
            f"ffmpeg couldn't put the ad together from scenes "
            f"{', '.join(str(clip.scene.number) for clip, _ in scene_clips if clip.scene)}' "
            "clips and the music, so no "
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


def assembly_inputs(
    job: Job, *, music_required: bool = True
) -> tuple[list[tuple[ProducedItem, ProducedItem | None]], ProducedItem | None]:
    """The kept clips and music, after the checks shared by previewing cuts and joining."""
    scenes = list(job.scenes.all())
    being_made = [
        scene.number
        for scene in scenes
        if scene.steps.filter(
            kind__in=[SceneStep.Kind.CLIP, SceneStep.Kind.SCENE_AGENT],
            status=SceneStep.Status.RUNNING,
        ).exists()
    ]
    unfinished = [
        scene.number
        for scene in scenes
        if scene.status != Scene.Status.FINISHED and scene.number not in being_made
    ]
    blockers = []
    if unfinished:
        isnt, them = ("isn't", "it") if len(unfinished) == 1 else ("aren't", "them")
        blockers.append(
            f"{_scenes(unfinished)} {isnt} finished. Film {them} again or remove {them} "
            f"with remove_scene{'.' if being_made else ', then assemble the ad.'}"
        )
    if being_made:
        is_, it = ("clip is", "it's") if len(being_made) == 1 else ("clips are", "they're")
        blockers.append(
            f"{_scenes(being_made)}'s {is_} still being made. You'll be told when {it} "
            "ready; assemble the ad then."
        )
    if blockers:
        raise Refused(" ".join(blockers))
    music = latest(job, ProducedItem.Kind.MUSIC)
    if music_required and music is None:
        raise Refused(
            "the music hasn't been made yet, and it plays through the ad. Create the "
            "music, then assemble the ad."
        )
    return [_clip_and_transcript(scene) for scene in scenes], music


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
    if clip is None or stale.current_clip(scene) != clip:
        reason = stale_clip_reason(scene, clip) if clip is not None else ""
        reason = reason or f"Scene {scene.number} has no up-to-date clip."
        raise Refused(f"{reason} Film it again or remove it with remove_scene.")
    transcript = work.clip_transcript(clip)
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
    """Show a finished ad when it differs from the last one shown for this job."""
    files = ad.job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).values("file")
    same_ad = Q(ad=ad.job.number)
    if ad.job.number == 1:
        same_ad |= Q(ad__isnull=True)
    shown = (
        Attachment.objects.filter(
            same_ad,
            message__session=session,
            message__role=Message.Role.AGENT,
            kind=Attachment.Kind.VIDEO,
            file__in=files,
        )
        .order_by("-message__seq")
        .values_list("file", flat=True)
        .first()
    )
    if shown != ad.file:
        messages.add(
            session,
            role=Message.Role.AGENT,
            ad=ad.job.number,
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
