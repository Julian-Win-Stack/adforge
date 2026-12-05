"""Plan, change and start work on scenes for the Producer."""

import re
from collections.abc import Callable
from typing import Any

from django.db import IntegrityError, transaction
from pydantic import Field

from chat.models import Message, Session
from gateway.types import BlockedBySafetyFilter
from jobs import (
    ad_words,
    assembly,
    notices,
    plan_edits,
    product_card,
    scene_references,
    stale,
    work,
)
from jobs.ad_photos import photos_for_ad
from jobs.library import ScenePicture, library_of
from jobs.models import (
    Job,
    ProducedItem,
    Scene,
    SceneStep,
)
from jobs.notices import post_notice
from jobs.plan_checks import advice
from jobs.plan_form import FreeScenePlan, NewFreeScenePlan, SavedPerson, ShotPermission
from jobs.scene_details import (
    ScenePiece,
    pictures_missing,
    piece_missing,
)
from jobs.scene_paths import describe_planned_scene, is_silent
from jobs.work import (
    latest,
    moments_by_video,
    run_checks,
    why_the_checks_passed,
)

from . import (
    asked_changes,
    cut,
    dropped_ads,
    hard_list,
    loop,
    owner_face_requests,
    owner_quotes,
    product_shot_request,
    snapshot,
    step_signals,
)
from .loop import Refused
from .models import ToolCall
from .producer_common import (
    AdTool,
    _a_checked_scene,
    _a_planned_job,
    _a_planned_scene,
    _listed,
    _no_clip_being_made,
    _photos_in_use,
    _scenes,
    _the_ad,
    listed_numbers,
    text_only_refusal,
    whole_ad_reminder,
)
from .scene_agent.reference import refuse_page_video


class RunPlanningChecks(AdTool):
    """Report factual and length findings from the plan without changing it. Tell the
    owner the planned length before making the ad. Fix findings in the plan or tell the
    owner; scene work can continue when the fact check cannot give an answer.
    Set words_page to true to check the visible text of a saved words page."""

    name = "run_planning_checks"

    words_page: bool = Field(
        default=False, description="Check the saved words page and report its facts as written."
    )

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or not job.scenes.exists():
            raise Refused("the ad hasn't been planned yet, and the checks are run on its script.")
        if self.words_page:
            return _check_words_page(job)
        review = run_checks(job)
        summary = (
            f"Planned length with the end card: {review.duration:g} seconds."
            if review.duration is not None
            else "The planned length cannot be estimated until every scene has a usable duration."
        )
        if not review.problems and review.fact_error is None:
            return "\n".join(
                [
                    f"The checks passed. {why_the_checks_passed(job)} The ad is ready to render.",
                    summary,
                    _script(job),
                ]
            )
        fixes = {
            "line": "Fix the claim using the page or the owner's own words, or tell the owner "
            "what the source could not confirm.",
            "line_length": "Adjust the scene or its line so it fits one clip. Split a line "
            "that needs more than one clip, then check the plan again.",
            "ad_length": "Adjust the plan or tell the owner how long it will be before making it.",
            "owner_line_length": "Ask the shop owner, with splitting as your pick, in about "
            'these words: "This line is too long for one clip. Split it into two scenes, '
            'keeping every word (one extra clip)? Or shall I shorten it?" Make nothing for '
            "this scene until they answer; the rest of the ad goes on. If they choose split: "
            "cut the line at a natural break into consecutive pieces, every word kept in "
            "order and each short enough for one clip (two pieces, more only if two are "
            "still too long), with edit_scene for the first piece and add_scene right after "
            "it for each other piece, owner_asked true. If they choose shorten: "
            "shorten_owner_line. If they send a new line instead, use it as their new line. "
            "Then run the planning checks again.",
        }
        report = []
        for problem in review.problems:
            finding = f"{problem.detail} {problem.reason}"
            if problem.about != "line":
                finding = f"{problem.detail} Why: {problem.reason} {fixes[problem.about]}"
            post_notice(
                job,
                notices.PLANNING_CHECK_HANDED_BACK,
                finding,
                Message.Level.PROBLEM,
                scene=problem.scene.number if problem.scene else None,
            )
            report.append(finding)
        if any(problem.about == "line" for problem in review.problems):
            report.append(fixes["line"])
        if not any(problem.about == "ad_length" for problem in review.problems):
            report.append(summary)
        findings = "\n".join([*report, _script(job)])
        if review.fact_error is not None:
            raise loop.PartialFailure(review.fact_error, findings) from review.fact_error
        return findings


