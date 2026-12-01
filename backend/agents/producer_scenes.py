"""Plan, change and start work on scenes for the Producer."""

from collections.abc import Callable
from typing import Any, Literal

from django.db import IntegrityError, transaction
from pydantic import Field, StrictInt, field_validator

from chat import waiting_messages
from chat.models import Attachment, Message, Session
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import (
    ad_words,
    assembly,
    notices,
    owner_answers,
    owner_parts,
    plan_edits,
    product_shots,
    scene_references,
    stale,
    work,
)
from jobs.library import library_of
from jobs.models import (
    Job,
    OwnerQuestion,
    ProducedItem,
    Scene,
    SceneStep,
)
from jobs.notices import post_notice
from jobs.plan_form import SavedPerson, ScenePlan
from jobs.plan_rules import ProductState, TalkingStyle
from jobs.planning import (
    NO_FACE_RULE,
    BrollKind,
    Part,
    PersonShown,
    ScenePicture,
    ScenePiece,
    packaging_photo_number,
    pictures_missing,
    piece_missing,
)
from jobs.scene_paths import describe_planned_scene
from jobs.work import (
    LineTooShort,
    latest,
    moments_by_video,
    plan,
    run_checks,
    why_the_checks_passed,
)

from . import (
    hard_list,
    loop,
    snapshot,
    step_signals,
)
from .loop import Refused
from .models import AskedChangeFiling, ToolCall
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
    _with_its_page,
    listed_numbers,
)
from .producer_pictures import _part_drawn


class PlanAd(AdTool):
    """Plan the ad from the product page, its photos and everything said in this chat: the
    scenes and each one's line, the product's colour and the photos that show it, and the
    person who presents it. Choose with the evidence available and report the choices."""

    name = "plan_ad"
    stops_ad_when_filter_blocks = True

    def run(self, call: ToolCall) -> str:
        job = _with_its_page(call, "the ad is planned from it", ad=self.ad)
        if product_shots.is_product_shots(job):
            raise Refused(
                'the ad\'s style is "Product shots": plan it with plan_product_shots, or '
                'choose "person talking" with choose_ad_style first.'
            )
        if job.scenes.exists():
            planned = job.model_calls.filter(
                purpose="plan_ad", outcome=ModelCall.Outcome.SUCCEEDED, decision="plan"
            ).last()
            if planned is None:
                raise Refused("the ad already has a plan. Read it with read_ad.")
            return (
                "The ad was already planned.\n"
                f"{_the_plan(job, planned.reason)}"
                + _tell_plan_choices(job, str((planned.output or {}).get("choices", "")))
            )
        if not job.photos.filter(from_video=None).exists():
            post_notice(
                job,
                notices.NO_PRODUCT_PHOTO,
                "I need a product photo to start the ad. Attach one and I'll make it.",
                Message.Level.INFO,
            )
            raise Refused("the ad has no product photos; the chat asked for one.")
        decision = plan(job)
        if not decision.has_product_photo:
            post_notice(
                job,
                notices.NO_PRODUCT_PHOTO,
                "None of the photos clearly shows the product. "
                "Attach a product photo so I can start.",
                Message.Level.INFO,
            )
            raise Refused("none of the photos clearly shows the product; the chat asked for one.")
        return (
            _the_plan(job, decision.reason)
            + _tell_plan_choices(job, decision.choices)
            + _parts_drawn(job)
            + _plan_not_kept(job, decision.plan_not_kept)
        )


def _plan_not_kept(job: Job, why: str) -> str:
    """What of the shop owner's chosen plan the plan of scenes couldn't keep, recorded for
    the developer and handed to the producer to tell them; "" when it kept it all."""
    why = " ".join(why.split())
    if not why or job.chosen_plan is None:
        return ""
    post_notice(
        job,
        notices.PLAN_NOT_KEPT,
        f"The plan of scenes couldn't keep the plan the owner picked: {why}",
        Message.Level.PROBLEM,
    )
    return f"\nTell the shop owner in one short sentence: {why}"


