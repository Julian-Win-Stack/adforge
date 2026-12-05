"""File the owner's request before the Producer makes their changed scene."""

import re

from django.db import transaction
from django.utils import timezone
from pydantic import Field

from chat.models import Message
from jobs import card_versions
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep

from . import asked_changes, owner_quotes
from .loop import Refused
from .models import AskedChangeFiling, ToolCall
from .producer_common import AdTool

SCENE_NOTE = re.compile(r"^(?:Ad ([1-9]\d*), )?Scene ([1-9]\d*):", re.MULTILINE | re.IGNORECASE)


class FileSceneChange(AdTool):
    """File the change before drawing or filming it. One requested result is one asked
    change, even when it covers several scenes or the owner rephrases it. For another
    scene that wants the same result, reuse the number from the first filing."""

    name = "file_scene_change"
    runs_on_hold = True
    scene: int
    instruction: str = Field(description="What this scene must do to give the requested result.")
    quotes: list[str] = Field(min_length=1, description="Quote the owner's exact words.")
    asked_change: int | None = Field(default=None, description="An asked change already on file.")
    new_asked_change: str | None = Field(default=None, description="One sentence for a new result.")

    def run(self, call: ToolCall) -> str:
        from .one_agent_scenes import locked_scene

        if call.answer == "made" and call.result:
            return call.result
        if not self.instruction.strip():
            raise Refused("Say what the changed scene should do.")
        try:
            owner_quotes.check_session_quotes(call.session, self.quotes, through=call.read_up_to)
        except owner_quotes.QuoteNotFound as error:
            raise Refused(
                f"The quote {error.quote!r} wasn't found in the owner's messages. Quote it exactly."
            ) from error
        with transaction.atomic():
            scene = locked_scene(call, self.scene, ad=self.ad)
            try:
                with transaction.atomic():
                    filing = asked_changes.file_note(
                        call,
                        scene,
                        asked_change=self.asked_change,
                        new_asked_change=self.new_asked_change,
                        instruction=self.instruction.strip(),
                    )
            except asked_changes.BriefBeforeRepeat as brief:
                answer = str(brief).replace("Send the note again", "File the change again")
                asked_changes.record_repeat_brief(brief, answer)
                return _checkpoint(call, answer)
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
                " This message gives one run. Keep the earlier clip if the new takes fall short."
            )
            if linked := asked_changes.linked_record(filing.coverage.change):
                answer += "\n" + linked
            return _checkpoint(call, answer)


def _checkpoint(call: ToolCall, answer: str) -> str:
    call.result = answer
    call.answer = "made"
    call.save(update_fields=["result", "answer"])
    return answer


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
    return any(
        int(number) == scene.number and int(ad or message.step_ad or 1) == scene.job.number
        for ad, number in SCENE_NOTE.findall(message.text)
    )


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