def _check_words_page(job: Job) -> str:
    try:
        current, words = ad_words.with_current_drawing(lambda: _current_words_page(job))
        return work.check_words_page(current, words)
    except assembly.InvalidCutWindow as invalid:
        raise Refused(str(invalid)) from invalid
    except ad_words.DrawingFailed as failed:
        detail = f"The words page could not be drawn for the ad's current timeline. {failed}"
        post_notice(job, notices.WORDS_PAGE_DRAW_FAILED, detail, Message.Level.PROBLEM)
        raise loop.Failed(detail) from failed
    except BlockedBySafetyFilter as blocked:
        detail = "The safety filter blocked the words page fact check."
        post_notice(job, notices.WORDS_PAGE_CHECK_FAILED, detail, Message.Level.PROBLEM)
        raise loop.Failed(detail) from blocked


def _current_words_page(job: Job) -> tuple[Job, list[str]]:
    from .producer_versions import assembly_inputs

    with transaction.atomic():
        job = Job.with_dropped.select_for_update().get(pk=job.pk)
        if job.words_page is None:
            raise Refused("this ad has no words page yet. Call write_words_page first.")
        clips, music = assembly_inputs(job)
        timeline = work.ad_timeline(clips, music, job=job)
        return job, ad_words.text_for(job, timeline)


# B-roll pictures belong to the scene agent, including the first make.
NO_STARTING_PICTURE = "scene {scene} needs a starting picture; call draw_scene_picture."


def _heard_otherwise(audio: ProducedItem, line: str) -> str | None:
    """What `audio` was heard saying when its transcript's words aren't `line`'s, compared
    as letters and digits only, so spacing, case and punctuation don't count; None when they
    are, or when it hasn't been transcribed."""
    heard = (
        ProducedItem.objects.filter(
            made_from=audio,
            kind=ProducedItem.Kind.TRANSCRIPT,
            step__status=SceneStep.Status.FINISHED,
        )
        .order_by("version")
        .last()
    )
    if heard is None or _letters_and_digits(heard.text) == _letters_and_digits(line):
        return None
    return heard.text


def _letters_and_digits(words: str) -> str:
    return "".join(character for character in words.lower() if character.isalnum())


def _made_for_the_plan(scene: Scene) -> dict[str, Any]:
    """The filter for clips whose step was made for the scene as it stands, its line aside:
    the audio a clip speaks holds its line."""
    made_for = SceneStep.made_for(scene, through="step__")
    del made_for["step__line"]
    return made_for


class _OwnerChange(AdTool):
    owner_asked: bool = Field(
        default=False,
        description="True when the owner asked for this change. False for your own re-plan.",
    )


class ShortenOwnerLine(AdTool):
    """Shorten the shop owner's own too-long line, only after they chose shortening over
    splitting it. They are told the old line and the new one. Run the planning checks after."""

    name = "shorten_owner_line"

    scene: int = Field(description="The number of the scene.")

    def run(self, call: ToolCall) -> str:
        from jobs.owner_direction import keeps_exact_line

        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        if not keeps_exact_line(scene):
            raise Refused(f"scene {scene.number}'s line isn't the shop owner's own exact line.")
        if work.fits_one_clip(scene.line):
            raise Refused(f"scene {scene.number}'s line already fits one clip.")
        fits = work.shorten_owner_line(scene.job, scene)
        scene.refresh_from_db()
        if not fits:
            post_notice(
                scene.job,
                notices.PLANNING_CHECK_HANDED_BACK,
                f"Scene {scene.number}'s line, the shop owner's own, still takes too long to "
                "say after the shortenings the owner chose; the producer must split it.",
                Message.Level.PROBLEM,
                scene=scene.number,
            )
            return (
                f'Scene {scene.number}\'s line was shortened to "{scene.line}" but still takes '
                "too long to say: split it with edit_scene and add_scene."
            )
        return (
            f'Scene {scene.number}\'s line is now "{scene.line}"; the owner was told. Run the '
            "planning checks next."
        )