def _tell_plan_choices(job: Job, choices: str) -> str:
    """Show the planner's choices once, including when a plan call resumes after a stop."""
    chosen = " ".join(choices.split())
    if not chosen:
        return ""
    assert job.session_id is not None
    if not Message.objects.filter(
        session_id=job.session_id, role=Message.Role.NOTICE, text=chosen
    ).exists():
        post_notice(job, notices.REPLY, chosen, Message.Level.INFO)
    return f"\nThe owner was told these choices: {chosen} Do not repeat that notice."


def _parts_drawn(job: Job) -> str:
    """Draw the picture of each part of the product the plan shows that no photo shows, each
    shown to the shop owner (spec #210 point 20), and say what the producer does next."""
    from .execution_boundary import defer_owner_parts

    if defer_owner_parts(job):
        return ""
    said = ""
    tried: list[object] = []
    for scene in job.scenes.filter(owner_part__isnull=False).order_by("number"):
        part = owner_parts.owner_part(scene)
        # One drawn, or tried, for an earlier scene holding the same part is this one's too.
        if part is None or scene.owner_part in tried or owner_parts.picture_is_current(scene):
            continue
        tried.append(scene.owner_part)
        said += "\n" + _part_drawn(scene, part)
    return said


class RunPlanningChecks(AdTool):
    """Check every scene against the page and its clip limit, then shorten toward the
    target length. Remaining fact or line-length failures are yours to fix: rewrite,
    split or remove scenes with the scene tools and run these checks again. Never ask the
    shop owner to referee a failed check or supply a shorter line, except for their own exact
    line too long for one clip, which they choose to split or shorten. If the ad still exceeds
    its target after shortening, it continues longer and code tells the owner its length.
    Set words_page to true to report findings in a saved words page's visible text.
    """

    name = "run_planning_checks"
    stops_ad_when_filter_blocks = True

    words_page: bool = Field(
        default=False, description="Check the saved words page and report its facts as written."
    )

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or not job.scenes.exists():
            raise Refused("the ad hasn't been planned yet, and the checks are run on its script.")
        if self.words_page:
            return _check_words_page(job)
        if product_shots.is_product_shots(job) and not job.scenes.exclude(on_screen="").exists():
            return _overlays_checked(job)
        try:
            problem = run_checks(job)
        except LineTooShort as short:
            post_notice(job, notices.PLANNING_CHECK_HANDED_BACK, str(short), Message.Level.PROBLEM)
            raise Refused(str(short)) from short
        if problem is None:
            return "\n".join(
                [
                    f"The checks passed. {why_the_checks_passed(job)} The ad is ready to render.",
                    _script(job),
                ]
            )
        fix = {
            "line": "Rewrite or remove the claim with the scene tools, using what the page "
            "or the owner states; the owner’s correction wins over the page. "
            "Then run the planning checks again. Do not ask the shop owner.",
            "line_length": "Split the scene or rewrite its line with the scene tools, then run "
            "the planning checks again. The clip limit applies to every scene, including "
            "talking scenes. Do not ask the shop owner.",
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
        }[problem.about]
        text = f"{problem.detail} Why: {problem.reason} {fix}"
        post_notice(
            job,
            notices.PLANNING_CHECK_HANDED_BACK,
            text,
            Message.Level.PROBLEM,
            scene=problem.scene.number if problem.scene else None,
        )
        return "\n".join([text, _script(job)])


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
        job = Job.objects.select_for_update().get(pk=job.pk)
        if job.words_page is None:
            raise Refused("this ad has no words page yet. Call write_words_page first.")
        clips, music = assembly_inputs(job)
        timeline = work.ad_timeline(clips, music, job=job)
        return job, ad_words.text_for(job, timeline)


def _overlays_checked(job: Job) -> str:
    """The planning checks of a product-shots ad: its overlays and end card against the page.
    Its scenes have no spoken line, so no line is fitted to a clip or the target."""
    failed = product_shots.check_overlays(job)
    if failed is None:
        return (
            "The checks passed: every overlay and the end card match the page or what the "
            "shop owner said. Next: create_music, then start every scene together."
        )
    post_notice(job, notices.PLANNING_CHECK_HANDED_BACK, failed, Message.Level.PROBLEM)
    return (
        f"{failed} Plan the ad again with plan_product_shots, the overlay or end card in the "
        "page's or the shop owner's own words (nothing is made yet), then run the planning "
        "checks again. Do not ask the shop owner."
    )


