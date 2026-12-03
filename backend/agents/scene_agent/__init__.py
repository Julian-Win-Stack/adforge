"""A checkpointed scene conversation, with a separate money window for each run."""

from contextlib import nullcontext
from dataclasses import replace
from functools import cache
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import ValidationError, create_model

from agents import asked_changes, loop
from agents.models import ToolCall
from agents.owner_quotes import check_session_quotes
from chat import messages
from chat.models import Message
from gateway.gateway import charged_to
from gateway.models import ModelCall
from gateway.types import Happened, Said, Shown, ToolSpec, ToolUse, step_line_text
from jobs import cut_and_send, notices, owner_checks, owner_parts, page, product_card, work
from jobs.models import AgentFix, Job, ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.pace import h3_clip_seconds
from jobs.presenter_words import presenter_words
from jobs.scene_paths import can_redraw_shop_model, is_silent

from . import history, lifecycle, media
from .change_scene import SNAPSHOT, ChangeScene
from .close_frame import ShowCloseFrame
from .draw_starting_picture import (
    SHOP_MODEL_FALLBACK,
    SHOP_MODEL_REDRAW,
    DrawStartingPicture,
    current_picture,
    refused_shop_models,
)
from .edit_starting_picture import EditStartingPicture
from .film import Film
from .give_up import GiveUp
from .hand_back import HANDED_BACK, HandBack
from .instructions import INSTRUCTIONS, instructions_for
from .keep_clip import KeepClip, keep_latest, kept_before, kept_note, restore_earlier
from .look_at_library import LookAtLibrary
from .look_at_try import LookAtTry
from .make_end_picture import MakeEndPicture
from .silent import (
    REAL_PHOTO,
    DrawSilentPicture,
    FilmSilent,
    UseRealPhoto,
    clip_seconds,
    scene_facts,
    starts_on,
)
from .still_shot import PULL_BACK, PUSH_IN, normalize_direction

PENDING_NOTE_DELIVERED = SceneAgentRun.PENDING_DELIVERED
AGENT = "scene_agent"
PURPOSE = "scene_agent"
TOOLS: list[type[loop.Tool]] = [
    LookAtLibrary,
    LookAtTry,
    ChangeScene,
    DrawStartingPicture,
    EditStartingPicture,
    MakeEndPicture,
    Film,
    KeepClip,
    GiveUp,
    HandBack,
]
# A silent scene's agent (a product-shots ad's scene, #770) has its own tools.
SILENT_TOOLS: list[type[loop.Tool]] = [
    LookAtLibrary,
    LookAtTry,
    UseRealPhoto,
    DrawSilentPicture,
    ShowCloseFrame,
    MakeEndPicture,
    FilmSilent,
    KeepClip,
    GiveUp,
]
_SILENT_RUN_TOOLS = {
    UseRealPhoto.name,
    DrawSilentPicture.name,
    ShowCloseFrame.name,
    FilmSilent.name,
}
_SILENT_RECEIPTS = {
    UseRealPhoto.name: ("extend_real_photo",),
    DrawSilentPicture.name: ("draw_scene_picture",),
    FilmSilent.name: ("make_broll_clip", "collect_broll_clip"),
}
AGENT_SPEC = loop.Agent(
    name=AGENT,
    purpose=PURPOSE,
    instructions=INSTRUCTIONS,
    tools=[*TOOLS, UseRealPhoto, DrawSilentPicture, ShowCloseFrame, FilmSilent],
)


def _tools_for(scene: Scene) -> list[type[loop.Tool]]:
    if not is_silent(scene):
        return TOOLS
    if not scene.on_screen:
        return SILENT_TOOLS
    picture = UseRealPhoto if starts_on(scene) == REAL_PHOTO else DrawSilentPicture
    return [
        LookAtLibrary,
        LookAtTry,
        picture,
        ShowCloseFrame,
        MakeEndPicture,
        FilmSilent,
        KeepClip,
        GiveUp,
    ]


@cache
def _tool_spec(tool: type[loop.Tool]) -> ToolSpec:
    """Offer a step line alongside the arguments the tool needs to do its work."""
    spec = tool.spec()
    arguments = create_model(tool.__name__, __base__=spec.arguments, step_line=(str | None, None))
    return replace(spec, arguments=arguments)


