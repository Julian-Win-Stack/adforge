"""Match a complete face-free request to the ad or scene the owner named."""

import re

from chat.models import Message
from jobs.models import Job, Scene

from . import asked_changes, owner_quotes
from .models import ToolCall

_NUMBER = r"[1-9][0-9]{0,4}\b"
_AD_NUMBER = rf"ad #?({_NUMBER})"
_AD = rf"(?:ad #?{_NUMBER}|(?:(?:the|this|our) )?(?:whole )?(?:ad|video))"
_SCENE_NUMBER = rf"(?:scene|shot) #?({_NUMBER})"
_SCENE_POSITION = r"(?:the )?(opening|first|closing|last) (?:scene|shot)"
_SCENE = (
    rf"(?:(?:scene|shot) #?{_NUMBER}"
    r"|(?:the )?(?:(?:opening|first|closing|last) (?:scene|shot)|key moment))"
)
_SCOPE = rf"(?:{_SCENE}(?: (?:of|in|for) {_AD})?|{_AD})"
_SCOPE_IN_CONTEXT = re.compile(
    rf"\b(?:{_SCENE}|{_AD_NUMBER}|(?:the other|other|another|this|that) (?:ad|video|scene|shot))\b"
)
_SCOPE_INTRODUCTION = re.compile(r"(?:^|[.!?]\s+)(?:for|in|at|on|during) [^,.!?]+[,.!?]")
_FACE_OR_PEOPLE = (
    r"(?:(?:a|any|all|the|their|his|her|my|our|[\w-]+(?: [\w-]+){0,2}'s) )?"
    r"(?:faces?(?: or people)?|people)"
)
_HANDS_ONLY = r"(?:hands[- ]only|(?:just|only) (?:(?:the|their|his|her|my|our) )?hands)"
_WITHOUT_FACE = rf"(?:{_HANDS_ONLY}|(?:no|without) {_FACE_OR_PEOPLE})"
_REQUEST = re.compile(
    r"(?:(?:yes|ok(?:ay)?),? )?"
    rf"(?:(?:for|in|at|on|during) (?P<leading>{_SCOPE}), )?"
    r"(?:please )?(?P<polite_question>(?:can|could|would) you )?"
    rf"(?:{_WITHOUT_FACE}|(?:show|use|film|shoot) {_WITHOUT_FACE}"
    rf"|(?:hide|avoid|leave out|(?:don't|do not|never) (?:show|include)) {_FACE_OR_PEOPLE}"
    rf"|(?:make|keep|film|shoot) (?P<object>it|{_SCOPE}) {_WITHOUT_FACE}"
    rf"|(?:keep|leave) {_FACE_OR_PEOPLE} "
    rf"(?:hidden|off[- ](?:camera|screen)|out of (?:(?:the )?(?:frame|view)|(?P<out>{_SCOPE})))"
    rf"|(?:i|we) (?:don't|do not) (?:want|need) {_FACE_OR_PEOPLE}"
    rf"|(?:(?:i|we) (?:want|need|would like)|(?:i|we)'d like) "
    rf"(?:(?P<desired>{_SCOPE}) to (?:be|show|have) )?{_WITHOUT_FACE})"
    rf"(?: (?:in|for|at|on|during) (?P<trailing>{_SCOPE}))?(?:,? please)?[.!?]?"
)


def allows_no_face(
    call: ToolCall,
    job: Job,
    quote: str | None,
    *,
    key_moment: int,
    scene_count: int,
    earlier: Scene | None,
    old_scene_count: int,
    no_people_only: bool = False,
    whole_ad_only: bool = False,
) -> bool:
    """A qualified request can waive the face only where its target is verifiable."""
    request = _normalized(quote) if quote else ""
    parsed = _REQUEST.fullmatch(request)
    if parsed is None or (request.endswith("?") and not parsed["polite_question"]):
        return False
    if no_people_only and not re.search(r"\bpeople\b", request):
        return False
    last_read = asked_changes.owner_message_for(call)
    if last_read is None or quote is None:
        return False

    scopes = [
        parsed[field]
        for field in ("leading", "object", "out", "desired", "trailing")
        if parsed[field] is not None
    ]
    if whole_ad_only and any(re.match(_SCENE, scope) for scope in scopes):
        return False
    scene = earlier.number if earlier is not None else key_moment if not old_scene_count else None
    count = old_scene_count or scene_count
    places = [_scene_number(scope, count) for scope in scopes]
    ads = [_ad_number(scope) for scope in scopes]
    if any(number != job.number for number in ads if number is not None):
        return False

    sources = owner_quotes.owner_sentence_sources(
        call.session, quote, through=last_read.seq, typed_only=True
    )
    for source in sources:
        if not _applies_to_ad(source, job, request, scopes, ads):
            continue
        positions = [place for place in [*places, source.step_scene] if place is not None]
        if not positions:
            return True
        if whole_ad_only:
            continue
        latest_layout = job.tool_calls.filter(
            tool__in=("write_plan", "reorder_scenes", "add_scene", "remove_scene"), answer="made"
        ).last()
        if latest_layout is not None and source.created_at <= latest_layout.created_at:
            # An earlier slot number remains evidence only if this same quote already
            # applied to the saved key moment and that scene is still the key moment.
            prior = latest_layout.arguments.get("owner_no_face_quote")
            if (
                latest_layout.tool == "write_plan"
                and earlier is not None
                and earlier.pk == job.key_moment_id
                and not job.key_moment_face
                and isinstance(prior, str)
                and _normalized(prior) == request
            ):
                return True
            continue
        if all(place == scene for place in positions):
            return True
    return False


def _applies_to_ad(
    source: Message, job: Job, request: str, scopes: list[str], ads: list[int | None]
) -> bool:
    if source.step_ad not in (None, job.number):
        return False
    # A sentence inside a longer message may inherit a different or ambiguous target.
    surrounding = _normalized(source.text).replace(request.rstrip(".!?"), "", 1)
    if _SCOPE_IN_CONTEXT.search(surrounding) or _SCOPE_INTRODUCTION.search(surrounding):
        return False
    return (
        (not scopes and source.step_scene is None)
        or job.number in ads
        or source.step_ad == job.number
        or not source.session.jobs.exclude(pk=job.pk).exists()
    )


def _scene_number(scope: str, count: int) -> int | None:
    if number := re.match(_SCENE_NUMBER, scope):
        return int(number[1])
    if position := re.match(_SCENE_POSITION, scope):
        return 1 if position[1] in ("first", "opening") else count
    return None


def _ad_number(scope: str) -> int | None:
    number = re.search(_AD_NUMBER, scope)
    return int(number[1]) if number is not None else None


def _normalized(text: str) -> str:
    return " ".join(text.casefold().replace("’", "'").split())
