"""Shared lookups, checks and reply helpers for the Producer's tools."""

import re
from collections.abc import Collection
from datetime import datetime

from django.db.models import QuerySet
from pydantic import Field, StrictInt

from chat.models import Message
from gateway.types import Image
from jobs import notices
from jobs.models import (
    Job,
    ReferencePhoto,
    Scene,
    SceneStep,
)

from . import asked_changes, owner_quotes, picture_budget, producer_history
from .loop import Refused, Tool, ToolResult
from .models import ToolCall

_VIDEO = r"(?:videos?|footage|clips?)"
_STILLS = r"(?:text|words?|stills?|(?:still )?(?:photos?|images?|pictures?)|graphics?)"
_SCENE = r"(?:ads?|scenes?|shots?|cuts?|screens?|slides?|open(?:er|ing))"
_TEXT_ONLY = rf"(?:{_STILLS}[- ]only|(?:just|only) (?:(?:a|the) )?{_STILLS})"
_NO_VIDEO = rf"(?:with no|without(?: a| any)?|instead of) (?:the )?{_VIDEO}"
_SCENE_WITHOUT_FOOTAGE = re.compile(
    rf"\b(?:{_STILLS}[- ]only {_SCENE}|{_SCENE}\b[^.!?]*\b(?:{_TEXT_ONLY}|{_NO_VIDEO}))\b"
)
_REQUEST_START = (
    r"^(?:(?:yes|ok(?:ay)?),? )?(?:(?:for|in) [^,.!?]+, )?"
    r"(?:please )?(?:(?:can|could|would) you )?"
)
_ASK_TO_EDIT = re.compile(
    _REQUEST_START + r"(?:add|change|create|give|include|keep|make|replace|show|switch|use|write|"
    r"(?:i|we) (?:want|need|would like)|(?:i|we)'d like)\b"
)
_SHORT_TEXT_ONLY_ASK = re.compile(
    rf"^(?:please )?(?:(?:use|show) )?(?:{_TEXT_ONLY}|(?:no|skip) (?:the )?{_VIDEO})"
    rf"(?: (?:for|in|on) [^.?!]*\b{_SCENE}\b[^.?!]*)?(?:,? please)?[.!?]?$"
)
_NEGATED_ASK = re.compile(r"\b(?:not|never|avoid|don't|doesn't|shouldn't)\b")
_DECLINED_TEXT_ONLY = re.compile(rf"\b(?:instead of|rather than|skip) (?:a |the )?{_TEXT_ONLY}\b")
_REPLACEMENT = re.compile(
    _REQUEST_START + r"(?:replace|change|switch)\b[^.!?]*?\b(?:with|to|into) ([^.?!]+)"
)
_REQUESTED_MODE = re.compile(rf"\b(?:{_TEXT_ONLY}|{_NO_VIDEO})\b")
_FACE_OR_PEOPLE = r"(?:(?:a|any|all|the|their|his|her|my|our) )?(?:faces?(?: or people)?|people)"
_HANDS_ONLY = r"(?:hands[- ]only|(?:just|only) (?:(?:the|their|his|her|my|our) )?hands)"
_WITHOUT_FACE = rf"(?:{_HANDS_ONLY}|(?:no|without) {_FACE_OR_PEOPLE})"
_AD_PART = r"(?:it|(?:this|the|our|that) (?:ad|video|shot|scene|key moment))"
_HIDE_FACE_REQUEST = re.compile(
    _REQUEST_START + rf"(?:{_WITHOUT_FACE}|(?:show|use|film|shoot) {_WITHOUT_FACE}"
    rf"|(?:hide|avoid|leave out|(?:don't|do not|never) (?:show|include)) {_FACE_OR_PEOPLE}"
    rf"|(?:make|keep|film|shoot) {_AD_PART} {_WITHOUT_FACE}"
    rf"|(?:keep|leave) {_FACE_OR_PEOPLE} "
    r"(?:hidden|off[- ](?:camera|screen)|out of (?:the )?(?:frame|view|shot|ad))"
    rf"|(?:(?:i|we) (?:want|need|would like)|(?:i|we)'d like) "
    rf"(?:{_AD_PART} (?:to (?:be|show|have) )?)?{_WITHOUT_FACE})"
    r"(?: (?:in|for|at|on|during) [^.?!;,]+)?(?:,? please)?[.!?]?$"
)


def _asks_for_text_only(quote: str) -> bool:
    request = " ".join(quote.casefold().replace("’", "'").split())
    if _NEGATED_ASK.search(request) or _DECLINED_TEXT_ONLY.search(request):
        return False
    replacement = _REPLACEMENT.search(request)
    if replacement is not None and not _REQUESTED_MODE.search(replacement[1]):
        return False
    return bool(
        _SHORT_TEXT_ONLY_ASK.fullmatch(request)
        or (_ASK_TO_EDIT.match(request) and _SCENE_WITHOUT_FOOTAGE.search(request))
    )