def _call_fields(arguments: dict[str, Any], *, tool: str) -> dict[str, Any]:
    """Keep the full line on the checkpoint, apart from the tool's arguments and history."""
    tool_arguments = arguments.copy()
    line = step_line_text(tool_arguments.pop("step_line", None))
    # Record an invalid choice when a new call omits it. A saved call from before this
    # contract has no key, and can still settle after a restart.
    if tool == UseRealPhoto.name:
        tool_arguments.setdefault("method", None)
    elif tool == KeepClip.name:
        tool_arguments.setdefault("clean_seconds", [])
    elif tool == GiveUp.name:
        tool_arguments.setdefault("alternative", "")
    return {"arguments": tool_arguments, "why": line or ""}


def current_run(fixing: AgentFix) -> SceneAgentRun:
    return fixing.scene_runs.latest("created_at", "pk")


def started(step: SceneStep) -> AgentFix:
    with transaction.atomic():
        fixing, _ = AgentFix.objects.get_or_create(
            step=step,
            defaults={
                "is_scene_agent": True,
                "door": AgentFix.Door.OWNER,
                "goal": step.note,
                "first_clip": kept_before(step),
                "scene_before": {field: getattr(step.scene, field) for field in SNAPSHOT},
            },
        )
        SceneAgentRun.objects.get_or_create(
            agent_fix=fixing,
            number=1,
            defaults={
                "instruction": step.note,
                "scene_before": fixing.scene_before,
                "quotes": [
                    {"text": quote.text, "message_id": quote.message.pk}
                    for quote in check_session_quotes(
                        step.tool_call.session,
                        step.tool_call.arguments.get("quotes", []),
                        through=step.tool_call.read_up_to,
                    )
                ],
            },
        )
        return fixing


def finish(
    fixing: AgentFix,
    reason: str,
    *,
    expected: SceneAgentRun | None = None,
    retain_latest: bool = True,
    finding: str = "",
) -> bool:
    with transaction.atomic():
        Job.objects.select_for_update().get(pk=fixing.step.scene.job_id)
        run = current_run(fixing)
        if run.finished_at is not None or (expected is not None and expected.pk != run.pk):
            return False
        if retain_latest and keep_latest(fixing, run, reason, finding=finding):
            return True
        kept = abandon_run(fixing, run, reason)
        number = fixing.step.scene.number
        if run.asked_filing_id is not None:
            reported = f"Scene {number}'s remake ended."
            if kept:
                reported += " Its earlier clip stays in the ad."
        else:
            kept_words = (
                "Its last clip stays in the ad. Any try can be picked on its card."
                if kept
                else "The scene is still in the plan."
            )
            reported = f"Scene {number} couldn't be filmed as planned. {kept_words}"
        notices.post_notice(
            fixing.step.scene.job,
            notices.SCENE_AGENT_GAVE_UP,
            reported,
            Message.Level.INFO,
            step=messages.StepSignal(
                number,
                Message.StepKind.CLIP,
                Message.StepState.MADE if kept else Message.StepState.NOT_MADE,
            ),
        )
        return True


def abandon_run(
    fixing: AgentFix, run: SceneAgentRun, reason: str, *, fallback_clip: ProducedItem | None = None
) -> bool:
    """Close a run without a new choice while the caller holds the ad lock."""
    fixing.gave_up = reason
    fixing.finished_at = timezone.now()
    fixing.save(update_fields=["gave_up", "finished_at"])
    scene = Scene.objects.get(pk=fixing.step.scene_id)
    run.reason = reason
    run.finished_at = fixing.finished_at
    run.save(update_fields=["reason", "finished_at"])
    kept = restore_earlier(fixing, run, scene, fallback_clip=fallback_clip)
    if not kept:
        _leave_planned(scene)
    return kept


def checkpoint_ending(call: ToolCall, run: SceneAgentRun, result: str) -> str:
    """Commit the answer with the scene decision so a worker can replay it as made."""
    call.result = result
    call.scene_run = run
    call.answer = "made"
    call.save(update_fields=["result", "answer", "scene_run"])
    return result


