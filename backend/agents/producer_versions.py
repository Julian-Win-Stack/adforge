"""Make music, assemble the ad, and restore or report on earlier versions."""

from django.db import transaction
from django.db.models import Q, QuerySet
from pydantic import AliasChoices, Field

from chat import messages
from chat.models import Attachment, Message, Session
from jobs import (
    ad_words,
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
)

from .ad_approvals import VERSION_RESTORED
from .loop import Failed, Refused
from .models import ToolCall
from .plan_tools import first_build
from .producer_common import AdTool, _a_planned_scene, _listed, _photos_in_use, _scenes, _the_ad

_KEPT_CARD_CLIP = "kept-card-clip:v1 "
_AWAITING_REVIEW = "awaiting_initial_review"


class CreateMusic(AdTool):
    """Create background music for the plan and its end card. Use the ad's planned music
    brief unless it needs to change."""

    name = "create_music"

    mood: str | None = Field(
        default=None,
        min_length=1,
        description="Leave empty to use the plan's music brief. Otherwise give the whole "
        "request: the track length and clean ending, tempo in BPM, two to four named "
        "instruments, when it builds and where the lift lands, instrumental only with no "
        "vocals, and what to avoid. Follow the shop owner's music request.",
    )

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or not job.scenes.exists():
            raise Refused("the ad hasn't been planned yet, and the music is as long as its script.")
        brief = music_mood(self.mood if self.mood is not None else job.music_mood)
        if not brief:
            raise Refused("give the music brief for this plan.")
        seconds = music_seconds(job)
        made = job.produced.filter(
            kind=ProducedItem.Kind.MUSIC, text__in=music_prompts_for(brief), seconds__gte=seconds
        )
        music = made.order_by("version").last()
        if music is not None:
            assert music.seconds is not None
            if music == latest(job, ProducedItem.Kind.MUSIC):
                return (
                    "The music was already made from this request for this script (version "
                    f"{music.version}, {music.seconds:g} seconds), so nothing was made again."
                )
            again = use_music_again(job, music)
            return (
                "The music was already made from this request for this script (version "
                f"{music.version}), so it is the ad's music again as version {again.version}, "
                "and nothing was made again."
            )
        music = create_music(job, brief, seconds)
        assert music.seconds is not None
        return (
            f"Made the music (version {music.version}, {music.seconds:g} seconds): {brief}. "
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
    """Assemble the ad's clips and text-only cuts in order, with music and the end card.
    The words page draws over the clips and on the plain text-only and end-card stretches.
    Hold the initial join for the Producer's review. Later owner-requested edits are shown
    in the chat. Speaking and voice-over clips keep their sound
    and have captions timed from the words. Music-only
    clips play with the music alone. In an all-music ad the clips follow the closest beats
    they can reach, and text-only cuts keep their planned lengths. Call once the footage
    and music are ready."""

    name = "assemble_ad"
    runs_while_paused = True

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or not job.scenes.exists():
            raise Refused("the ad hasn't been planned yet, and it is assembled from its scenes.")
        ad, again = assemble_the_ad(call.session, job)
        reviewing = _awaiting_review(job) is not None
        words = (ad.end_card or {}).get("words_page")
        if again:
            parts = (
                "clips, music and words page"
                if words
                else "clips, overlays, this music and end card"
            )
            status = (
                "and is held for the initial review" if reviewing else "and shown to the shop owner"
            )
            return (
                f"The ad was already assembled from these {parts} "
                f"(version {ad.version}, {ad.seconds:g} seconds) {status}, "
                "so nothing was made again."
            )
        first, *rest = ad.cuts
        first_kind = " (no clip)" if first["clip"] is None else ""
        plays = [
            f"Scene {first['scene']}{first_kind} plays from {first['start']:g} to "
            f"{first['end']:g} seconds"
        ]
        for cut in rest:
            kind = " (no clip)" if cut["clip"] is None else ""
            plays.append(f"scene {cut['scene']}{kind} from {cut['start']:g} to {cut['end']:g}")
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
        elif any(cut["clip"] is not None for cut in ad.cuts):
            how = "clips timed to the music's beats where possible, with the music alone, "
        else:
            how = "the planned text-only cuts with music, "
        page_or_parts = "the words page" if words else "each scene's overlay and the end card"
        if reviewing:
            return (
                f"Assembled the ad (version {ad.version}, {ad.seconds:g} seconds) from "
                f"{how}{page_or_parts}. {_listed(plays)}. The owner will receive one video at "
                "the end of the initial review."
            )
        return (
            f"Assembled the ad (version {ad.version}, {ad.seconds:g} seconds) from "
            f"{how}{page_or_parts}, and showed "
            f"it to the shop owner in the chat. {_listed(plays)}. Tell the shop owner."
        )


class UseVersion(AdTool):
    """Use one of a scene's versions again, numbered as the scene's card and read_ad number
    them (v1 is its first). Its clip is brought back as the scene's newest version without
    making or judging it again. Once an ad has been shown it is
    assembled again with it. Restores the original scene row too. If the voice or presenter
    changed, ask for approval before restoring it for filming."""

    name = "use_version"
    # Spends nothing.
    runs_while_paused = True

    scene: int = Field(description="The number of the scene.")
    version: int = Field(
        description="The clip number from the scene card or the version number from read_ad. "
        "Use 1 for Clip 1 or v1."
    )

    approval: int | None = Field(
        default=None,
        validation_alias=AliasChoices("approval", "cost_quote"),
        description="The earlier use_version approval request, after the owner agrees to refilm.",
    )
    confirmation: str | None = Field(
        default=None,
        description="The full later owner reply agreeing to refilm this version.",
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

            offered = version_refilms.consent(scene, chosen, call, self.approval, self.confirmation)
            if offered is not None:
                return offered
            try:
                go_back(scene, self.version)
            except SceneBusy as busy:
                raise Refused(str(busy)) from busy
            return (
                f"Scene {number}'s v{self.version} {VERSION_RESTORED} "
                "It hasn't been filmed again yet. Start its scene agent to draw a current picture "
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
            f"brought back without making it again.{_assembled_again(call)}"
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
                "ended, is the scene's clip now. Scene "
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
            f"{versions(scene)[-1].label}. Nothing was made again."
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
        "and shown to the shop owner. Tell them in one line what changed."
    )


def assemble_the_ad(session: Session, job: Job, made_for: str = "") -> tuple[ProducedItem, bool]:
    """Join the ad or find a saved render that matches its current cuts, words and music.

    Hold the initial ad for review. Show later edits when joined, with a label when they
    were `made_for` a fix plan. Refuse until every scene is finished and music is ready.
    Return the ad and whether its render was reused.
    """
    try:
        with step_lines.showing(job, step_lines.JOINING_AD):
            return ad_words.with_current_drawing(lambda: _assemble_current(session, job, made_for))
    except ad_words.DrawingFailed as failed:
        post_notice(job, notices.WORDS_PAGE_DRAW_FAILED, str(failed), Message.Level.PROBLEM)
        raise Failed(
            f"the words page could not be drawn for the ad's current timeline. {failed}"
        ) from failed


def _assemble_current(session: Session, job: Job, made_for: str) -> tuple[ProducedItem, bool]:
    try:
        with transaction.atomic():
            # Keep the choices, current version and message on the same job lock as
            # cut-window edits and card swaps.
            job = Job.objects.select_for_update().get(pk=job.pk)
            scenes, music = assembly_inputs(job)
            assert music is not None
            timeline = work.ad_timeline(scenes, music, job=job)
            layer = ad_words.layer_of(job.words_page)
            if layer is None and any(part.clip is None for part in scenes) and first_build(job):
                raise Refused(
                    "Write the words page before joining. It supplies the picture and moving "
                    "words for each fallback scene with no clip."
                )
            # Only compared here. The card's photo is described when the ad is joined.
            card_key = "words_page" if layer is not None else "card"
            card = layer if layer is not None else end_card_parts(job, say=False).record()
            current = latest(job, ProducedItem.Kind.FINISHED_AD)
            awaiting_review = _awaiting_review(job) is not None
            for ad in job.produced.filter(
                kind=ProducedItem.Kind.FINISHED_AD, made_from=music
            ).order_by("-version"):
                if timeline.matches(ad.cuts) and (ad.end_card or {}).get(card_key) == card:
                    if current is not None and ad != current:
                        end_card = ad.end_card.copy() if ad.end_card is not None else None
                        if end_card is not None:
                            end_card.pop(_AWAITING_REVIEW, None)
                        ad = job.produced.create(
                            kind=ProducedItem.Kind.FINISHED_AD,
                            version=current.version + 1,
                            file=ad.file,
                            made_from=ad.made_from,
                            seconds=ad.seconds,
                            cuts=ad.cuts,
                            captions=ad.captions,
                            end_card=end_card,
                        )
                    if not awaiting_review:
                        _show(session, ad, made_for)
                    return ad, True
            ad = assemble_ad(job, scenes, music, timeline)
            if current is None:
                ad.end_card = (ad.end_card or {}) | {_AWAITING_REVIEW: True}
                ad.save(update_fields=["end_card"])
            elif not awaiting_review:
                _show(session, ad, made_for)
            return ad, False
    except AssemblyFailed as failed:
        post_notice(
            job,
            notices.ASSEMBLY_FAILED,
            f"ffmpeg couldn't put the ad together from the cuts for scenes "
            f"{', '.join(str(part.scene.number) for part in scenes)} and the music, so no "
            f"new ad was made and the producer was told it failed. ffmpeg said: {failed}",
            Message.Level.PROBLEM,
        )
        raise Failed(
            "the clips and music couldn't be put together into the ad, as ffmpeg failed: "
            f"{_last_line(str(failed))} Every clip and the music are kept."
            + (
                ""
                if isinstance(failed, AssemblyTimedOut)
                else " Assembling the same clips again fails the same way."
            )
        ) from failed


def _awaiting_review(job: Job) -> ProducedItem | None:
    return job.produced.filter(
        kind=ProducedItem.Kind.FINISHED_AD, version=1, end_card__awaiting_initial_review=True
    ).first()


def show_unposted_ads(session: Session, *, force: bool = False) -> None:
    """Deliver the latest join after review, or the initial join when work ends early."""
    waiting = list(
        session.jobs.filter(produced__end_card__awaiting_initial_review=True)
        .order_by("number")
        .values_list("pk", flat=True)
        .distinct()
    )
    if not waiting:
        return
    # A progress reply while another ad is still being made can precede this ad's review.
    other_work = not force and any(first_build(job) for job in session.jobs.exclude(pk__in=waiting))
    for job_id in waiting:
        with transaction.atomic():
            job = Job.objects.select_for_update().get(pk=job_id)
            initial = _awaiting_review(job)
            if initial is None:
                continue
            ad = latest(job, ProducedItem.Kind.FINISHED_AD) or initial
            if other_work and ad == initial and not _review_attempted(initial):
                continue
            _show(session, ad)
            assert initial.end_card is not None
            initial.end_card.pop(_AWAITING_REVIEW)
            initial.save(update_fields=["end_card"])


def _review_attempted(ad: ProducedItem) -> bool:
    return ad.job.tool_calls.filter(
        tool="see",
        arguments__what="finished_ad",
        created_at__gte=ad.created_at,
        finished_at__isnull=False,
    ).exists()


def assembly_inputs(
    job: Job, *, music_required: bool = True
) -> tuple[list[work.SceneCut], ProducedItem | None]:
    """The scenes, any kept footage and music, shared by previewing cuts and joining."""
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
        next_step = (
            "Follow the first-build shot recovery in the ad snapshot and keep each slot."
            if first_build(job)
            else f"Film {them} again or remove {them} "
            f"with remove_scene{'.' if being_made else ', then assemble the ad.'}"
        )
        blockers.append(f"{_scenes(unfinished)} {isnt} finished. {next_step}")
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
    return [
        work.SceneCut(scene)
        if scene.kind == Scene.Kind.TEXT
        else work.SceneCut(scene, *_clip_and_transcript(scene))
        for scene in scenes
    ], music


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
        if first_build(scene.job):
            raise Refused(f"{reason} Follow the first-build shot recovery and keep this slot.")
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
