"""Make music, assemble the ad, and restore or report on earlier versions."""

from collections.abc import Mapping
from typing import Any, Literal, get_args
from uuid import UUID

from django.db import transaction
from django.db.models import Q, QuerySet
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    ValidationInfo,
    model_validator,
)

from chat import messages
from chat.models import Attachment, Message, Session
from gateway.types import MusicRefused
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
from jobs.music_mix import DEFAULT_MUSIC_MIX, MusicMix
from jobs.notices import post_notice
from jobs.plan_form import MUSIC_FROM_FEELING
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
    music_seconds,
    saved_music,
    stale_clip_reason,
    tries_shown,
    try_name,
    use_music_again,
    use_try,
    versions,
)

from . import one_agent_scenes, try_on
from .ad_approvals import VERSION_RESTORED, ReadsOldApprovalCalls
from .loop import Failed, Refused
from .models import PLAN_DETAIL, ToolCall
from .one_agent_filming import KEPT_PREVIOUS_CLIP
from .producer_common import AdTool, _a_planned_scene, _listed, _photos_in_use, _scenes, _the_ad

_KEPT_CARD_CLIP = "kept-card-clip:v1 "
JOIN_STALE_CLIP = (
    "A clip made before the scene's line, voice, person or place changed can't be kept: film again."
)
JOIN_KEY_MOMENT = (
    "The key-moment scene must be marked and keep at least 1 second of its mark; "
    "new footage for it needs a new mark."
)

type MusicMixChoice = MusicMix | Literal["reset"] | None

WordsAnswerText = Literal["the words are off the product", "the product fills the frame"]
WORDS_OFF_PRODUCT, PRODUCT_FILLS_FRAME = get_args(WordsAnswerText)
_WORDS_ANSWERS_MEAN = (
    f'"{WORDS_OFF_PRODUCT}": in every frame the words sit clear of the product. '
    f'"{PRODUCT_FILLS_FRAME}": the product takes up almost the whole frame, so there is no '
    "other place for the words."
)
WORDS_AND_PRODUCT_HELP = (
    "Asked for each filmed scene the words page shows words over. Look at that scene's words "
    "picture from write_words_page: its frames show where the product is while the words are "
    "on. The product or the camera can move during the shot, so look at every frame. "
    f"{_WORDS_ANSWERS_MEAN} When neither is true, change the words page first."
)