class _FreeSceneChanges(_OwnerChange):
    overlay: str | None = Field(
        default=None,
        description="Words the app draws on the finished ad. Null keeps the saved words.",
    )
    person: SavedPerson | None = Field(
        default=None, description="A saved person to use when the ad has none."
    )
    voice: str | None = Field(default=None, description="A voice to use when the ad has none.")


class OneAgentEditScene(_FreeSceneChanges):
    """Give the changed scene in scene_plan. An omitted purpose keeps the saved purpose."""

    name = "edit_scene"
    runs_on_hold = True
    scene: int = Field(description="The number of the scene.")
    scene_plan: FreeScenePlan | None = Field(
        default=None, description="Give the whole changed scene. Leave its purpose null to keep it."
    )
    owner_scene_quote: str | None = Field(
        default=None,
        description="The owner's exact request, if they asked to leave people or the product "
        "out of a main or key moment. Name the scene as they did.",
    )
    line_change_reason: str = Field(
        default="",
        description="When a model-written line must replace the owner's exact script, "
        "name the actual unsupported fact or video-model maximum requiring the change. "
        "The owner is told the original line, replacement and this reason. A new checked "
        "owner script replaces the earlier script without this notice.",
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        if self.scene_plan is None and self.overlay is None:
            raise Refused("Give the changed scene with scene_plan or the new overlay.")

        def edit() -> plan_edits.Edited:
            from . import one_agent_changes, one_agent_scenes

            job = Job.with_dropped.select_for_update().get(pk=scene.job_id)
            current = job.scenes.filter(number=self.scene).first()
            if current is None or current.pk != scene.pk:
                raise Refused("The scene changed. Read the current plan and choose its scene.")
            proposed = self.scene_plan
            shot_permissions = (
                product_shot_request.checked(
                    call,
                    proposed.owner_shot_quote,
                    job=job,
                    scene=current.number,
                    photo=proposed.start_photo,
                )
                if proposed is not None
                else 0
            )
            replacement = (
                proposed.for_storage(owner_shot_permissions=shot_permissions)
                if proposed is not None
                else None
            )
            text_only, shop_photo, no_people, no_product = plan_edits.moment_edit_changes(
                job, current, replacement
            )
            owner_allows_moment_change = False
            if text_only or shop_photo or no_people or no_product:
                assert proposed is not None
                if text_only:
                    owner_allows_moment_change = (
                        text_only_refusal(call, proposed.owner_text_only_quote) is None
                    )
                elif shop_photo:
                    owner_allows_moment_change = bool(shot_permissions & ShotPermission.SETTING)
                else:
                    owner_allows_moment_change = (
                        not no_people
                        or owner_face_requests.allows_no_face(
                            call,
                            job,
                            self.owner_scene_quote,
                            key_moment=current.number,
                            scene_count=job.scenes.count(),
                            earlier=current,
                            old_scene_count=job.scenes.count(),
                            no_people_only=True,
                        )
                    ) and (
                        not no_product
                        or _owner_asks_for_scene_change(
                            call, current, self.owner_scene_quote, _NO_PRODUCT
                        )
                    )
                if not owner_allows_moment_change and (
                    refusal := plan_edits.protected_moment_refusal(job, current)
                ):
                    raise Refused(refusal)
            if proposed is not None and proposed.text_only and current.kind != Scene.Kind.TEXT:
                if refusal := text_only_refusal(call, proposed.owner_text_only_quote):
                    raise Refused(refusal)
            record = one_agent_changes.edit_record(call, current, owner_asked=self.owner_asked)
            before = one_agent_scenes.run_inputs(current) if record is not None else {}
            edited = plan_edits.edit_form_scene(
                job,
                self.scene,
                replacement,
                self.overlay,
                line_change_reason=self.line_change_reason,
                person=self.person,
                voice=self.voice,
                through=call.read_up_to,
                owner_allows_moment_change=owner_allows_moment_change,
            )
            if record is not None and edited.changed:
                current.refresh_from_db()
                one_agent_scenes.record_run_edit(record, before, current)
            return edited

        return _run_form_edit(call, scene.job, edit, owner_asked=self.owner_asked)


def _run_form_edit(
    call: ToolCall, job: Job, edit: Callable[[], plan_edits.Edited], *, owner_asked: bool = False
) -> str:
    """Keep a completed form edit and its answer together for checkpoint recovery."""
    try:
        with transaction.atomic():
            changed = edit()
            if changed.changed and owner_asked:
                plan_edits.remember_video_scene_count(job)
            result = (
                _plan_edited(call, job, changed)
                if changed.changed
                else "The plan already is as asked, so nothing changed."
            )
            result += advice(changed.warnings)
            call.result = result
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
            return result
    except plan_edits.CantEdit as cant:
        raise Refused(str(cant)) from None


class OneAgentAddScene(_FreeSceneChanges):
    """Add a scene at the given number. Give the new scene and its purpose in scene_plan."""

    name = "add_scene"
    runs_on_hold = True
    at: int = Field(description="The new scene's number: 1 to one past the last scene.")
    scene_plan: NewFreeScenePlan = Field(description="The whole new scene, with its purpose.")

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or not (
            job.idea
            or job.status in (Job.Status.PLANNED, Job.Status.READY_TO_RENDER)
            or job.scenes.exists()
        ):
            raise Refused("the ad hasn't been planned yet, so there is no plan to change.")
        if self.scene_plan.text_only:
            if refusal := text_only_refusal(call, self.scene_plan.owner_text_only_quote):
                raise Refused(refusal)
        return _run_form_edit(
            call,
            job,
            lambda: plan_edits.add_form_scene(
                job,
                self.at,
                self.scene_plan.for_storage(
                    owner_shot_permissions=product_shot_request.checked(
                        call,
                        self.scene_plan.owner_shot_quote,
                        job=job,
                        scene=self.at,
                        photo=self.scene_plan.start_photo,
                    )
                ),
                self.overlay,
                person=self.person,
                voice=self.voice,
                through=call.read_up_to,
            ),
            owner_asked=self.owner_asked,
        )


class RemoveScene(_OwnerChange):
    """Take a scene out of the plan, the scenes after it moved one earlier. Keep the work
    already made for it outside the ad."""

    name = "remove_scene"
    runs_on_hold = True

    scene: int = Field(description="The number of the scene.")
    owner_scene_quote: str | None = Field(
        default=None,
        description="For removing a main or key moment, quote the owner's exact request "
        "to remove this scene.",
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        return _run_form_edit(
            call,
            scene.job,
            lambda: plan_edits.remove_scene(
                scene,
                owner_allows_moment_change=_owner_asks_for_scene_change(
                    call, scene, self.owner_scene_quote, _REMOVE_SCENE
                ),
            ),
            owner_asked=self.owner_asked,
        )


_ASK_START = (
    r"^(?:please )?(?:(?:could|can|would) you |"
    r"(?:i|we) (?:want|would like) (?:you )?to )?"
)
_ASK_SCENE = r"(?:scene|shot)(?: (?:number )?#?\d+)?"
_ASK_SCOPE = rf"(?: (?:in|from|for) (?:the )?(?:{_ASK_SCENE}|ad (?:number )?#?\d+))*"
_ASK_END = _ASK_SCOPE + r"(?:,? please)?[.!?]?$"
_REMOVE_SCENE = re.compile(
    _ASK_START + r"(?:remove|drop|cut|take out|skip|leave out) (?:the )?"
    rf"(?:{_ASK_SCENE}|main moment|key moment)" + _ASK_END
)
_NO_PRODUCT = re.compile(
    _ASK_START + r"(?:"
    r"(?:(?:show|use) )?no product|"
    r"(?:hide|remove|leave out|take out|don't show|do not show) (?:the )?product|"
    rf"(?:film|shoot|make|keep) (?:the )?{_ASK_SCENE} without (?:the )?product)" + _ASK_END
)
_SCENE_NUMBER = re.compile(r"\b(?:scene|shot) (?:number )?#?(\d+)\b")
_AD_NUMBER = re.compile(r"\bad (?:number )?#?(\d+)\b")


def _owner_asks_for_scene_change(
    call: ToolCall, scene: Scene, quote: str | None, request: re.Pattern[str]
) -> bool:
    if not quote or (latest_owner_message := asked_changes.owner_message_for(call)) is None:
        return False
    words = " ".join(quote.casefold().replace("’", "'").split())
    if not request.match(words):
        return False
    ads = _AD_NUMBER.findall(words)
    scenes = _SCENE_NUMBER.findall(words)
    job = scene.job
    if (ads and ads != [str(job.number)]) or (scenes and scenes != [str(scene.number)]):
        return False
    if "main moment" in words and scene.pk != job.main_moment_id:
        return False
    if "key moment" in words and scene.pk != job.key_moment_id:
        return False
    return any(
        source.step_ad in (None, job.number)
        and source.step_scene in (None, scene.number)
        and (ads or source.step_ad or call.session.jobs.count() == 1)
        and (
            scenes
            or source.step_scene
            or "main moment" in words
            or "key moment" in words
            or job.scenes.count() == 1
        )
        for source in owner_quotes.owner_sentence_sources(
            call.session, quote, through=latest_owner_message.seq, typed_only=True
        )
    )


class ReorderScenes(_OwnerChange):
    """Play the scenes in a new order. Nothing made for them goes stale."""

    name = "reorder_scenes"
    runs_on_hold = True

    order: list[int] = Field(
        description="Every scene's number as it is now, once each, in the order they are to "
        "play, such as [2, 1, 3]."
    )

    def run(self, call: ToolCall) -> str:
        job = _a_planned_job(call, ad=self.ad)
        if job.scenes.exclude(on_screen="").exists():
            return _run_form_edit(call, job, lambda: plan_edits.reorder(job, self.order))
        try:
            edited = plan_edits.reorder(job, self.order)
        except plan_edits.CantEdit as cant:
            raise Refused(str(cant)) from None
        return _plan_edited(call, job, edited)


def _plan_edited(call: ToolCall, job: Job, edited: plan_edits.Edited) -> str:
    """What the producer is told of a plan edit: what changed, what it made stale, what is to
    be checked, and the plan as it stands."""
    said = [
        "Changed the plan: "
        + "; ".join(
            f"scene {number} {_listed(fields)}"
            if fields[0] in ("added", "removed", "moved")
            else f"scene {number}'s {_listed(fields)}"
            for number, fields in edited.changed.items()
        )
        + "."
    ]
    said += edited.stale or ["Nothing made for the ad is stale."]
    if edited.to_check:
        said.append(f"Run the planning checks to review the claims in {_scenes(edited.to_check)}.")
    said.append(
        "Make again what you decide the change needs with the scene tools, then assemble the ad."
    )
    return "\n".join([" ".join(said), _script(job), _overlays(job)]) + whole_ad_reminder(call, job)


class SetReferences(AdTool):
    """Choose a scene's drawing references and watched video moment. Keep owner exclusions
    in exclude and remove a video moment with no_piece. Changes make dependent work stale.
    File an owner's requested change before drawing or filming it."""

    name = "set_references"

    scene: int = Field(description="The number of the scene.")
    pictures: list[ScenePicture] | None = Field(
        default=None,
        description="Library photos to use as drawing references. Empty clears; null keeps them.",
    )
    piece: ScenePiece | None = Field(
        default=None,
        description="A watched moment of a video the owner sent; null keeps its current "
        "moment. The shop's page videos are for watching only and are refused.",
    )
    no_piece: bool = Field(
        default=False, description="True removes the video moment; otherwise piece can replace it."
    )
    exclude: list[int] | None = Field(
        default=None,
        description="The library numbers never sent for this scene, the whole list: it "
        "replaces the scene's. Empty to exclude nothing; null keeps the scene's.",
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_checked_scene(call, self.scene, ad=self.ad)
        if not scene.shows and self.exclude is not None:
            raise Refused(
                f"scene {scene.number} is said to camera: its clip is sent no pictures from "
                "the library."
            )
        _no_clip_being_made(scene, then="set its references then")
        pictures = (
            [ScenePicture.model_validate(picture) for picture in scene.scene_pictures]
            if self.pictures is None
            else self.pictures
        )
        piece = (
            None
            if self.no_piece
            else self.piece
            if self.piece is not None
            else None
            if scene.piece is None
            else ScenePiece.model_validate(scene.piece)
        )
        exclude = list(scene.excluded) if self.exclude is None else self.exclude
        _refuse_unknown_references(scene, pictures, piece, exclude)
        if self.piece is not None:
            refuse_page_video(scene, self.piece)
        hard_list.refuse_part_picture_elsewhere(scene, [picture.number for picture in pictures])
        wanted = {
            "scene_pictures": [picture.model_dump(by_alias=True) for picture in pictures],
            "piece": None if piece is None else piece.model_dump(),
            # A set: the same items in another order are the same list.
            "excluded": sorted(set(exclude)),
        }
        changed = [field for field, value in wanted.items() if getattr(scene, field) != value]
        if changed:
            Scene.objects.filter(pk=scene.pk).update(**wanted)
            for field, value in wanted.items():
                setattr(scene, field, value)
        excluded_words = listed_numbers(sorted(set(exclude))) if exclude else "none"
        told = [
            f"Scene {scene.number}'s owner exclusions are {excluded_words}; "
            + (
                f"Video moment: video {piece.video}, moment {piece.moment}."
                if piece
                else "No video moment."
            )
        ]
        if changed:
            # A clip made for the earlier references is stale now (spec #247 point 9).
            told += filter(None, [stale.after_edit(scene)])
        else:
            told.append("Nothing changed: the scene had these references already.")
        told.append(
            "For a video moment, call film with example library pictures. "
            "For an exact starting picture, remove the video moment first. "
            "Drawing references are used for the picture."
        )
        return " ".join(told)


class SetOneAgentReferences(SetReferences):
    """Choose a scene's drawing references and a watched moment of a video the owner sent;
    the shop's page videos are for watching only. Keep the owner's exclusions in exclude.
    Film a video moment with example library pictures, or remove it
    with no_piece to return to an exact starting picture. Changes make dependent
    work stale. For a change the owner requested, use file_scene_change before drawing or
    filming for it."""


def _refuse_unknown_references(
    scene: Scene, pictures: list[ScenePicture], piece: ScenePiece | None, exclude: list[int]
) -> None:
    """Refuse references the ad doesn't have, or that contradict each other, before anything
    is kept: the planner's own checks of a plan's pictures and moment."""
    job = scene.job
    numbers = [item.number for item in library_of(job)]
    missing = pictures_missing([*(picture.number for picture in pictures), *exclude], numbers) or (
        piece_missing(scene.number, piece, moments_by_video(job))
    )
    if missing is not None:
        raise Refused(missing)
    named = [picture.number for picture in pictures]
    twice = sorted({number for number in named if named.count(number) > 1})
    if twice:
        raise Refused(f"library item {listed_numbers(twice)} is named twice: name each once.")
    originals = {scene_references.original_number(job, number) for number in exclude}
    both = [n for n in named if scene_references.original_number(job, n) in originals]
    if both:
        raise Refused(
            f"library item {listed_numbers(both)} is both a scene picture and excluded "
            "(or a version of one that is): a picture is sent or excluded, not both."
        )


def _references_words(scene: Scene) -> str:
    """The scene's references as they now stand."""
    pictures = ", ".join(
        f"{picture['number']} ({picture['for']})" for picture in scene.scene_pictures
    )
    piece = scene.piece
    return (
        f"Scene {scene.number}'s references: pictures {pictures or 'none'}; video piece "
        + ("none" if piece is None else f"video {piece['video']}, moment {piece['moment']}")
        + "; excluded "
        + (listed_numbers(list(scene.excluded)) if scene.excluded else "nothing")
        + "."
    )


class ReadAd(AdTool):
    """Read a part of the ad in full, as it stands now: one scene, with its plan, each of its
    versions, what each clip was sent (every picture with its tier, every piece of a page
    video, what was left out, the recolours and the prompt); or, with
    no scene, the whole plan and every scene so. The ad as it stands, given to you last on
    every turn, is the short form of it."""

    name = "read_ad"
    # Reads what is kept; spends nothing.
    runs_while_paused = True

    scene: int | None = Field(description="The number of the scene to read, or null for all.")

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or not job.scenes.exists():
            raise Refused("the ad hasn't been planned yet, so there is nothing of it to read.")
        if self.scene is not None:
            scene = job.scenes.filter(number=self.scene).first()
            if scene is None:
                raise Refused(
                    f"the ad has no scene {self.scene}: its scenes are 1 to {job.scenes.count()}."
                )
            text = snapshot.scene_in_full(scene, with_purpose=True)
        else:
            text = snapshot.ad_in_full(job, _the_plan(job), with_purpose=True)
            if job.words_page is not None:
                text += f"\n\nSaved words page HTML:\n{job.words_page['html']}"
        return "\n\n".join(part for part in (snapshot.plan_idea(job), text) if part)


# What the producer calls each kind of step, in what it is told.
STEP_NAMES: dict[str, str] = {
    SceneStep.Kind.STARTING_PICTURE: "starting picture",
    SceneStep.Kind.DRAW_SCENE_PICTURE: "starting picture",
    SceneStep.Kind.END_SCENE_PICTURE: "end picture",
    SceneStep.Kind.LINE_AUDIO: "line's audio",
    SceneStep.Kind.TRANSCRIPT: "transcript",
    SceneStep.Kind.CLIP: "clip",
    SceneStep.Kind.FILM_SCENE: "clip",
}


def _current_audio(scene: Scene) -> ProducedItem:
    """The scene's audio of its line as it stands, in the person's voice as it stands: the
    only audio a transcript or a clip is made from. Refuses, saying why, if it has none."""
    audios = scene.produced.filter(
        kind=ProducedItem.Kind.LINE_AUDIO, step__status=SceneStep.Status.FINISHED
    ).order_by("version")
    if not audios.exists():
        raise Refused(f"scene {scene.number} has no audio yet. Make the line's audio first.")
    for_the_line = audios.filter(step__line=scene.line)
    if not for_the_line.exists():
        raise Refused(
            f"scene {scene.number}'s audio was made for an earlier line, and the line has "
            "changed since. Make the line's audio again first."
        )
    audio = for_the_line.filter(made_from=latest(scene.job, ProducedItem.Kind.VOICE)).last()
    if audio is None:
        raise Refused(
            f"scene {scene.number}'s audio was made in an earlier voice, and the person has "
            "changed since. Make the line's audio again first."
        )
    return audio


def _start_step(
    call: ToolCall,
    scene: Scene,
    kind: SceneStep.Kind,
    *,
    busy: str,
    note: str = "",
    made_from: ProducedItem | None = None,
    picture: ProducedItem | None = None,
    picture_step: SceneStep | None = None,
    owner_note: str = "",
    fix_goal: str = "",
    look_words: str = "",
    enqueue: bool = True,
) -> SceneStep:
    """Start a scene step in the background, from the scene's line, what it shows and its
    B-roll labels as they stand, unless one of its kind is already running for the scene:
    then refuse, saying `busy`. Never while the shop owner's pause holds: the tool was let
    run before it, but a pause pressed since is looked for again here, under the session's
    lock, which the pause takes too, so the step is either refused or there for the pause to
    cancel (spec #247 point 14)."""
    if scene.steps.filter(kind=kind, status=SceneStep.Status.RUNNING).exists():
        raise Refused(busy)
    try:
        with transaction.atomic():
            if Session.objects.select_for_update().get(pk=call.session_id).paused_at:
                raise Refused(loop.PAUSED)
            # A drop since the tool began is looked for again under the same lock.
            ad = Job.with_dropped.get(pk=scene.job_id)
            if ad.dropped_at is not None:
                raise Refused(dropped_ads.refusal(ad))
            if cut.call_is_cut(call):
                raise Refused(cut.not_started(call.session_id))
            step = SceneStep.objects.create(
                scene=scene,
                kind=kind,
                tool_call=call,
                **SceneStep.snapshot(scene),
                plan_at_start=scene.plan_print(),
                note=note,
                made_from=made_from,
                picture=picture,
                picture_step=picture_step,
                owner_note=owner_note,
                fix_goal=fix_goal,
                look_words=look_words,
            )
            # The shop owner's photos go with every later step of their scene (D1).
            if scene.shows:
                step.reference_photos.set(_photos_in_use(scene))
            # Together with the step, so the chat is told once whatever happens to it.
            step_signals.say_started(step)
    except IntegrityError:
        # Another started it since the look above.
        raise Refused(busy) from None
    # Import here because the tasks module loads the Producer at startup.
    if enqueue:
        from .tasks import run_scene_step

        transaction.on_commit(lambda: run_scene_step.delay(step.pk))
    return step


def _the_plan(job: Job) -> str:
    """The plan as the producer is told it: the scenes and why, and what shows the product
    and presents it."""
    colour_photos = (
        photos_for_ad(job).filter(shows_product_colour=True).values_list("position", flat=True)
    )
    return "\n".join(
        [
            f"Planned {job.scenes.count()} scenes.",
            *([f"The ad's look: {job.look}"] if job.look else []),
            _script(job),
            _overlays(job),
            f"The product's name: {product_card.card_of(job).name}",
            f"The product's colour: {job.product_colour}, shown in "
            + (
                f"photos {', '.join(str(number) for number in colour_photos)}."
                if colour_photos
                else "no photo clearly."
            ),
            *(
                [
                    "The person: "
                    + (f"a {job.person_gender}. " if job.person_gender else "")
                    + f"{job.person_looks} Their voice: {job.person_voice}"
                ]
                if job.cast is None
                else []
            ),
        ]
    )


def _script(job: Job) -> str:
    """Each scene's kind, a talking scene's style and product state, its line, and what it
    shows while the voice says it: what the whole-plan rules read of the plan."""
    return "The script:\n" + "\n".join(
        describe_planned_scene(scene)
        if scene.on_screen
        else f"{scene.number}. [{_kind_said(scene)}] {scene.line}"
        + (f" (Shows, while the voice says it: {scene.shows})" if scene.shows else "")
        for scene in job.scenes.all()
    )


def _kind_said(scene: Scene) -> str:
    """Read back the approved picture and sound choices, including older plans."""
    if scene.on_screen:
        sound = {"speaking": "speaking", "voice_over": "voice-over", "music": "music only"}
        return f"{scene.on_screen}, {sound.get(scene.sound, scene.sound)}"
    if scene.kind == Scene.Kind.SILENT:
        return "product shot, music only"
    if is_silent(scene):
        return "silent"
    if scene.kind == Scene.Kind.BROLL:
        return "B-roll"
    return (
        f"talking; style: {scene.talking_style or 'not set'}; "
        f"product: {scene.product_state or 'not set'}"
    )


def _overlays(job: Job) -> str:
    """Each scene's overlay, for the scenes that have one."""
    overlays = [
        f'scene {scene.number} "{scene.overlay}"' for scene in job.scenes.all() if scene.overlay
    ]
    return (
        f"Overlays (code draws these on the finished ad): {', '.join(overlays)}."
        if overlays
        else "Overlays: none."
    )