def _conversation(
    fixing: AgentFix, run: SceneAgentRun, *, ensure_card: bool = True
) -> list[Happened]:
    step = fixing.step
    scene = step.scene
    scene.refresh_from_db()
    job = scene.job
    if ensure_card:
        product_card.ensure(job)
    scenes = list(job.scenes.order_by("number"))
    silent = is_silent(scene)
    if silent and not scene.on_screen:
        return _silent_conversation(fixing, scenes, run)
    clip_length: float | None = None
    clip_length_problem = ""
    if silent:
        clip_length = clip_seconds(scene)
    elif scene.sound == "music" and scene.seconds is not None:
        clip_length = scene.seconds
    else:
        try:
            clip_length = h3_clip_seconds(len(scene.line.split()))
        except ValueError as error:
            clip_length_problem = str(error)
    plan = "\n".join(
        scene_facts(each) if each.on_screen and is_silent(each) else media._scene_facts(each)
        for each in scenes
    )
    intro = "\n\n".join(
        [
            f"The ad is for this product page: {job.product.product_url}",
            f"You own scene {scene.number}.",
            *([product] if (product := media.the_product(job)) else []),
            media._library_words(job),
            f"The whole plan:\n{plan}",
            f"Clip length: {clip_length:g} s. Describe the action without clock times."
            if clip_length is not None
            else f"Clip length unavailable. {clip_length_problem}",
            f"The page's words:\n{page.for_model(job.product.page_text)}",
            *(
                [
                    "Draw the product in the page video's colour: "
                    f"{cut_and_send.planned_colour(scene)}."
                ]
                if scene.piece is not None
                else []
            ),
        ]
    )
    happened: list[Happened] = [Said(by="user", text=intro)]
    drawn, shared = work.scene_place(scene, scene.person_shown) if not silent else ("", None)
    shared_label = "Shared person and room" if drawn == "person_in_room" else "Shared room alone"
    if shared is None and scene.saved_person_in_shot:
        shared = work.latest(job, ProducedItem.Kind.PORTRAIT)
        shared_label = "Saved person"
    if shared is not None:
        happened.append(
            ToolUse(
                call_id="shared-picture",
                tool="shared_picture",
                arguments={},
                result=shared_label,
                pictures=[Shown(label=shared_label, key=shared.file)],
            )
        )
    how_to = media.how_to_shown(scene)
    if how_to is not None:
        happened.append(how_to)
    happened.extend(_runs_so_far(scene, run))
    # Trim tool pictures while preserving the shared and how-to pictures at the beginning.
    at_start = 1 + (shared is not None) + (how_to is not None)
    shared_part = happened[:at_start]
    how_to_count = len(how_to.pictures) if how_to is not None else 0
    return [
        *shared_part,
        *media._fit(
            happened[len(shared_part) :],
            reserved=(1 if shared is not None else 0) + how_to_count,
            library_reserved=how_to_count,
        ),
    ]


def _runs_so_far(scene: Scene, current: SceneAgentRun) -> list[Happened]:
    """Every run of the scene's agent so far, in order: each run's instruction, the owner's
    checked words and photos, and every tool call the agent made in it."""
    happened: list[Happened] = []
    # Each record is a window on this same scene conversation, rebuilt from checkpoints.
    records = AgentFix.objects.filter(step__scene=scene, is_scene_agent=True).order_by(
        "created_at", "pk"
    )
    for record in records:
        windows = list(record.scene_runs.exclude(reason=PENDING_NOTE_DELIVERED).order_by("number"))

        def add_window(window: SceneAgentRun) -> None:
            instruction = f"Producer's instruction: {window.instruction}"
            if window.pk == current.pk and scene.job.look:
                instruction += f"\nThe ad's look: {scene.job.look}"
            happened.append(Said(by="user", text=instruction))
            owner_check = owner_checks.context_for(scene, window.quotes)
            if owner_check:
                happened.append(Said(by="user", text=owner_check))
            if window.quotes:
                happened.append(
                    Said(
                        by="user",
                        text="Owner's words (checked word for word):\n"
                        + "\n".join(quote["text"] for quote in window.quotes),
                    )
                )
            from agents.note_photos import photos_handed_with

            photos = photos_handed_with(window)
            if photos:
                happened.append(
                    Said(
                        by="user",
                        text="From the app, photos handed with this scene's note:\n"
                        + "\n".join(
                            f"Owner photo {number}, sent with this scene's note: "
                            f"library item {item.number}."
                            for number, item in photos
                        ),
                    )
                )

        said: list[dict[str, Any]] = list(record.said)
        calls = lifecycle._calls(record).filter(finished_at__isnull=False)
        for number, call in enumerate(calls):
            while windows and windows[0].created_at <= call.created_at:
                add_window(windows.pop(0))
            happened.extend(media._said(said, number))
            happened.append(
                ToolUse(
                    call_id=call.call_id,
                    tool=call.tool,
                    arguments=history.tool_arguments(call.tool, call.arguments),
                    result=history.tool_result(call.tool, call.result),
                    pictures=[Shown(**picture) for picture in call.pictures],
                )
            )
        happened.extend(media._said(said, None))
        for window in windows:
            add_window(window)
    return happened