class WordsAndProduct(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: int = Field(description="The scene number.")
    answer: WordsAnswerText


class CreateMusic(AdTool):
    """Create background music for the plan and its end card. Use the ad's full planned music
    brief unless it needs to change."""

    name = "create_music"

    mood: str | None = Field(
        default=None,
        description="The full music brief: length, tempo, instruments, structure including "
        "where the music lifts, whether to leave out vocals, and what to avoid. "
        "Leave empty to use the brief from the plan.",
    )

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or not job.scenes.exists():
            raise Refused("the ad hasn't been planned yet, and the music is as long as its script.")
        brief = (self.mood or "").strip()
        mood = music_mood(brief or job.music_mood)
        if not mood:
            raise Refused("describe how the music should sound for this plan.")
        seconds = music_seconds(job)
        music = saved_music(job, mood, seconds)
        if music is not None:
            assert music.seconds is not None
            if music == latest(job, ProducedItem.Kind.MUSIC):
                return (
                    "The music was already made in this mood for this script (version "
                    f"{music.version}, {music.seconds:g} seconds), so nothing was made again."
                )
            again = use_music_again(job, music)
            return (
                "The music was already made in this mood for this script (version "
                f"{music.version}), so it is the ad's music again as version {again.version}, "
                "and nothing was made again."
            )
        try:
            music = create_music(job, mood, seconds)
        except MusicRefused as error:
            post_notice(job, notices.MUSIC_REFUSED, str(error), Message.Level.PROBLEM)
            raise Refused(
                "The music service refused this request. Try different instruments or "
                "a different mood."
            ) from error
        assert music.seconds is not None
        return (
            f"Made the music (version {music.version}, {music.seconds:g} seconds): {mood}. "
            "It isn't shown to the shop owner: they hear it in the finished ad."
        )


class OneAgentCreateMusic(CreateMusic):
    __doc__ = CreateMusic.__doc__

    mood: str | None = Field(default=None, description=MUSIC_FROM_FEELING)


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
    __doc__ = (
        "Assemble the ad's clips and text-only cuts in order, with music and the end card. "
        "The words page draws over the clips and on the plain text-only and end-card stretches. "
        "The first delivery waits for your look at the assembled ad. Later owner edits are "
        "shown as soon as they are joined. Speaking and voice-over clips keep their sound and "
        "have captions timed from the words. Music-only clips play their cut window, else their "
        "clean stretch, else the whole clip, and text-only cuts keep their planned lengths. "
        f"Call once the footage and music are ready. {JOIN_STALE_CLIP} {JOIN_KEY_MOMENT}"
    )

    name = "assemble_ad"
    runs_while_paused = True

    music_mix: MusicMixChoice = Field(
        default=None,
        description="Choose how loud the music plays under speech, on its own, or at specific "
        "moments. Leave out to keep this ad's mix. Use 'reset' to restore the starting levels.",
    )
    words_and_product: list[WordsAndProduct] = Field(
        default_factory=list, description=WORDS_AND_PRODUCT_HELP
    )

    _saved_before_the_box: bool = PrivateAttr(default=False)

    @model_validator(mode="wrap")
    @classmethod
    def _saved_without_the_box(
        cls, data: Any, handler: ModelWrapValidatorHandler[AssembleAd], info: ValidationInfo
    ) -> AssembleAd:
        """A call saved before the box existed lacks it. Run again after a restart, it still
        joins; a new call is refused a missing answer in `run`."""
        tool = handler(data)
        if (info.context or {}).get("restarted") and isinstance(data, dict):
            tool._saved_before_the_box = "words_and_product" not in data
        return tool

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or (not job.planned_video_scene_count and not job.scenes.exists()):
            raise Refused("the ad hasn't been planned yet, and it is assembled from its scenes.")
        answers = (
            None
            if self._saved_before_the_box
            else {entry.scene: entry.answer for entry in self.words_and_product}
        )
        try:
            ad, again, timeline = assemble_the_ad(
                call.session,
                job,
                defer_first_delivery=True,
                music_mix=self.music_mix,
                words_and_product=answers,
            )
        except _WordsAnswersMissing as missing:
            _save_words_answers(job, missing.page, missing.kept)
            raise Refused(_words_and_product_needed(missing.scenes)) from missing
        shown = _last_shown_file(call.session, job) == ad.file
        review = ""
        if (
            not shown
            and not job.produced.filter(
                kind=ProducedItem.Kind.FINISHED_AD, version__lt=ad.version
            ).exists()
        ):
            review = _first_review(job)
        review += _join_questions()
        words = (ad.end_card or {}).get("words_page")
        levels = _music_levels(ad)
        beat_report = _beat_report(ad)
        adjustments = "".join(f"\n{line}" for line in timeline.adjustments)
        closing = "".join(f"\n{line}" for line in timeline.closing)
        if again:
            parts = (
                "clips, music and words page"
                if words
                else "clips, overlays, this music and end card"
            )
            delivery = "shown to the shop owner" if shown else "saved for your review"
            return (
                f"The ad was already assembled from these {parts} "
                f"(version {ad.version}, {ad.seconds:g} seconds) and {delivery}, "
                f"so nothing was made again. {levels}{beat_report}" + adjustments + review + closing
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
            how = "clips with the music alone, "
        else:
            how = "the planned text-only cuts with music, "
        page_or_parts = "the words page" if words else "each scene's overlay and the end card"
        delivery = (
            "showed it to the shop owner in the chat"
            if shown
            else "saved it for your review before the shop owner sees it"
        )
        return (
            f"Assembled the ad (version {ad.version}, {ad.seconds:g} seconds) from "
            f"{how}{page_or_parts}, and {delivery}. {_listed(plays)}. {levels}{beat_report}"
            + (" Tell the shop owner." if shown else "")
            + adjustments
            + review
            + closing
        )


class _WordsAnswersMissing(Exception):
    """A join the Producer asked for lacks an answer for these scenes. The answers it did give
    are kept for the next join."""

    def __init__(
        self, scenes: list[int], page: ad_words.Page, kept: dict[str, ad_words.WordsAnswer]
    ) -> None:
        self.scenes = scenes
        self.page = page
        self.kept = kept


def _answer_words_and_product(
    job: Job, scenes: list[work.SceneCut], timeline: work.AdTimeline, answers: Mapping[int, str]
) -> None:
    """Save the Producer's answer for each filmed scene the words page, drawn for this
    timeline, shows words over, or stop the join when one is missing. An answer stays good
    while the page's drawing, the scene's clip and its cut window are unchanged. Answers are
    never judged, and one for a scene that needs none is ignored."""
    review = ad_words.review_for_join(job, timeline)
    page = job.words_page
    if page is None or review is None:
        return
    bare = set(review["scenes_without_text"])
    needed: dict[int, ad_words.WordsAnswer] = {
        part.scene.number: {
            "answer": answers.get(part.scene.number, ""),
            "layer": page["layer"],
            "clip": part.clip.pk,
            "window": part.scene.cut_window,
        }
        for part in scenes
        if part.clip is not None and part.scene.number not in bare
    }
    saved = page.get("words_and_product", {})
    missing = [
        number
        for number, wanted in needed.items()
        if not wanted["answer"]
        and ((earlier := saved.get(str(number))) is None or {**earlier, "answer": ""} != wanted)
    ]
    kept = {
        **saved,
        **{str(number): wanted for number, wanted in needed.items() if wanted["answer"]},
    }
    if missing:
        raise _WordsAnswersMissing(sorted(missing), page, kept)
    if kept != saved:
        updated = page.copy()
        updated["words_and_product"] = kept
        job.words_page = updated
        job.save(update_fields=["words_page"])


def _save_words_answers(
    job: Job, page: ad_words.Page, kept: dict[str, ad_words.WordsAnswer]
) -> None:
    """Keep the answers a refused join was given, unless the page changed meanwhile."""
    if kept == page.get("words_and_product", {}):
        return
    updated = page.copy()
    updated["words_and_product"] = kept
    Job.with_dropped.filter(pk=job.pk, words_page=page).update(words_page=updated)


def _words_and_product_needed(scenes: list[int]) -> str:
    them = "it" if len(scenes) == 1 else "each"
    return (
        f"the words page shows words over {_scenes(scenes)}, so give words_and_product for "
        f"{them} before joining. Look at the scene's words picture from write_words_page, every "
        "frame, since the product or the camera can move during the shot. "
        f"{_WORDS_ANSWERS_MEAN} When neither is true, write the words page again with the "
        "words in another place, at another time in the shot, or shorter. When a scene's clip "
        "or cut changed since its words picture was shown, writing the words page again shows it."
    )


def _beat_report(ad: ProducedItem) -> str:
    # Ads joined before ADR 0028 recorded the cuts fitted to beats.
    fitted: list[int] = ad.music_beat_cuts or []
    silent = [
        cut["scene"]
        for cut in ad.cuts
        if cut["clip"] is not None and not cut["sounded"] and cut["scene"] not in fitted
    ]
    result = []
    if (fitted or silent) and any(cut["sounded"] for cut in ad.cuts):
        result.append("Spoken cuts kept their whole words.")
    if fitted:
        verb = "ends" if len(fitted) == 1 else "end"
        result.append(f"{_scenes(fitted).capitalize()} {verb} on beats of the music.")
    if silent:
        verb = "plays" if len(silent) == 1 else "play"
        result.append(
            f"{_scenes(silent).capitalize()} {verb} the whole kept stretch of the clip, "
            "or its cut window."
        )
    if ending := work.music_ending_line(ad.music_ending):
        result.append(ending)
    return "".join(f" {sentence}" for sentence in result)


def _filmed_scene_shortfall(job: Job, scenes: list[work.SceneCut]) -> str:
    planned = job.planned_video_scene_count
    filmed = sum(part.clip is not None for part in scenes)
    if planned is None or 2 * filmed >= planned:
        return ""
    verb = "is" if filmed == 1 else "are"
    return (
        f"{filmed} of {planned} planned scenes {verb} filmed. Tell the owner which idea could "
        "not be filmed and why, and offer the closest idea that can be filmed."
    )


def _music_levels(ad: ProducedItem) -> str:
    mix = MusicMix.saved(ad.music_mix)

    def exact(value: float) -> str:
        return str(value).removesuffix(".0")

    levels = f"Music at {exact(mix.under_voice)} while someone talks and {exact(mix.alone)} alone"
    if mix.moments:
        moments = [
            f"{exact(moment.level)} from second {exact(moment.start)} to {exact(moment.end)}"
            for moment in mix.moments
        ]
        levels += f", and {_listed(moments)}"
    return levels + "."


def _first_review(job: Job) -> str:
    """Give the Producer the checks and the scene runs it can still use on its first look."""
    message_check = _message_check(job)
    look = "Then look" if message_check else "Look"
    # The clothes ad's length is where its cuts land on the beat, not the planned seconds.
    frames = (
        "Check for black or frozen frames."
        if try_on.makes_try_on(job)
        else "Check for black or frozen frames and a length more than half a second off the target."
    )
    review = [
        "Use see with what finished_ad and the ad number to look at the first join once.",
        f"Ad idea: {job.idea}" if job.idea else "",
        *message_check,
        f"{look} for words over a face or the product, cut off, outside the safe area, or "
        f"blinking off for a frame or two. {frames}",
        "You can fix the words page or the cuts, or re-make a scene with tries left in its run. "
        "Keep the chosen footage and join again if you changed the ad.",
    ]
    exhausted = []
    for scene in job.scenes.exclude(kind=Scene.Kind.TEXT).order_by("number"):
        left = one_agent_scenes.review_tries_left(scene)
        if left:
            tries = "try" if left == 1 else "tries"
            review.append(f"Scene {scene.number} has {left} {tries} left.")
        else:
            exhausted.append(scene.number)
    if exhausted:
        review.append(f"{_scenes(exhausted).capitalize()} cannot be re-made in this review.")
    review.append(
        "The owner gets the revised join if it worked, or the first join if there is no revision. "
        "Tell them what you changed and what you could not fix."
    )
    return "\n\n" + "\n".join(filter(None, review))


def _message_check(job: Job) -> list[str]:
    detail = (job.chosen_plan or {}).get(PLAN_DETAIL) or {}
    if not (message := detail.get("message")):
        return []
    carries = [
        f"Scene {number} carries: {words}"
        for number, scene in enumerate(detail.get("scenes") or [], 1)
        if (words := scene.get("carries"))
    ]
    return [
        f"The message: {message}",
        *carries,
        "First, with the sound off: is each part of the message on screen in this ad? Where a "
        "part is missing, fix the words page or re-make the scene that carries it.",
    ]


def _join_questions() -> str:
    return (
        "\n\nLook at frames on both sides of each cut.\n"
        "Does the ad feel like one world across the cuts, with the same place, light and people "
        "unless the idea changes them on purpose, and does movement carry from shot to shot?"
    )


class UseVersion(AdTool, ReadsOldApprovalCalls):
    """Use one of a scene's versions again, numbered as the scene's card and read_ad number
    them (v1 is its first). Its clip is brought back as the scene's newest version without
    making or judging it again. Once an ad has been shown it is
    assembled again with it. Restores the original scene row too. A version made with an
    earlier voice or presenter is restored on this call and needs filming again, which the
    answer says: call it when the owner asked for that version and you are sure which one,
    and tell them in one line what is filmed again. If you can't tell which version or ad
    they mean, ask one short question first."""

    name = "use_version"
    # Spends nothing.
    runs_while_paused = True

    scene: int = Field(description="The number of the scene.")
    version: int = Field(
        description="The clip number from the scene card or the version number from read_ad. "
        "Use 1 for Clip 1 or v1."
    )

    def run(self, call: ToolCall) -> str:
        # A call run again after a restart hands back what it restored, without restoring twice.
        if VERSION_RESTORED in call.result:
            return call.result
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
            reason = work.version_refilm_reason(scene, chosen.clip)
            with transaction.atomic():
                try:
                    go_back(scene, self.version)
                except SceneBusy as busy:
                    raise Refused(str(busy)) from busy
                call.result = (
                    f"Scene {number}'s v{self.version} {VERSION_RESTORED} It was {reason}, so "
                    "it hasn't been filmed again yet. File the owner's change with "
                    "file_scene_change. Use draw_scene_picture if a current starting picture "
                    "is needed. Use film with the current cast and voice, keep the clip, "
                    "then assemble the ad."
                )
                call.save(update_fields=["result"])
            return call.result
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
        ad, _, timeline = assemble_the_ad(session, job)
    except Refused as held:
        return f" The ad wasn't assembled again yet: {held} Assemble it once it can be."
    except Failed as failed:
        return f" The ad couldn't be assembled again with it: {failed}"
    return (
        f" The ad was assembled again with it (version {ad.version}, {ad.seconds:g} seconds) "
        f"and shown to the shop owner. {_music_levels(ad)}"
        + "".join(f" {line}" for line in timeline.adjustments)
        + " Tell them in one line what changed."
        + "".join(f" {line}" for line in timeline.closing)
    )


def assemble_the_ad(
    session: Session,
    job: Job,
    made_for: str = "",
    *,
    defer_first_delivery: bool = False,
    music_mix: MusicMixChoice = None,
    words_and_product: Mapping[int, str] | None = None,
) -> tuple[ProducedItem, bool, work.AdTimeline]:
    """Assemble the finished ad and show it unless the Producer is reviewing the first delivery.
    The Producer's own join gives its `words_and_product` answers by scene; a join made by
    code gives none and is never asked.
    An earlier matching render can be kept as the ad again without rendering it again.
    Gives the ad, whether it was already assembled, and its timeline. Refuses until every
    scene is finished and the music is made. A fix
    plan's ad is shown labelled with what it was `made_for`, as "scene 2 v2 black toilet"."""
    try:
        with step_lines.showing(job, step_lines.JOINING_AD):
            return ad_words.with_current_drawing(
                lambda: _assemble_current(
                    session, job, made_for, defer_first_delivery, music_mix, words_and_product
                )
            )
    except ad_words.DrawingFailed as failed:
        post_notice(job, notices.WORDS_PAGE_DRAW_FAILED, str(failed), Message.Level.PROBLEM)
        raise Failed(
            f"the words page could not be drawn for the ad's current timeline. {failed}"
        ) from failed


def _same_ending(record: dict[str, Any] | None) -> Q:
    """Finished ads whose music ended the same way. A fade is how ads joined before music
    endings were recorded ended too, so those are not joined again."""
    same = Q(music_ending__isnull=True)
    if record is None:
        return same
    return Q(music_ending=record) | same if "faded" in record else Q(music_ending=record)


def _assemble_current(
    session: Session,
    job: Job,
    made_for: str,
    defer_first_delivery: bool,
    music_mix: MusicMixChoice,
    words_and_product: Mapping[int, str] | None,
) -> tuple[ProducedItem, bool, work.AdTimeline]:
    try:
        with transaction.atomic():
            # Keep the choices, current version and message on the same job lock as
            # cut-window edits and card swaps.
            job = Job.with_dropped.select_for_update().get(pk=job.pk)
            show_now = not defer_first_delivery or _last_shown_file(session, job) is not None
            scenes, music = assembly_inputs(job)
            assert music is not None
            timeline = work.ad_timeline(scenes, music, job=job)
            # The clothes ad's cuts may trim the key moment: set_cut_windows says so.
            if not try_on.makes_try_on(job) and (
                problem := work.key_moment_cut_problem(job, scenes, timeline)
            ):
                raise Refused(problem)
            if words_and_product is not None:
                _answer_words_and_product(job, scenes, timeline, words_and_product)
            mix, mix_fits = _mix_for_join(job, timeline.seconds, music_mix)
            if mix_fits:
                timeline.adjustments.extend(mix_fits)
                post_notice(job, notices.MUSIC_MIX_FITTED, "\n".join(mix_fits), Message.Level.INFO)
            if shortfall := _filmed_scene_shortfall(job, scenes):
                timeline.adjustments.append(shortfall)
                post_notice(job, notices.TOO_FEW_FILMED_SCENES, shortfall, Message.Level.INFO)
            mix_record = mix.record()
            layer = ad_words.layer_of(job.words_page)
            # Only compared here. The card's photo is described when the ad is joined.
            card_key = "words_page" if layer is not None else "card"
            card = layer if layer is not None else end_card_parts(job, say=False).record()
            ad_words.measure_saved(job, timeline)
            current = latest(job, ProducedItem.Kind.FINISHED_AD)
            for ad in (
                job.produced.filter(
                    kind=ProducedItem.Kind.FINISHED_AD,
                    made_from=music,
                    audio_mastering_attempted=True,
                    music_beat_cuts=[],
                )
                .filter(_same_ending(timeline.ending_record()))
                .order_by("-version")
            ):
                if (
                    ad.music_mix == mix_record
                    and timeline.matches(ad.cuts)
                    and (ad.end_card or {}).get(card_key) == card
                ):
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
                            music_mix=ad.music_mix,
                            music_beat_cuts=ad.music_beat_cuts,
                            music_ending=ad.music_ending,
                            audio_mastering_attempted=True,
                            preview_file=ad.preview_file,
                            # The code that made the video, and when, not this copy's time.
                            made_on={**ad.made_on, "at": ad.created_at.isoformat()}
                            if ad.made_on
                            else None,
                        )
                    if show_now:
                        _show(session, ad, made_for)
                    return ad, True, timeline
            ad = assemble_ad(job, scenes, music, timeline, music_mix=mix)
            if show_now:
                _show(session, ad, made_for)
            return ad, False, timeline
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


def _mix_for_join(job: Job, seconds: float, choice: MusicMixChoice) -> tuple[MusicMix, list[str]]:
    if choice is None:
        return MusicMix.saved(job.music_mix).through(seconds), []
    if choice == "reset":
        choice = DEFAULT_MUSIC_MIX
    mix, notes = choice.fitted(seconds)
    record = mix.record()
    if record != job.music_mix:
        job.music_mix = record
        job.save(update_fields=["music_mix"])
    return mix, notes


def assembly_inputs(
    job: Job, *, music_required: bool = True
) -> tuple[list[work.SceneCut], ProducedItem | None]:
    """The scenes, any kept footage and music, shared by previewing cuts and joining."""
    scenes = list(job.scenes.all())
    if not scenes:
        raise Refused("this ad has no scenes to join. Add a scene and finish it first.")
    being_made = [
        scene.number
        for scene in scenes
        if scene.steps.filter(
            kind__in=(
                SceneStep.Kind.CLIP,
                *one_agent_scenes.MAKING_STEPS,
            ),
            status=SceneStep.Status.RUNNING,
        ).exists()
    ]
    unfinished = [
        scene
        for scene in scenes
        if scene.status != Scene.Status.FINISHED and scene.number not in being_made
    ]
    blockers = []
    if unfinished:
        isnt, them = ("isn't", "it") if len(unfinished) == 1 else ("aren't", "them")
        problem = f"{_scenes([scene.number for scene in unfinished])} {isnt} finished."
        blockers.append(
            f"{problem} Film {them} again or remove {them} with remove_scene"
            f"{'.' if being_made else ', then assemble the ad.'}"
        )
    if being_made:
        verb = "has" if len(being_made) == 1 else "have"
        blockers.append(
            f"{_scenes(being_made).capitalize()} still {verb} work in progress. "
            "You'll be told when it finishes; assemble the ad then."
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


def _clip_for_join(scene: Scene) -> tuple[ProducedItem | None, ProducedItem | None]:
    """Return the latest kept clip and whether it is still usable for the join."""
    newest = (
        scene.produced.filter(
            kind=ProducedItem.Kind.CLIP,
            step__status=SceneStep.Status.FINISHED,
            **SceneStep.made_for(scene, through="step__"),
        )
        .order_by("version")
        .last()
    )
    current = newest if newest is not None and stale.current_clip(scene) == newest else None
    return newest, current


def _clip_and_transcript(scene: Scene) -> tuple[ProducedItem, ProducedItem | None]:
    """The current clip and its transcript: from the clip for H3, its line audio for older
    clips. Clips can play without captions when transcription failed.
    """
    newest, clip = _clip_for_join(scene)
    if clip is None:
        reason = stale_clip_reason(scene, newest) if newest is not None else ""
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


def publish_first_joins(
    session: Session, *, producer_copy: UUID, review_interrupted: bool = False
) -> None:
    """Deliver an ad once its review was attempted or the Producer stopped with an error."""
    joined = ProducedItem.objects.filter(
        job__session=session, kind=ProducedItem.Kind.FINISHED_AD
    ).values("job_id")
    requested = session.tool_calls.filter(tool=AssembleAd.name, job_id__in=joined).values("job_id")
    with transaction.atomic():
        # Take the job locks before the session lock, in the same order as a join.
        jobs = list(session.jobs.select_for_update().filter(pk__in=requested).order_by("number"))
        unshown = [job for job in jobs if _last_shown_file(session, job) is None]
        if (
            not unshown
            or not Session.objects.select_for_update()
            .filter(pk=session.pk, producer_copy=producer_copy)
            .exists()
        ):
            return
        for job in unshown:
            first = (
                job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by("version").first()
            )
            if first is None:
                continue
            look = (
                job.tool_calls.filter(
                    agent="producer",
                    tool="see",
                    arguments__what="finished_ad",
                    finished_at__gte=first.created_at,
                )
                .order_by("finished_at", "pk")
                .first()
            )
            if look is None and not review_interrupted:
                continue
            if _review_work_waiting(first):
                continue
            revised = (
                latest(job, ProducedItem.Kind.FINISHED_AD)
                if look is not None and look.answer == "made"
                else None
            )
            _post_ad(session, revised or first, "")


def _review_work_waiting(first: ProducedItem) -> bool:
    """Hold the first delivery while review work is running or its answer is unread."""
    return SceneStep.objects.filter(
        Q(status=SceneStep.Status.RUNNING)
        | Q(
            status__in=[SceneStep.Status.FINISHED, SceneStep.Status.FAILED],
            producer_read_at__isnull=True,
        ),
        scene__job=first.job,
        kind__in=one_agent_scenes.MAKING_STEPS,
        started_at__gte=first.created_at,
    ).exists()


def awaits_first_review(session: Session, job: Job) -> bool:
    """Whether a join is saved but its first delivery is still waiting."""
    return (
        job.tool_calls.filter(tool=AssembleAd.name).exists()
        and job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()
        and _last_shown_file(session, job) is None
    )


def _last_shown_file(session: Session, job: Job) -> str | None:
    files = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).values("file")
    same_ad = Q(ad=job.number)
    if job.number == 1:
        same_ad |= Q(ad__isnull=True)
    return (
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


def _show(session: Session, ad: ProducedItem, made_for: str = "") -> None:
    """Show a finished ad when it differs from the last one shown for this job."""
    if _last_shown_file(session, ad.job) != ad.file:
        _post_ad(session, ad, made_for)
    _report_give_ups(ad.job)


@transaction.atomic
def _post_ad(session: Session, ad: ProducedItem, made_for: str) -> None:
    messages.add(
        session,
        role=Message.Role.AGENT,
        ad=ad.job.number,
        text=f"Ad version {ad.version}, with {made_for}." if made_for else "",
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, ad.file)],
    )
    _report_give_ups(ad.job)
    _report_short_scenes(ad)


