"""File the owner's request before the Producer makes their changed scene."""

from typing import Any

from django.db import transaction
from django.utils import timezone
from pydantic import Field, ModelWrapValidatorHandler, ValidationInfo, model_validator

from chat.models import Message
from gateway.types import Image
from jobs import card_versions, product_look, real_pictures
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.picture_rules import PICTURE_FIX_FACTS

from . import asked_changes, cut_or_refilm, owner_quotes, picture_fixes
from .loop import Refused, ToolResult
from .models import AskedChangeFiling, ToolCall
from .producer_common import AdTool, _a_planned_scene

# The tool that answers about the look line when the owner says the product looks wrong
# (agents.look_check), named where the scene's picture tools are refused until it is answered.
CHECK_LOOK_TOOL = "check_product_look"
LOOKS_WRONG_BOX = (
    "Is the owner saying the product itself looks wrong in this scene: its shape, parts, "
    "size, colour, how its parts join, or something on it that the real product does not "
    "have? In a clothes ad, its detail lost or blurred in the video is a yes too. true or "
    "false. A wrong product comes from the look line code adds to every drawing, so a yes "
    "hands you the look line and the real photos to check first."
)
LOOKS_WRONG_BLANK = (
    "product_looks_wrong is empty. Say true when the owner says the product itself looks "
    "wrong in this scene, false for any other change."
)
WAITS_FOR_LOOK_CHECK = (
    "Scene {scene}'s product was filed as looking wrong. Answer check_product_look for scene "
    "{scene} first: it fixes the look line or says it is right, and code then redoes this "
    "scene's pictures."
)


class FileSceneChange(AdTool):
    """File the change before cutting, drawing or filming for it. One requested result is
    one asked change, even when it covers several scenes or the owner rephrases it. For
    another scene that wants the same result, reuse the number from the first filing."""

    name = "file_scene_change"
    runs_on_hold = True
    scene: int
    instruction: str = Field(description="What this scene must do to give the requested result.")
    quotes: list[str] = Field(min_length=1, description="Quote the owner's exact words.")
    asked_change: int | None = Field(default=None, description="An asked change already on file.")
    new_asked_change: str | None = Field(default=None, description="One sentence for a new result.")
    product_looks_wrong: bool | None = Field(description=LOOKS_WRONG_BOX)

    @model_validator(mode="wrap")
    @classmethod
    def _saved_without_the_box(
        cls, data: Any, handler: ModelWrapValidatorHandler[FileSceneChange], info: ValidationInfo
    ) -> FileSceneChange:
        """A call saved before the box existed lacks it. Run again after a restart, it files
        as it did then, with the box at no; a new call is refused a blank box in `run`."""
        if (
            isinstance(data, dict)
            and "product_looks_wrong" not in data
            and (info.context or {}).get("restarted")
        ):
            data = {**data, "product_looks_wrong": False}
        return handler(data)

    def run(self, call: ToolCall) -> str | ToolResult:
        from .look_check import enlarged, hand_over
        from .one_agent_scenes import locked_scene

        if call.answer == "made" and call.result:
            return ToolResult(call.result, [Image(**each) for each in call.pictures])
        if self.product_looks_wrong is None:
            raise Refused(LOOKS_WRONG_BLANK)
        if not self.instruction.strip():
            raise Refused("Say what the changed scene should do.")
        if self.product_looks_wrong:
            # A look line still being written is waited for out of the ad's lock.
            planned = _a_planned_scene(call, self.scene, ad=self.ad)
            if product_look.still_to_write(planned.job):
                product_look.ensure(planned.job)
        try:
            owner_quotes.check_session_quotes(call.session, self.quotes, through=call.read_up_to)
        except owner_quotes.QuoteNotFound as error:
            raise Refused(
                f"The quote {error.quote!r} wasn't found in the owner's messages. Quote it exactly."
            ) from error
        # Out of the ad's lock: finding the product in the picture is a model call.
        shown = (
            enlarged(_a_planned_scene(call, self.scene, ad=self.ad))
            if self.product_looks_wrong
            else None
        )
        # Out of the ad's lock too: a clip with no kept frames is cut again with ffmpeg.
        filmed = cut_or_refilm.shot(_a_planned_scene(call, self.scene, ad=self.ad))
        with transaction.atomic():
            scene = locked_scene(call, self.scene, ad=self.ad)
            filing = asked_changes.file_note(
                call,
                scene,
                asked_change=self.asked_change,
                new_asked_change=self.new_asked_change,
                instruction=self.instruction.strip(),
            )
            if filing.refusal:
                return _checkpoint(call, filing.refusal)
            remember_earlier_clip(filing)
            answer = (
                f"Filed the owner's change for scene {scene.number}."
                + asked_changes.filed_line(filing)
            )
            if scene.steps.filter(
                kind=SceneStep.Kind.FILM_SCENE, status=SceneStep.Status.RUNNING
            ).exists():
                answer += (
                    " A clip is already filming. Wait for it and inspect it against the "
                    "owner's request. Keep it if it already gives the requested result. "
                    "Start the change only if it is still needed."
                )
            answer += (
                " This message gives one run if the scene is drawn or filmed again. Keep the "
                "earlier clip if the new takes fall short."
            )
            if linked := asked_changes.linked_record(filing.coverage.change):
                answer += "\n" + linked
            if self.asked_change is not None and (history := asked_changes.repeat_history(filing)):
                answer += "\n" + history
            pictures: list[Image] = []
            if shown is not None:
                filing.product_looks_wrong = True
                filing.save(update_fields=["product_looks_wrong"])
                told, pictures = hand_over(scene, shown)
                answer += "\n\n" + told
            if not picture_fixes.is_box_message(filing.owner_message) and (
                line := picture_fixes.scene_line(scene)
            ):
                answer += f"\n\n{line}\n\n{PICTURE_FIX_FACTS}"
                if listed := real_pictures.list_for(scene.job):
                    answer += f"\n\n{listed}"
            # The filmed shot, so a flaw at its start or end can be cut instead (#1995).
            shot, frames = cut_or_refilm.hand_over(
                scene, filmed, room=cut_or_refilm.room_left(call) - len(pictures)
            )
            if shot:
                answer += "\n\n" + shot
                pictures = [*pictures, *frames]
            return _checkpoint(call, answer, pictures)