def _silent_conversation(
    fixing: AgentFix, scenes: list[Scene], run: SceneAgentRun
) -> list[Happened]:
    """A silent scene's conversation: the page, saved scenes and every run so far."""
    scene = fixing.step.scene
    job = scene.job
    intro = "\n\n".join(
        [
            f"The ad is for this product page: {job.product.product_url}",
            f"You own scene {scene.number}.",
            *([product] if (product := media.the_product(job)) else []),
            media._library_words(job),
            "The whole plan:\n" + "\n".join(scene_facts(each) for each in scenes),
            f"The page's words:\n{page.for_model(job.product.page_text)}",
        ]
    )
    return [
        Said(by="user", text=intro),
        *media._fit(_runs_so_far(scene, run), reserved=0, library_reserved=0),
    ]


def _settle_checkpoint(fixing: AgentFix, call: ToolCall, *, recovering: bool = False) -> None:
    """Recover paid work in flight; a paused scene starts no untouched checkpoint."""
    if (
        call.tool in {KeepClip.name, GiveUp.name, HandBack.name}
        and call.answer == "made"
        and call.result
    ):
        loop.settle(AGENT_SPEC, call, counted=False, restarted=True)
        return
    recovering_paid = recovering and call.model_calls.exists()
    if recovering_paid and _has_silent_receipt(fixing, call):
        loop.settle(AGENT_SPEC, call, counted=False, restarted=True)
        return
    if (
        recovering
        and call.scene_run_id is not None
        and call.scene_run_id != current_run(fixing).pk
        and not recovering_paid
        and not fixing.tries.filter(tool_call=call).exists()
    ):
        loop._refuse_unrun(call, "a new note arrived before this checkpoint started.")
        return
    if not recovering_paid:
        lifecycle._parked_by_the_pause(fixing)
    if lifecycle._ended(fixing):
        if fixing.paused_at:
            reason = loop.PAUSED
        elif call.tool in {Film.name, FilmSilent.name} and lifecycle.clips_used_up(
            current_run(fixing)
        ):
            reason = lifecycle.CLIP_LIMIT_REACHED
        else:
            reason = "the run ended."
        loop._refuse_unrun(call, reason)
    else:
        if (
            call.tool
            in {
                DrawStartingPicture.name,
                EditStartingPicture.name,
                MakeEndPicture.name,
                Film.name,
            }
            and not (call.tool == MakeEndPicture.name and is_silent(fixing.step.scene))
            and not _uses_shop_setting(fixing, call)
        ):
            step = fixing.step
            try:
                with charged_to(call) if call.scene_run_id is not None else nullcontext():
                    work.person_and_room(step, work.person_shown_in(step.scene))
            except work.PlaceNotDrawn as error:
                work.say_the_place_wasnt_drawn(step, error)
                raise
        loop.settle(AGENT_SPEC, call, counted=False)