def text_only_refusal(call: ToolCall, quote: str | None) -> str | None:
    """Require the owner's own request from the chat the Producer has read."""
    if quote and _asks_for_text_only(quote):
        message = asked_changes.owner_message_for(call)
        if message is not None and owner_quotes.is_owner_sentence(
            call.session, quote, through=message.seq
        ):
            return None
    return (
        "A scene without video needs the owner's exact request for it. Put the words over "
        "a filmed shot or on the end card, where a guarantee, returns line or warranty can go."
    )


def owner_asks_to_hide_face(call: ToolCall, quote: str | None) -> bool:
    """Allow a face-free key moment only for a real, complete request the Producer read."""
    if not quote or not _HIDE_FACE_REQUEST.fullmatch(
        " ".join(quote.casefold().replace("’", "'").split())
    ):
        return False
    message = asked_changes.owner_message_for(call)
    return message is not None and owner_quotes.is_owner_sentence(
        call.session, quote, through=message.seq, typed_only=True
    )


def whole_ad_reminder(call: ToolCall, job: Job, *, saving_replan: bool = False) -> str:
    """Remind the Producer what the changed ad is for after the owner gives the go."""
    from .tasks import _awaiting_replan_go

    if not (job.chosen_plan or {}).get("idea"):
        return ""
    if not saving_replan and _awaiting_replan_go(job, call.session):
        return ""
    idea = f"Ad idea: {job.idea}\n" if job.idea else ""
    return (
        f"\n\n{idea}Look at the whole ad against its idea. Reshape it if the change left a hole "
        "or a repeat. Never add a filler scene to make up time."
    )


def _owner_photos(numbers: Collection[int]) -> str:
    return owner_file_names("photo", numbers)


def owner_file_names(name: str, numbers: Collection[int]) -> str:
    if not numbers:
        return f"no owner {name}"
    ordered = sorted(numbers)
    if len(ordered) == 1:
        return f"owner {name} {ordered[0]}"
    given = (
        f"1 to {len(ordered)}"
        if ordered == list(range(1, len(ordered) + 1))
        else listed_numbers(ordered)
    )
    return f"owner {name}s {given}"


def listed_numbers(numbers: list[int]) -> str:
    said = [str(number) for number in numbers]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"


def _no_clip_being_made(scene: Scene, then: str = "make its starting picture again then") -> None:
    """Refuse what changes a clip's inputs while the scene's clip is being made, such as a new
    starting picture or new references: that clip, made from what came before, would finish
    the scene once the change had un-finished it (#133). `then` says what to do once it's
    ready."""
    if scene.steps.filter(
        kind__in=[SceneStep.Kind.CLIP, SceneStep.Kind.FILM_SCENE],
        status=SceneStep.Status.RUNNING,
    ).exists():
        raise Refused(
            f"scene {scene.number}'s clip is still being made. You'll be told when it's "
            f"ready; {then}."
        )


class AdTool(Tool):
    """A Producer tool that can be addressed to one ad of the chat."""

    ad: StrictInt | None = Field(
        default=None,
        description="The ad's number in this chat. Leave it empty when the chat has one ad.",
    )


def _a_planned_job(
    call: ToolCall,
    *,
    ad: int | None,
    unplanned: str = "the ad hasn't been planned yet, so there is no plan to change.",
) -> Job:
    job = _the_ad(call, ad)
    if job is None or not job.scenes.exists():
        raise Refused(unplanned)
    return job


def _a_planned_scene(
    call: ToolCall, number: int, *, ad: int | None, unplanned: str | None = None
) -> Scene:
    job = (
        _a_planned_job(call, ad=ad)
        if unplanned is None
        else _a_planned_job(call, ad=ad, unplanned=unplanned)
    )
    scene = job.scenes.filter(number=number).first()
    if scene is None:
        raise Refused(f"the ad has no scene {number}: its scenes are 1 to {job.scenes.count()}.")
    return scene


class ReadEarlierCall(Tool):
    """Read the original answer and pictures from an earlier tool call or background result
    by its call id. Use this when old text or pictures leave your conversation."""

    name = "read_earlier_call"
    # Reads what is kept; spends nothing.
    runs_while_paused = True

    call_id: str = Field(description="The call id, as the earlier answer gives it.")

    def run(self, call: ToolCall) -> ToolResult:
        if page := picture_budget.scene_step_page(self.call_id):
            step_id, first = page
            step = (
                SceneStep.objects.filter(
                    pk=step_id,
                    tool_call__session=call.session,
                    tool_call__agent=call.agent,
                    finished_at__isnull=False,
                )
                .exclude(status=SceneStep.Status.CANCELLED)
                .first()
            )
            if step is None:
                raise Refused(f"none of your finished steps has the reference {self.call_id}.")
            last = first - 1 + picture_budget.MOST_SEE_PICTURES
            pictures = [Image(**each) for each in step.pictures[first - 1 : last]]
            answer = producer_history.step_answer(step.result)
            if last < len(step.pictures):
                answer += "\n" + picture_budget.step_recovery_hint(step_id, first=last + 1)
            return ToolResult(answer, pictures)
        if self.call_id.startswith(picture_budget.SYSTEM_NOTE_PICTURES):
            number = self.call_id.removeprefix(picture_budget.SYSTEM_NOTE_PICTURES)
            if number.isascii() and number.isdecimal() and len(number) <= 19:
                note = call.session.system_notes.filter(
                    pk=int(number), read_at__isnull=False
                ).first()
                if note is not None:
                    return ToolResult(
                        producer_history.system_note(note), [Image(**p) for p in note.pictures]
                    )
            raise Refused(f"none of your background results has the call id {self.call_id}.")
        earlier = call.session.tool_calls.filter(
            agent=call.agent, call_id=self.call_id, finished_at__isnull=False
        ).first()
        if earlier is None:
            raise Refused(f"none of your finished tool calls has the call id {self.call_id}.")
        answer = producer_history.tool_answer(
            earlier.tool, picture_budget.saved_answer(earlier.tool, earlier.result)
        )
        if earlier.tool != "look":
            answer = f"Your {earlier.tool} call answered:\n{answer}"
        return ToolResult(answer, [Image(**picture) for picture in earlier.pictures])


