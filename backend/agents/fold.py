"""When an agent's last turn passes the fold point, hide the oldest share of its pictures.
Once only the protected pictures remain, fold the oldest share of tool calls to one line
apiece. Every row keeps its whole answer and pictures.

A fold is decided from the stored rows, when the turn that passed the point is kept, and
written with it, so every rebuild of the conversation comes out the same."""

import json
import logging
import math
import re
from collections.abc import Sequence
from datetime import datetime

from django.conf import settings

from chat.models import Session
from gateway import catalog
from gateway.models import ModelCall
from jobs.models import SceneStep

from . import picture_budget, producer_history
from .models import SystemNote, ToolCall

logger = logging.getLogger(__name__)

# How long an outcome, the first sentence of the call's answer, may run in a fold line
# before it is cut.
_OUTCOME_CHARACTERS = 120

_KINDS = {"made": "made", "cant": "can't", "question": "asked a question"}


def fold_point(purpose: str) -> int:
    """The input tokens past which a conversation for `purpose` folds."""
    model = catalog.MODEL_FOR_PURPOSE[purpose]
    share: float = settings.FOLD_PAST_SHARE_OF_WINDOW
    return int(catalog.max_input_tokens(model) * share)


def fold_if_past(
    session: Session,
    agent: str,
    purpose: str,
    *,
    background: Sequence[SystemNote | SceneStep] = (),
) -> list[ToolCall]:
    """Save the fold decision on the rows after a turn passes the fold point."""
    last = (
        ModelCall.objects.filter(
            session=session, purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED
        )
        .order_by("id")
        .last()
    )
    point = fold_point(purpose)
    if last is None or last.input_tokens is None or last.input_tokens <= point:
        return []
    finished = list(
        session.tool_calls.filter(agent=agent, finished_at__isnull=False).order_by("id")
    )
    share: float = settings.FOLD_SHARE_OF_CALLS
    visual_answers = [each for each in last.handoff.get("conversation", ()) if each.get("pictures")]
    visible_calls = {each["call_id"] for each in visual_answers if each["kind"] == "tool_use"}
    visible_background = {
        (key, each[key])
        for each in visual_answers
        for key in ("system_note_id", "scene_step_id")
        if key in each
    }
    if hidden := _hide_old_pictures(finished, background, share, visible_calls, visible_background):
        logger.info(
            "Session %s: the %s's last turn took %s input tokens, past its fold point of %s, so "
            "pictures from its %s oldest visual answers were hidden",
            session.pk,
            agent,
            last.input_tokens,
            point,
            hidden,
        )
        return []

    from .producer_tips import fold_protection, has_advice_or_example

    whole = [each for each in finished if not each.fold_line]
    if any(has_advice_or_example(call) for call in whole):
        protected = fold_protection(session)
        whole = [call for call in whole if not protected.protects(call)]
    # The oldest share of the calls that are shorter folded: a call with a one-sentence answer
    # given as its line would only grow, so it stays whole, and it never holds back a longer
    # call behind it.
    lines = {each.pk: fold_line(each) for each in whole}
    shrinking = [
        each
        for each in whole
        if _folding_shrinks(each, lines[each.pk], each.call_id in visible_calls)
    ]
    folding = shrinking[: math.ceil(len(shrinking) * share)]
    for each in folding:
        each.fold_line = lines[each.pk]
        each.save(update_fields=["fold_line"])
    if folding:
        logger.info(
            "Session %s: the %s's last turn took %s input tokens, past its fold point of %s, so "
            "its %s oldest tool calls given in full were folded",
            session.pk,
            agent,
            last.input_tokens,
            point,
            len(folding),
        )
    else:
        logger.warning(
            "Session %s: the %s's last turn took %s input tokens, past its fold point of %s, "
            "and none of its oldest tool calls given in full is shorter folded",
            session.pk,
            agent,
            last.input_tokens,
            point,
        )
    return folding


def _hide_old_pictures(
    calls: Sequence[ToolCall],
    background: Sequence[SystemNote | SceneStep],
    share: float,
    visible_calls: set[str],
    visible_background: set[tuple[str, int]],
) -> int:
    protected = {call.pk for call in picture_budget.newest_picture_answers(calls).values()}
    old: list[tuple[datetime, ToolCall | SystemNote | SceneStep]] = [
        (call.created_at, call)
        for call in calls
        if call.call_id in visible_calls
        and not call.pictures_hidden
        and not call.fold_line
        and call.pk not in protected
    ]
    evidence = sorted(
        (
            note
            for note in background
            if isinstance(note, SystemNote) and note.pictures and not note.pictures_hidden
        ),
        key=lambda note: (note.read_at is None, note.read_at or note.created_at, note.pk),
    )
    # Keep the latest system note with pictures, plus results arriving on this turn.
    old.extend(
        (note.read_at, note)
        for note in evidence[:-1]
        if note.read_at is not None and ("system_note_id", note.pk) in visible_background
    )
    old.extend(
        (step.producer_read_at, step)
        for step in background
        if isinstance(step, SceneStep)
        and step.producer_read_at is not None
        and not step.pictures_hidden
        and ("scene_step_id", step.pk) in visible_background
    )
    hiding = sorted(old, key=lambda each: each[0])[: math.ceil(len(old) * share)]
    for _, each in hiding:
        each.pictures_hidden = True
        each.save(update_fields=["pictures_hidden"])
    return len(hiding)


def fold_line(call: ToolCall) -> str:
    """The one line a call stands as once folded: its tool, scene and outcome."""
    scenes = sorted(set(call.scene_steps.values_list("scene__number", flat=True)))
    if not scenes and isinstance(call.arguments.get("scene"), int):
        scenes = [call.arguments["scene"]]
    where = f", scene {', '.join(str(number) for number in scenes)}" if scenes else ""
    kind = _KINDS.get(call.answer, "made")
    # Its first sentence.
    result = producer_history.tool_answer(call.tool, call.result)
    said = re.split(r"(?<=[.!?])\s", " ".join(result.split()), maxsplit=1)[0]
    if len(said) > _OUTCOME_CHARACTERS:
        said = said[: _OUTCOME_CHARACTERS - 3].rstrip() + "..."
    return f"{call.tool}{where}: {kind} ({said})."


def _folding_shrinks(call: ToolCall, line: str, pictures_visible: bool) -> bool:
    """Whether `call` given as `line` is shorter than given in full: its arguments, its
    answer and any picture it handed back, against its why and the folded line."""
    if pictures_visible:
        return True
    given = len(json.dumps(call.arguments)) + len(call.result)
    return len(as_folded(call, line)) < given


def as_folded(call: ToolCall, line: str = "") -> str:
    """What the agent is given of a folded call in place of its whole answer: its line (its
    fold line unless `line` is given), and how to read the answer again."""
    kept = producer_history.fold_line(call.tool, line or call.fold_line)
    contents = "whole answer and pictures" if call.pictures else "whole answer"
    return (
        f"{kept} Folded to one line; read_earlier_call with call id {call.call_id} "
        f"gives its {contents}."
    )