def _report_short_scenes(ad: ProducedItem) -> None:
    job = ad.job
    kind = notices.SCENE_PLAYS_SHORT
    said = {
        (warning.get("scene_id"), warning.get("played_seconds"))
        for warning in job.ad_warnings
        if warning.get("kind") == kind.name
    }
    clips = job.produced.filter(
        pk__in=[cut["clip"] for cut in ad.cuts if cut.get("clip") is not None],
        kind=ProducedItem.Kind.CLIP,
        scene__isnull=False,
    )
    filmed_for = {
        clip_id: (scene_id, seconds)
        for clip_id, scene_id, seconds in clips.values_list("pk", "scene_id", "scene__seconds")
    }
    for cut in ad.cuts:
        if (planned := filmed_for.get(cut.get("clip"))) is None:
            continue
        scene_id, seconds = planned
        played = round(cut["end"] - cut["start"], 3)
        if scene_id is None or seconds is None or round(seconds - played, 3) <= 1:
            continue
        key = str(scene_id), f"{played:g}"
        if key in said:
            continue
        number = cut["scene"]
        notices.post_notice(
            job,
            kind,
            f"Scene {number} plays {played:g} seconds. It was planned at {seconds:g}.",
            Message.Level.INFO,
            scene=number,
            scene_playback=(scene_id, played),
        )
        said.add(key)