# B-roll pictures belong to the scene agent, including the first make.
NO_STARTING_PICTURE = "scene {scene}'s agent draws its starting picture; call start_scene_agent."


def _refuse_legacy_scene_tool(scene: Scene) -> None:
    """One switch policy for the temporary producer-owned scene tools."""
    raise Refused(
        "Every new clip is made by its scene agent. Call start_scene_agent, "
        "or pass_note for a change."
    )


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


def _hand_the_answer_back(
    call: ToolCall,
    scene: Scene,
    question: OwnerQuestion,
    instruction: str,
    checked_quotes: list[dict[str, Any]],
    *,
    several_ads: bool,
    asked_filing: AskedChangeFiling | None = None,
) -> str | None:
    """Hand back the owner's media reply, or let a note without media use its usual path."""
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=call.session_id)
        replies = locked.messages.filter(
            role=Message.Role.USER,
            created_at__gt=question.asked_at,
            created_at__lte=call.created_at,
        )
        if call.read_up_to is not None:
            replies = replies.filter(seq__lte=call.read_up_to)
        if several_ads:
            replies = replies.filter(
                pk__in=[quote["message_id"] for quote in checked_quotes], pasted_page=False
            )
        written = list(replies.prefetch_related("attachments").order_by("seq"))
        files = [
            file
            for each in written
            for file in each.attachments.all()
            if file.kind in (Attachment.Kind.PICTURE, Attachment.Kind.VIDEO)
            and (not several_ads or file.note_for_id in (None, scene.pk))
        ]
        if not files:
            return None
        waiting_messages.mark_taken(locked, written)
    words = "\n".join(each.text.strip() for each in written if each.text.strip())
    try:
        handed = owner_answers.answer(
            question,
            words=words,
            photos=[each.file for each in files if each.kind == Attachment.Kind.PICTURE],
            videos=[each.file for each in files if each.kind == Attachment.Kind.VIDEO],
            instruction=instruction,
            checked_quotes=checked_quotes,
            handoff_call=call,
            asked_filing=asked_filing,
        )
    except ValueError:
        raise Refused(
            f"the shop owner hasn't answered the scene's question about scene "
            f'{scene.number} yet: "{question.question}" Call pass_note once they answer.'
        ) from None
    except owner_answers.NotWaiting as not_waiting:
        raise Refused(f"the question takes no answer now: {not_waiting}") from None
    if handed.kind == "waiting":
        return "\n".join(handed.said)
    number = scene.number
    return f"Handed the owner's answer to scene {number}'s agent: " + (
        "it starts a new run in the same chat."
        if handed.kind == "new_fix"
        else "the answer reaches its next turn while it keeps working."
        if handed.kind == "running"
        else "the question is closed; no media was sent."
    )


class _OwnerChange(AdTool):
    owner_asked: bool = Field(
        default=False,
        description="True when the owner asked for this change. False for your own re-plan.",
    )