def _uses_shop_setting(fixing: AgentFix, call: ToolCall) -> bool:
    """Only a shop model redraw or its faceless substitute supplies its own setting."""
    scene = fixing.step.scene
    if not can_redraw_shop_model(scene):
        return False
    if call.tool in {DrawStartingPicture.name, EditStartingPicture.name}:
        form = DrawStartingPicture if call.tool == DrawStartingPicture.name else EditStartingPicture
        try:
            picks = form.model_validate(call.arguments).picks
        except ValidationError:
            return False
        if any(pick.whole_shop_model for pick in picks):
            return True
        if call.tool == DrawStartingPicture.name:
            return bool(refused_shop_models(current_run(fixing)))

    if call.tool == Film.name:
        reserved = fixing.tries.filter(tool_call=call).select_related("picture").first()
        if reserved is not None:
            picture = reserved.picture
        else:
            try:
                requested = Film.model_validate(call.arguments).picture
            except ValidationError:
                return False
            picture = (
                scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE, pk=requested).first()
                if requested is not None
                else current_picture(call)
            )
    else:
        picture = current_picture(call)
    sent = (picture.sent or {}) if picture is not None else {}
    return bool(sent.get(SHOP_MODEL_REDRAW) or sent.get(SHOP_MODEL_FALLBACK))


def _has_silent_receipt(fixing: AgentFix, call: ToolCall) -> bool:
    paid = call.model_calls.filter(outcome=ModelCall.Outcome.SUCCEEDED)
    if call.tool == MakeEndPicture.name:
        edits = paid.filter(purpose=MakeEndPicture.name)
        if not is_silent(fixing.step.scene):
            edits = edits.filter(handoff__details__silent_starting_picture__isnull=False)
        return edits.exists()
    return paid.filter(purpose__in=_SILENT_RECEIPTS.get(call.tool, ())).exists()


def run(step: SceneStep) -> ProducedItem | None:
    fixing = started(step)
    if step.scene.owner_part and not owner_parts.picture_is_current(step.scene):
        window = current_run(fixing)
        try:
            with (
                charged_to(lifecycle._turns(fixing, window))
                if window.asked_filing_id is not None
                else nullcontext()
            ):
                owner_parts.draw_part_picture(step.scene)
        except owner_parts.PartPictureFailed as failed:
            finish(fixing, str(failed))
            fixing.refresh_from_db()
            return fixing.kept
    pending = list(lifecycle._calls(fixing).filter(finished_at__isnull=True))
    if loop.paused(step.tool_call.session) and not any(
        call.model_calls.exists() for call in pending
    ):
        lifecycle._parked_by_the_pause(fixing)
        for call in pending:
            _settle_checkpoint(fixing, call)
        return fixing.kept
    for call in pending:
        _settle_checkpoint(fixing, call, recovering=True)
    from jobs import owner_answers

    owner_answers.take_the_answer(step)
    fixing.refresh_from_db()
    while not lifecycle._ended(fixing):
        owner_answers.take_the_answer(step)
        fixing.refresh_from_db()
        if loop.paused(step.tool_call.session):
            lifecycle._parked_by_the_pause(fixing)
            break
        window = current_run(fixing)
        turns = lifecycle._turns(fixing, window)
        paid = lifecycle._paid_turns(window, turns)
        # change_scene saves its own copy: the rules follow the scene's current kind and place.
        step.scene.refresh_from_db()
        tools = [
            presenter_words(step.scene.job.person_gender).tool(_tool_spec(tool))
            for tool in _tools_for(step.scene)
        ]
        if paid.count() >= settings.MAX_TOOL_CALLS_PER_MESSAGE:
            last = paid.last()
            turn = (
                loop.replay_paid_turn(
                    step.tool_call.session,
                    last,
                    _conversation(fixing, window, ensure_card=False),
                    tools,
                )
                if last is not None
                else None
            )
            if turn is None:
                finish(fixing, "The scene agent reached its work limit.", expected=window)
                continue
        else:
            still_shot = step.scene.kind == Scene.Kind.BROLL and _filming_as_still_shot(
                fixing, window
            )
            with charged_to(turns):
                turn = loop.take_a_turn(
                    session=step.tool_call.session,
                    job=step.scene.job,
                    purpose=PURPOSE,
                    instructions=instructions_for(
                        step.scene,
                        still_shot=still_shot,
                        owner_remake=lifecycle.owner_asked(window),
                    ),
                    conversation=_conversation(fixing, window),
                    tools=tools,
                    since=fixing.created_at,
                    done=f"scene {step.scene.number}'s agent carried on",
                )
        with transaction.atomic():
            if turn.says or not turn.calls:
                fixing.said = [
                    *fixing.said,
                    {
                        "at": lifecycle._calls(fixing).count(),
                        "text": turn.says,
                        "no_call": not turn.calls,
                    },
                ]
                fixing.save(update_fields=["said"])
            calls = [
                ToolCall.objects.create(
                    session=step.tool_call.session,
                    job=step.scene.job,
                    agent=AGENT,
                    agent_fix=fixing,
                    scene_run=window
                    if window.asked_filing_id is not None
                    or asked.tool in _SILENT_RUN_TOOLS
                    or (asked.tool == MakeEndPicture.name and is_silent(step.scene))
                    else None,
                    tool=asked.tool,
                    call_id=asked.call_id,
                    **_call_fields(asked.arguments, tool=asked.tool),
                )
                for asked in turn.calls
            ]
        for call in calls:
            fixing.refresh_from_db()
            if current_run(fixing).pk != window.pk:
                loop._refuse_unrun(
                    call, "a new note arrived; read it before choosing your next tool."
                )
            else:
                _settle_checkpoint(fixing, call)
        if not calls:
            finish(fixing, turn.says.strip() or "The scene agent stopped.", expected=window)
    fixing.refresh_from_db()
    return fixing.passed or fixing.kept