def _report_give_ups(job: Job) -> None:
    """Tell the owner about abandoned scenes when their ad is shown or rejoined."""
    kind = notices.SCENE_REPLACED_AFTER_GIVE_UP
    said = {
        warning["text"]: warning["at"]
        for warning in job.ad_warnings
        if warning.get("kind") == kind.name
    }
    calls = (
        job.tool_calls.filter(
            tool="give_up", agent="producer", answer="made", finished_at__isnull=False
        )
        .exclude(result__startswith=KEPT_PREVIOUS_CLIP)
        .order_by("finished_at", "pk")
    )
    for call in calls:
        number = call.arguments["scene"]
        reason = call.arguments["reason"].strip().rstrip(".")
        alternative = call.arguments["alternative"].strip().rstrip(".")
        text = f"Scene {number} couldn't be made. {reason}.\n{alternative}."
        assert call.finished_at is not None
        if said.get(text, "") >= call.finished_at.isoformat():
            continue
        notices.post_notice(job, kind, text, Message.Level.INFO, scene=number)
        said[text] = job.ad_warnings[-1]["at"]


def _current_clip_in_use(scene: Scene) -> ProducedItem | None:
    """The scene's newest clip, when it is made for the scene as it stands, with the shop
    owner's photos it uses now, and no clip is being made: the clip a scene tool asked for an
    unchanged clip hands back."""
    newest = _latest_clip(scene)
    if (
        newest is None
        or newest != stale.current_clip(scene)
        or scene.steps.filter(
            kind__in=[SceneStep.Kind.CLIP, SceneStep.Kind.FILM_SCENE],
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