class _SceneFields(_OwnerChange):
    """What a plan edit can give a scene, each null to leave it as it is."""

    scene_plan: ScenePlan | None = Field(
        default=None, description="For a plan written on the plan form, give the whole new scene."
    )
    person: SavedPerson | None = Field(
        default=None,
        description="Choose a saved person if this edit needs one and the ad has none.",
    )
    voice: str | None = Field(
        default=None, description="Choose a voice if this edit needs one and the ad has none."
    )
    kind: Literal["talking", "broll"] | None = Field(
        default=None,
        description=f"Talking on camera, or B-roll. {NO_FACE_RULE} Null keeps it.",
    )
    kind_why: str | None = Field(
        default=None,
        description="For B-roll, why her hands cannot show the line at arm's length. "
        "Null keeps it.",
    )
    line: str | None = Field(
        default=None,
        description="The scene's new line, exactly what the person says. Null keeps it.",
    )
    shows: str | None = Field(
        default=None,
        description="The scene's one product action while its line is said. "
        "Both kinds need an action. Null keeps it.",
    )
    broll_kind: BrollKind | None = Field(
        default=None,
        description='For a scene that shows the product: "does a job", "shows the problem" '
        'or "showcase". Null keeps it.',
    )
    person_shown: PersonShown | None = Field(
        default=None,
        description='For a scene that shows the product: "has face" when the presenter\'s '
        'face is in it, "no face" when it isn\'t. Null keeps it.',
    )
    usage: str | None = Field(
        default=None,
        description="For a scene that shows the product: how the product is used in it, from "
        "the page; an empty string when it isn't used. Null keeps it.",
    )
    result: str | None = Field(
        default=None,
        description='For a "does a job" scene: the result you can see at its end; an empty '
        "string for the other kinds. Null keeps it.",
    )
    part: Part | None = Field(
        default=None, description="The part of the script the scene plays. Null keeps it."
    )
    overlay: str | None = Field(
        default=None,
        description="Code draws these words on the finished ad, along the top; an empty string "
        "for none. Null keeps it.",
    )
    talking_style: TalkingStyle | None = Field(
        default=None,
        description="For a talking scene, how the presenter is filmed. Null keeps it.",
    )
    product_state: ProductState | None = Field(
        default=None,
        description="For a talking scene, where the product is. Null keeps it.",
    )
    shows_to_lens: bool | None = Field(
        default=None,
        description="Whether the scene's action only shows the product to the lens. Null keeps it.",
    )
    packaging_photo: StrictInt | None = Field(
        default=None,
        description="The library number of the photo that shows the packaging, for a box "
        "state. Null keeps it.",
    )

    @field_validator("packaging_photo")
    @classmethod
    def _a_library_number(cls, number: int | None) -> int | None:
        return packaging_photo_number(number)

    def _fields(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in plan_edits.EDITABLE}

    def _refuse_mixed_fields(self) -> None:
        if any(value is not None for key, value in self._fields().items() if key != "overlay"):
            raise Refused(
                "for the plan form, give the new scene in scene_plan and leave the old fields null."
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


class EditScene(_SceneFields):
    """Change a scene on the plan form with scene_plan. Give every choice in the replacement.
    The tool returns all plan problems, or says what changed and which work is out of date.
    Run the fact checks again when the tool asks. For a legacy plan, use the individual fields."""

    name = "edit_scene"

    scene: int = Field(description="The number of the scene.")
    line_change_reason: str = Field(
        default="",
        description="When a model-written line must replace the owner's exact script, "
        "name the actual unsupported fact or video-model maximum requiring the change. "
        "The owner is told the original line, replacement and this reason. A new checked "
        "owner script replaces the earlier script without this notice.",
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        if scene.on_screen:
            self._refuse_mixed_fields()
            if self.scene_plan is None and self.overlay is None:
                raise Refused("give the whole changed scene with scene_plan.")
            return _run_form_edit(
                call,
                scene.job,
                lambda: plan_edits.edit_form_scene(
                    scene.job,
                    self.scene,
                    self.scene_plan,
                    self.overlay,
                    line_change_reason=self.line_change_reason,
                    person=self.person,
                    voice=self.voice,
                ),
            )
        if self.scene_plan is not None or self.person is not None or self.voice is not None:
            raise Refused("this ad has a legacy plan. Edit its scene using the individual fields.")
        fields = self._fields()
        if product_shots.is_silent(scene):
            if scene.sound != "voice_over" or self.line is None:
                return _edit_silent_scene(scene, fields)
            editable = {*product_shots.SILENT_EDITABLE, "line"}
            if any(value is not None and field not in editable for field, value in fields.items()):
                raise Refused("a product voice-over edit can change its line, overlay or action.")
        try:
            edited = plan_edits.edit_scene(
                scene,
                fields,
                owner_asked=self.owner_asked,
                line_change_reason=self.line_change_reason,
            )
        except plan_edits.CantEdit as cant:
            raise Refused(str(cant)) from None
        if not edited.changed:
            return f"Scene {scene.number} already is as asked, so nothing was changed."
        return _plan_edited(scene.job, edited)


def _edit_silent_scene(scene: Scene, fields: dict[str, Any]) -> str:
    """edit_scene on a silent scene: only its overlay and what it shows change."""
    changes = {field: value for field, value in fields.items() if value is not None}
    others = sorted(set(changes) - set(product_shots.SILENT_EDITABLE))
    if others:
        raise Refused(
            f"a silent scene's overlay and what it shows can change, not its {', '.join(others)}. "
            "For anything else, plan the ad again with plan_product_shots."
        )
    try:
        changed = product_shots.edit_silent_scene(scene, changes)
    except plan_edits.CantEdit as cant:
        raise Refused(str(cant)) from None
    if not changed:
        return f"Scene {scene.number} already is as asked, so nothing was changed."
    refilm = (
        " Its starting picture and clip are out of date: once the checks pass, send its agent "
        "the change with pass_note."
        if "shows" in changed
        else " The overlay is drawn when the ad is put together, so nothing is filmed again."
    )
    return (
        f"Scene {scene.number}'s {' and '.join(changed)} changed. Run the planning checks "
        f"before making anything.{refilm}"
    )


def _run_form_edit(call: ToolCall, job: Job, edit: Callable[[], plan_edits.Edited]) -> str:
    """Keep a completed form edit and its answer together for checkpoint recovery."""
    try:
        with transaction.atomic():
            changed = edit()
            result = (
                _plan_edited(job, changed)
                if changed.changed
                else "The plan already is as asked, so nothing changed."
            )
            call.result = result
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
            return result
    except plan_edits.CantEdit as cant:
        raise Refused(str(cant)) from None


class AddScene(_SceneFields):
    """Add a scene to the plan at the number you give, the scenes from there on moved one
    later. Use scene_plan for the plan form and the individual fields for a legacy plan.
    Run the fact checks on the new scene before making its steps."""

    name = "add_scene"

    at: int = Field(description="The new scene's number: 1 to one past the last scene.")

    def run(self, call: ToolCall) -> str:
        job = _a_planned_job(call, ad=self.ad)
        if job.scenes.exclude(on_screen="").exists():
            self._refuse_mixed_fields()
            if (new := self.scene_plan) is None:
                raise Refused("give the whole new scene with scene_plan.")
            return _run_form_edit(
                call,
                job,
                lambda: plan_edits.add_form_scene(
                    job, self.at, new, self.overlay, person=self.person, voice=self.voice
                ),
            )
        if self.scene_plan is not None or self.person is not None or self.voice is not None:
            raise Refused("this ad has a legacy plan. Add its scene using the individual fields.")
        if product_shots.is_product_shots(job):
            raise Refused(
                "a product-shots ad gets a new scene by planning it again with plan_product_shots."
            )
        if not self.line:
            raise Refused("a new scene needs its line: what the person says in it.")
        try:
            edited = plan_edits.add_scene(
                job, self.at, self._fields(), owner_asked=self.owner_asked
            )
        except plan_edits.CantEdit as cant:
            raise Refused(str(cant)) from None
        return _plan_edited(job, edited)


class RemoveScene(_OwnerChange):
    """Take a scene out of the plan, the scenes after it moved one earlier. Keep the work
    already made for it outside the ad."""

    name = "remove_scene"

    scene: int = Field(description="The number of the scene.")

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        if scene.on_screen:
            return _run_form_edit(call, scene.job, lambda: plan_edits.remove_scene(scene))
        try:
            edited = plan_edits.remove_scene(scene, owner_asked=self.owner_asked)
        except plan_edits.CantEdit as cant:
            raise Refused(str(cant)) from None
        return _plan_edited(scene.job, edited)


class ReorderScenes(_OwnerChange):
    """Play the scenes in a new order. Nothing made for them goes stale."""

    name = "reorder_scenes"

    order: list[int] = Field(
        description="Every scene's number as it is now, once each, in the order they are to "
        "play, such as [2, 1, 3]."
    )

    def run(self, call: ToolCall) -> str:
        job = _a_planned_job(call, ad=self.ad)
        if job.scenes.exclude(on_screen="").exists():
            return _run_form_edit(call, job, lambda: plan_edits.reorder(job, self.order))
        try:
            edited = plan_edits.reorder(job, self.order, owner_asked=self.owner_asked)
        except plan_edits.CantEdit as cant:
            raise Refused(str(cant)) from None
        return _plan_edited(job, edited)


def _plan_edited(job: Job, edited: plan_edits.Edited) -> str:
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
    said += edited.also
    said += edited.stale or ["Nothing made for the ad is stale."]
    if edited.to_check:
        said.append(
            f"The planning checks haven't checked {_scenes(edited.to_check)} against the page: "
            "run them before making anything for it."
        )
    said.append(
        "Make again what you decide the change needs with the scene tools, then assemble the ad."
    )
    return "\n".join([" ".join(said), _script(job), _overlays(job)])


class SetReferences(AdTool):
    """Choose a watched video moment for any scene, talking or B-roll, or remove it with
    no_piece. The scene agent chooses its photos: leave pictures null. Keep owner
    exclusions in exclude for scenes that show the product. Changes make dependent work
    stale; pass_note gives the agent the owner's checked direction and it looks at the
    moment before filming."""

    name = "set_references"

    scene: int = Field(description="The number of the scene.")
    pictures: list[ScenePicture] | None = Field(
        default=None,
        description="Leave null: the scene agent chooses its photos.",
    )
    piece: ScenePiece | None = Field(
        default=None,
        description="The watched page-video moment for the scene; null keeps its current moment.",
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
        if self.pictures is not None:
            raise Refused(
                "the scene agent picks its photos; pass_note gives it the owner's direction. "
                "set_references keeps owner exclusions and the scene's video moment."
            )
        _no_clip_being_made(scene, then="set its exclusions then")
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
        _refuse_unknown_references(scene, [], piece, exclude)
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
            "its scene agent chooses every other photo. "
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
            "The video model receives only the scene's starting picture"
            + (" as Image 1 plus the chosen video piece." if piece else ".")
            + " The scene agent chooses photos for drawing that picture; those photos "
            "are not sent to the video model."
        )
        return " ".join(told)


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
            return snapshot.scene_in_full(scene)
        planned = job.model_calls.filter(
            purpose="plan_ad", outcome=ModelCall.Outcome.SUCCEEDED, decision="plan"
        ).last()
        text = snapshot.ad_in_full(job, _the_plan(job, planned.reason if planned else ""))
        if job.words_page is not None:
            text += f"\n\nSaved words page HTML:\n{job.words_page['html']}"
        return text


# What the producer calls each kind of step, in what it is told.
STEP_NAMES = {
    SceneStep.Kind.SCENE_AGENT: "scene agent",
    SceneStep.Kind.STARTING_PICTURE: "starting picture",
    SceneStep.Kind.LINE_AUDIO: "line's audio",
    SceneStep.Kind.TRANSCRIPT: "transcript",
    SceneStep.Kind.CLIP: "clip",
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
) -> None:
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
            step = SceneStep.objects.create(
                scene=scene,
                kind=kind,
                tool_call=call,
                **SceneStep.snapshot(scene),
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
    from .tasks import run_scene_step

    transaction.on_commit(lambda: run_scene_step.delay(step.pk))


def _the_plan(job: Job, reason: str) -> str:
    """The plan as the producer is told it: the scenes and why, and what shows the product
    and presents it."""
    colour_photos = job.photos.filter(shows_product_colour=True).values_list("position", flat=True)
    return "\n".join(
        [
            f"Planned {job.scenes.count()} scenes. {reason}",
            _script(job),
            _overlays(job),
            f"The product's name, said to camera: {job.product_name}",
            f"The product's colour: {job.product_colour}, shown in "
            + (
                f"photos {', '.join(str(number) for number in colour_photos)}."
                if colour_photos
                else "no photo clearly."
            )
            # A job planned before the plan said the size or the gender has neither.
            + (f" Its size: {job.product_size}." if job.product_size else ""),
            "The person: "
            + (f"a {job.person_gender}. " if job.person_gender else "")
            + f"{job.person_looks} Their voice: {job.person_voice}",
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
    """A scene's kind, and a talking scene's style and product state, said as not set on a
    scene planned before they were given."""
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