def _checkpoint(call: ToolCall, answer: str, pictures: list[Image] | None = None) -> ToolResult:
    call.result = answer
    call.answer = "made"
    call.pictures = [{"label": each.label, "key": each.key} for each in pictures or []]
    call.save(update_fields=["result", "answer", "pictures"])
    return ToolResult(answer, pictures or [])


def waiting_look_check(scene: Scene) -> AskedChangeFiling | None:
    """The scene's latest filing of an owner's change whose box says the product looks wrong
    and that check_product_look hasn't answered yet; a later filing at no doesn't lift it."""
    return (
        AskedChangeFiling.objects.filter(
            coverage__scene=scene,
            tool_call__tool=FileSceneChange.name,
            refusal="",
            product_looks_wrong=True,
            look_checked__isnull=True,
        )
        .order_by("-pk")
        .first()
    )


def refuse_until_look_checked(scene: Scene) -> None:
    """Refuse a tool that redoes the scene's pictures while its product was filed as looking
    wrong and the look line hasn't been checked (Julian, Dec 10 2026: the hard version, as a
    wrong look line makes the product wrong in every picture; "the look line is right" is
    always an accepted answer, so the Producer can't get stuck)."""
    if waiting_look_check(scene) is not None:
        raise Refused(WAITS_FOR_LOOK_CHECK.format(scene=scene.number))


def remember_earlier_clip(filing: AskedChangeFiling) -> None:
    """Capture the last selected clip even when a newer line has made it stale."""
    kept = card_versions.last_selected_clip(filing.coverage.scene)
    if kept is not None and kept.pk != filing.before_clip_id:
        filing.before_clip = kept
        filing.save(update_fields=["before_clip"])


def require_open(filing: AskedChangeFiling) -> None:
    # A preceding clip may have used the last try while this filing waited.
    if refusal := asked_changes.closed_refusal(filing.coverage, filing.owner_message):
        raise Refused(refusal)
    asked_changes.require_owner_try(
        filing.coverage.scene, filing.owner_message, filing.coverage.change
    )