def _filming_as_still_shot(fixing: AgentFix, window: SceneAgentRun) -> bool:
    """A legacy B-roll plan leaves a worn showcase and a product-alone shot ambiguous."""
    # A submitted try records both the filming choice and the actual scene as filmed.
    # A refusal or a preview of a change leaves that evidence in place.
    last = (
        fixing.tries.filter(tool_call__tool=Film.name, sent__scene_run=window.pk)
        .select_related("tool_call")
        .order_by("number")
        .last()
    )
    return (
        last is not None
        and normalize_direction(last.tool_call.arguments.get("still_shot")) in (PULL_BACK, PUSH_IN)
        and last.scene_row == lifecycle._row(fixing.step.scene)
    )


NO_USABLE_CLIP = "The scene has no usable clip and stays in the plan."


def _leave_planned(scene: Scene) -> str:
    """Leave the scene planned and explain when a saved version has stale inputs."""
    clip = work._newest_clip(scene)
    reason = work.stale_clip_reason(scene, clip) if clip is not None else ""
    if reason:
        notices.post_notice(
            scene.job,
            notices.SCENE_CLIP_NOT_CURRENT,
            reason,
            Message.Level.PROBLEM,
            scene=scene.number,
        )
    elif clip is None and scene.status == Scene.Status.FINISHED:
        work.finish_with_clip(scene, None)
        return ""
    scene.plan_again()
    return reason


def failed(step: SceneStep) -> tuple[bool, str]:
    """Close the failed run, undoing its unfilmed edits. Return clip availability and the result."""
    run = SceneAgentRun.objects.filter(agent_fix__step=step).order_by("number").last()
    scene = Scene.objects.get(pk=step.scene_id)
    ending = None
    if run is not None:
        fixing = run.agent_fix
        if run.finished_at is None:
            keep_latest(fixing, run, step.reason)
        else:
            ending = run.charged_tools.filter(
                tool__in=[GiveUp.name, HandBack.name], answer="made"
            ).last()
        scene.refresh_from_db()
        if ending is None and run.kept_id is None and fixing.passed_id is None:
            has_clip = restore_earlier(fixing, run, scene)
        else:
            clip = fixing.kept or fixing.passed
            has_clip = clip is not None and work.says_the_line_as_it_stands(scene, clip)
        run.step_failed = True
        run.reason = run.reason or step.reason
        run.finished_at = run.finished_at or step.finished_at
        run.save(update_fields=["step_failed", "reason", "finished_at"])
        if fixing.finished_at is None:
            fixing.finished_at = step.finished_at
            fixing.save(update_fields=["finished_at"])
    else:
        has_clip = kept_before(step) is not None
    stale_reason = _leave_planned(scene) if not has_clip else ""
    status = Scene.Status.FINISHED if has_clip else Scene.Status.PLANNED
    if scene.status != status:
        Scene.objects.filter(pk=scene.pk).update(status=status)
    missing_clip = f" {NO_USABLE_CLIP}" if not has_clip else ""
    findings = _findings(run) if run is not None else ""
    return has_clip, (
        missing_clip
        + (f" {stale_reason}" if stale_reason else "")
        + (f" {ending.result}" if ending is not None else "")
        + findings
        + (asked_changes.run_ended(step, run) if run else "")
    )