def _photos_in_use(scene: Scene) -> QuerySet[ReferencePhoto]:
    """The shop owner's photos the scene uses now, oldest first."""
    return scene.photos_in_use()


def _scenes(numbers: list[int]) -> str:
    """ "scene 2", or "scenes 2 and 3"."""
    if len(numbers) == 1:
        return f"scene {numbers[0]}"
    return f"scenes {_listed([str(number) for number in numbers])}"


def _listed(items: list[str]) -> str:
    """ "a", "a and b", or "a, b and c"."""
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def normalised_note(note: str | None) -> str:
    """A note a scene tool is given, as it is kept: its spacing tidied, blank for none, so the
    same words spaced differently are the same note."""
    return " ".join((note or "").split())


def _a_checked_scene(call: ToolCall, number: int, *, ad: int | None) -> Scene:
    """The scene a scene tool was asked to work on. The planning check does not gate it."""
    scene = _a_planned_scene(
        call,
        number,
        ad=ad,
        unplanned="the ad hasn't been planned yet, and its scenes come from the plan.",
    )
    _require_footage(scene)
    return scene


def _require_footage(scene: Scene) -> None:
    if scene.kind == Scene.Kind.TEXT:
        raise Refused(
            f"scene {scene.number} is text only. Use write_words_page for its words and background."
        )


def _the_ad(call: ToolCall, number: int | None) -> Job | None:
    """Select only an ad in this chat and keep the choice for worker recovery."""
    saved = call.job
    if saved is not None and saved.session_id == call.session_id:
        if number is None or number == saved.number:
            _check_ad_can_work(call, saved)
            return saved

    jobs = call.session.jobs
    if number is not None:
        job = jobs.filter(number=number).first()
        if job is None:
            raise Refused(f"this chat has no ad {number}.")
    else:
        first_two = list(jobs.order_by("number")[:2])
        if len(first_two) > 1:
            raise Refused(f"this chat has {jobs.count()} ads, so say which ad number to use.")
        job = first_two[0] if first_two else None
    if job := _keep_job(call, job):
        _check_ad_can_work(call, job)
    return job


def _check_ad_can_work(call: ToolCall, job: Job) -> None:
    stopped = [
        datetime.fromisoformat(warning["at"])
        for warning in job.ad_warnings
        if warning.get("kind") == notices.AD_WAITING_AFTER_FILTER.name
    ]
    if not stopped:
        return
    replies = call.session.messages.filter(role=Message.Role.USER)
    if call.read_up_to is not None:
        replies = replies.filter(seq__lte=call.read_up_to)
    else:
        replies = replies.filter(created_at__lte=call.created_at)
    latest = replies.last()
    since = latest.created_at if latest is not None else call.session.created_at
    if max(stopped) > since:
        raise Refused(f"ad {job.number} is waiting for the shop owner after a safety-filter stop.")


def _product_job(call: ToolCall) -> Job | None:
    """Supply the Product to shared tools that still take a job for reads and receipts."""
    return _keep_job(call, call.session.jobs.order_by("number").first())


def _keep_job(call: ToolCall, job: Job | None) -> Job | None:
    if job is not None and call.job_id != job.pk:
        call.job = job
        call.save(update_fields=["job"])
    return job


def _page_checked(job: Job) -> bool:
    """Whether the job's page has been read and found to show its product. Only such a page
    is stored with the job."""
    return bool(job.product.page_html_key)


def _page_read(job: Job) -> bool:
    """Whether the job's page has been read successfully: it was found to show its product,
    and the job has a product photo, from the page or from the shop owner (a picture cut
    from its video isn't enough on its own)."""
    return _page_checked(job) and job.product.photos.filter(from_video=None).exists()


def _with_its_page(call: ToolCall, needs_it: str, *, ad: int | None) -> Job:
    return _with_checked_page(_the_ad(call, ad), needs_it)


def _with_product_page(call: ToolCall, needs_it: str) -> Job:
    return _with_checked_page(_product_job(call), needs_it)


def _with_checked_page(job: Job | None, needs_it: str) -> Job:
    if job is None or not _page_checked(job):
        raise Refused(f"the product page hasn't been read yet, and {needs_it}.")
    return job