def _scene_note(message: Message, scene: Scene) -> bool:
    if message.attachments.filter(note_for=scene).exists():
        return True
    return (scene.job.number, scene.number) in picture_fixes.scene_note_numbers(message)


def pending_filing(
    scene: Scene, run: SceneAgentRun | None, message: Message | None
) -> AskedChangeFiling | None:
    if message is None:
        return None
    filing = (
        AskedChangeFiling.objects.filter(
            coverage__scene=scene,
            owner_message__seq__lte=message.seq,
            tool_call__agent="producer",
            tool_call__tool=FileSceneChange.name,
        )
        .select_related("coverage__change")
        .order_by("-owner_message__seq", "-pk")
        .first()
    )
    if filing is None:
        return None
    current_message = filing.owner_message_id == message.pk
    if filing.refusal:
        if current_message:
            raise Refused(filing.refusal)
        return None
    if not current_message and _scene_note(message, scene):
        return None
    if run is not None and run.asked_filing_id == filing.pk:
        return filing
    if any(asked_changes.counted(each) for each in filing.runs.all()):
        if not current_message:
            return None
        raise Refused(
            "This owner message already had its run for this scene. Keep the chosen clip "
            "and tell the owner what was tried."
        )
    return filing


def edit_record(
    call: ToolCall, scene: Scene, *, owner_asked: bool
) -> SceneAgentRun | AskedChangeFiling | None:
    """Remember which run or unstarted filing owns a tentative scene edit."""
    from .one_agent_scenes import open_run

    run = open_run(scene)
    if owner_asked:
        filing = pending_filing(scene, run, asked_changes.owner_message_for(call))
        if filing is not None and (run is None or run.asked_filing_id != filing.pk):
            require_open(filing)
            remember_earlier_clip(filing)
            return filing
    return run


def run_for_work(
    call: ToolCall,
    scene: Scene,
    run: SceneAgentRun | None,
    *,
    filming: bool = False,
    owner_asked: bool = False,
) -> tuple[SceneAgentRun | None, AskedChangeFiling | None]:
    from .producer_versions import _last_shown_file

    message = asked_changes.owner_message_for(call)
    filing = pending_filing(scene, run, message)
    if (
        filming
        and filing is None
        and (
            owner_asked
            or (message is not None and _scene_note(message, scene))
            or (
                scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
                and _last_shown_file(call.session, scene.job) is not None
            )
        )
    ):
        raise Refused("File the owner's change with file_scene_change before filming for it.")
    if filing is not None and (run is None or run.asked_filing_id != filing.pk):
        require_open(filing)
        if run is not None and run.finished_at is None:
            run.finished_at = timezone.now()
            run.reason = SceneAgentRun.SUPERSEDED
            run.save(update_fields=["finished_at", "reason"])
        run = None
    return run, filing


def is_owner_change(
    call: ToolCall, scene: Scene, run: SceneAgentRun | None, filing: AskedChangeFiling | None
) -> bool:
    """Whether this work follows a filing or revises an ad already shown to the owner."""
    from .producer_versions import _last_shown_file

    return (
        filing is not None
        or (run is not None and run.asked_filing_id is not None)
        or _last_shown_file(call.session, scene.job) is not None
    )


def attach_filing(run: SceneAgentRun, filing: AskedChangeFiling) -> None:
    from .scene_agent.keep_clip import kept_before

    call = filing.tool_call
    run.asked_filing = filing
    run.instruction = filing.instruction
    run.scene_edits = filing.scene_edits.copy()
    checked = owner_quotes.check_session_quotes(
        call.session, call.arguments["quotes"], through=call.read_up_to
    )
    run.quotes = [
        {
            "text": quote.text,
            "message_id": quote.message.pk,
            "handed_by": call.pk,
            "owner_asked": True,
        }
        for quote in checked
    ]
    run.save(update_fields=["asked_filing", "instruction", "quotes", "scene_edits"])
    # Keep the historical clip already selected in the ad while the new run is open.
    earlier = kept_before(run.agent_fix.step) or filing.before_clip
    if earlier is not None:
        run.agent_fix.first_clip = earlier
        run.agent_fix.save(update_fields=["first_clip"])


def result(run: SceneAgentRun, step: SceneStep) -> str:
    return asked_changes.run_ended(step, run)