def _findings(run: SceneAgentRun) -> str:
    note = kept_note(run) if run.kept_id is not None else ""
    if not run.still_wrong:
        return f" {note}" if note else ""
    note = note or f"What is still wrong: {run.still_wrong}"
    if run.asked_filing_id is not None or lifecycle.owner_asked(run):
        return f" {note} Tell the shop owner what is still wrong and offer what to do next."
    return f" {note} {REPORT_WITH_VIDEO}"


REPORT_WITH_VIDEO = (
    "After the owner's go, decide what to do next and report the change once with the "
    "finished video. Before go, tell the owner what is still wrong and offer what to do next."
)


def finished(step: SceneStep, made: ProducedItem | None) -> str:
    fixing = AgentFix.objects.get(step=step)
    run = current_run(fixing)
    if fixing.finished_at is not None and run.created_at > fixing.finished_at:
        run = fixing.scene_runs.filter(finished_at__isnull=False).order_by("number").last() or run
    end = "parked for the owner's pause" if fixing.paused_at else f"gave up: {fixing.gave_up}"
    handed_back = run.reason.startswith(HANDED_BACK)
    if handed_back:
        report = (
            "Tell the owner once in plain words why, and offer the alternative."
            if run.asked_filing_id is not None or lifecycle.owner_asked(run)
            else REPORT_WITH_VIDEO
        )
        if step.scene.on_screen:
            end = (
                run.reason + " Save requested on-screen words, including readable label letters, "
                "with write_words_page once the clips and music are ready. " + report
            )
        else:
            end = (
                run.reason + " If the owner asked for words shown on screen, set them as the "
                "overlay with edit_scene. For requests to make tiny print or label letters "
                "readable, explain the limit in plain words. " + report
            )
    if not fixing.paused_at and (run.kept is not None or fixing.passed_id is not None):
        if not handed_back:
            end = (
                "passed"
                if run.kept is None
                else f"kept try {run.kept.remake}"
                if run.kept_id != fixing.first_clip_id
                else "kept the clip from before the owner's ask"
            )
            if run.reason and run.reason not in run.still_wrong:
                end += f". {run.reason}"
        messages.add(
            step.tool_call.session,
            role=Message.Role.NOTICE,
            step=messages.StepSignal(
                step.scene.number,
                Message.StepKind.CLIP,
                Message.StepState.MADE,
                ad=step.scene.job.number,
            ),
        )
    clip = made or fixing.passed or fixing.kept
    newest = clip or work._newest_clip(step.scene)
    stale_reason = work.stale_clip_reason(step.scene, newest) if newest is not None else ""
    if stale_reason:
        end += f" The old clip stays as a version. {stale_reason}"
    if not fixing.paused_at and (clip is None or stale_reason):
        end += f" {NO_USABLE_CLIP}"
        if not handed_back:
            notices.post_notice(
                step.scene.job,
                notices.SCENE_WITHOUT_CLIP,
                f"Scene {step.scene.number}'s agent {end}",
                Message.Level.PROBLEM,
                scene=step.scene.number,
            )
    elif fixing.gave_up and not fixing.paused_at:
        if run.asked_filing_id is not None:
            end += " The scene keeps the clip it had."
        else:
            end += " The last clip stays in the ad; the owner can pick any try."
    unchecked = (
        " The clip judge couldn't check this clip, so it is kept unchecked."
        if made is not None and (made.ruling or {}).get("verdict") == "not_checked"
        else ""
    )
    picture = (
        run.kept.picture if run.kept is not None and run.kept_id != fixing.first_clip_id else None
    )
    substitution = (
        " This clip uses a drawn substitute for the shop model because the picture safety "
        "filter refused the redraw."
        if picture is not None
        and not stale_reason
        and (picture.sent or {}).get(SHOP_MODEL_FALLBACK)
        else ""
    )
    asked = asked_changes.run_ended(step, run)
    return (
        f"Background step finished: scene {step.scene.number}'s agent {end}."
        f"{_findings(run)}{asked}{unchecked}{substitution}"
    )
