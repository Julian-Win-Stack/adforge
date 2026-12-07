"""Prototype: keep the Producer's conversation steady so models reuse it (cache).

What an answer shows is decided once, on the turn it first enters the conversation, saved on
the session, and rendered the same on every later turn. When the pictures in view would pass
`most`, one clean-up takes pictures off the oldest answers until `down_to` are left, and that
is saved too. Replaces picture_budget.fit and loop.each_picture_once for the Producer.

Also measures every turn: how many items of the previous request came back unchanged.
"""

import json
import logging
from collections.abc import Collection, Sequence
from contextvars import ContextVar
from typing import Any

from chat.models import Session
from gateway.models import ModelCall
from gateway.types import Happened, Said, StepFinished, ToolUse

from . import picture_budget

logger = logging.getLogger(__name__)

MOST = 50
DOWN_TO = 35

# Where the Claude adapter puts its conversation markers this turn, as conversation item
# indexes: (picture frontier, previous request's last item). Set by the loop before a turn.
cache_marks: ContextVar[tuple[int | None, int | None]] = ContextVar(
    "cache_marks", default=(None, None)
)


def item_key(each: Happened) -> str | None:
    if isinstance(each, ToolUse):
        return f"call:{each.call_id}"
    if isinstance(each, StepFinished):
        if each.scene_step_id is not None:
            return f"step:{each.scene_step_id}"
        if each.system_note_id is not None:
            return f"note:{each.system_note_id}"
        return None
    if isinstance(each, Said) and each.marked_message is not None:
        return f"mark:{each.marked_message}"
    return None


def _text(each: Happened) -> str:
    return each.result if isinstance(each, ToolUse) else each.text


def _with(each: Happened, keys: Collection[str], line: str) -> Happened:
    kept = [picture for picture in each.pictures if picture.key in keys]
    field = "result" if isinstance(each, ToolUse) else "text"
    return each.model_copy(update={"pictures": kept, field: _text(each) + line})


def _hint(each: Happened) -> str:
    if isinstance(each, ToolUse):
        return picture_budget.recovery_hint(each)
    if isinstance(each, StepFinished):
        if each.scene_step_id is not None:
            return picture_budget.step_recovery_hint(each.scene_step_id)
        if each.system_note_id is not None:
            return picture_budget.saved_pictures_hint(
                f"{picture_budget.SYSTEM_NOTE_PICTURES}{each.system_note_id}"
            )
    if isinstance(each, Said) and each.marked_message is not None:
        return picture_budget.marked_fixes_hint(each.marked_message)
    return ""


def _gone_line(each: Happened, shown: int, total: int) -> str:
    if shown >= total:
        return ""
    what = (
        "this answer"
        if isinstance(each, ToolUse)
        else "these marks"
        if isinstance(each, Said)
        else "this note"
    )
    return f"\n{total - shown} of {total} pictures from {what} are no longer shown. {_hint(each)}"


def _newest_library(conversation: Sequence[Happened], shown: dict[str, list[str]]) -> str | None:
    newest = None
    for each in conversation:
        if (
            isinstance(each, ToolUse)
            and each.pictures
            and picture_budget._group(each) == "library"
            and shown.get(f"call:{each.call_id}")
        ):
            newest = f"call:{each.call_id}"
    return newest


def steady(
    session: Session,
    conversation: Sequence[Happened],
    *,
    fresh_scene_step_ids: Collection[int],
    fresh_marked_messages: Collection[int],
    claude: bool,
) -> list[Happened]:
    """The conversation with each answer's pictures as saved, new answers decided and saved,
    and one clean-up if the pictures in view would pass MOST."""
    view: dict[str, Any] = Session.objects.get(pk=session.pk).producer_picture_view or {}
    items: dict[str, dict[str, Any]] = view.setdefault("items", {})
    turns: list[dict[str, Any]] = view.setdefault("turns", [])
    keys = [item_key(each) for each in conversation]

    # 1. Decide the answers entering now, with fit's preferences for fresh items.
    new = {
        index
        for index, (each, key) in enumerate(zip(conversation, keys, strict=True))
        if key is not None and each.pictures and key not in items
    }
    if new:
        trial = [
            each if index in new else each.model_copy(update={"pictures": []})
            for index, each in enumerate(conversation)
        ]
        fitted = picture_budget.fit(
            trial,
            most_pictures=MOST,
            fresh_scene_step_ids=fresh_scene_step_ids,
            fresh_marked_messages=fresh_marked_messages,
        )
        for index in sorted(new):
            before, after = conversation[index], fitted[index]
            key = keys[index]
            assert key is not None
            line = (
                _text(after)[len(_text(before)) :] if _text(after).startswith(_text(before)) else ""
            )
            items[key] = {
                "shown": [picture.key for picture in after.pictures],
                "line": line,
                "total": len(before.pictures),
                "turn": len(turns) + 1,
            }

    def render() -> list[Happened]:
        rendered: list[Happened] = []
        for each, key in zip(conversation, keys, strict=True):
            if key is not None and key in items and each.pictures:
                saved = items[key]
                each = _with(each, set(saved["shown"]), saved["line"])
            rendered.append(each)
        return rendered

    rendered = render()
    in_view = sum(len(each.pictures) for each in rendered)
    first_with_pictures = _frontier(rendered)
    record: dict[str, Any] = {
        "n": len(turns) + 1,
        "items": len(rendered),
        "in_view_before": in_view,
        "frontier": first_with_pictures,
        "new": sorted(keys[index] or "" for index in new),
    }

    # 2. One clean-up when full.
    if in_view > MOST:
        protected = {keys[index] for index in new}
        shown_now = {
            key: [picture.key for picture in each.pictures]
            for each, key in zip(rendered, keys, strict=True)
            if key is not None and each.pictures
        }
        protected.add(_newest_library(rendered, shown_now))
        removing = in_view - DOWN_TO
        cleaned: dict[int, list[str]] = {}
        later: dict[str, int] = {}
        for index in range(len(rendered) - 1, -1, -1):
            for picture in rendered[index].pictures:
                later[picture.key] = max(later.get(picture.key, -1), index)
        # Older copies of a picture a later answer also shows go first.
        for index, each in enumerate(rendered):
            if removing <= 0:
                break
            if keys[index] in protected or not each.pictures:
                continue
            kept = list(cleaned.get(index, [picture.key for picture in each.pictures]))
            for picture in each.pictures:
                if removing <= 0:
                    break
                if later.get(picture.key, -1) > index and picture.key in kept:
                    kept.remove(picture.key)
                    removing -= 1
            if len(kept) < len(each.pictures):
                cleaned[index] = kept
        # Then the oldest answers, last pictures of an answer first.
        for index, each in enumerate(rendered):
            if removing <= 0:
                break
            if keys[index] in protected or not each.pictures:
                continue
            kept = list(cleaned.get(index, [picture.key for picture in each.pictures]))
            while kept and removing > 0:
                kept.pop()
                removing -= 1
            cleaned[index] = kept
        for index, kept in cleaned.items():
            key = keys[index]
            assert key is not None
            saved = items[key]
            saved["shown"] = kept
            saved["line"] = _gone_line(
                conversation[index], len(kept), len(conversation[index].pictures)
            )
            saved["cleaned_on"] = len(turns) + 1
        first_edit = min(cleaned) if cleaned else None
        rendered = render()
        left = sum(len(each.pictures) for each in rendered)
        record.update(
            cleanup=True,
            in_view_after=left,
            first_edited_item=first_edit,
            answers_cleaned=len(cleaned),
        )
        view.setdefault("cleanups", []).append(
            {"turn": len(turns) + 1, "before": in_view, "after": left, "first_edited": first_edit}
        )
        if claude and first_edit is not None:
            # Thinking after the first edited item is invalid from now on (Claude's rule).
            cut: list[str] = view.setdefault("no_thinking", [])
            cut += [
                each.call_id
                for each in rendered[first_edit:]
                if isinstance(each, ToolUse) and each.reasoning and each.call_id not in cut
            ]
        logger.warning(
            "STEADY_CLEANUP session=%s turn=%s pictures %s -> %s, %s answers cleaned, "
            "first edited item %s of %s",
            session.pk,
            len(turns) + 1,
            in_view,
            left,
            len(cleaned),
            first_edit,
            len(rendered),
        )
    record["in_view"] = sum(len(each.pictures) for each in rendered)

    if claude and view.get("no_thinking"):
        dropped = set(view["no_thinking"])
        rendered = [
            each.model_copy(update={"reasoning": [{"type": "claude_turn"}]})
            if isinstance(each, ToolUse) and each.call_id in dropped and each.reasoning
            else each
            for each in rendered
        ]

    previous_end = turns[-1]["items"] - 1 if turns else None
    record["previous_end"] = previous_end
    cache_marks.set((first_with_pictures, previous_end))
    turns.append(record)
    Session.objects.filter(pk=session.pk).update(producer_picture_view=view)
    logger.warning(
        "STEADY_TURN session=%s turn=%s items=%s pictures_in_view=%s new=%s frontier=%s",
        session.pk,
        record["n"],
        record["items"],
        record["in_view"],
        len(new),
        first_with_pictures,
    )
    return rendered


def _frontier(conversation: Sequence[Happened]) -> int | None:
    """The first item after the page read that shows pictures."""
    after_page = False
    for index, each in enumerate(conversation):
        if isinstance(each, ToolUse) and each.tool in ("read_page", "use_photos"):
            after_page = True
            continue
        if after_page and each.pictures:
            return index
    return None


def measure(session: Session, purpose: str) -> None:
    """Log how many items of the previous request came back byte-identical, and the cache."""
    last_two = list(
        ModelCall.objects.filter(
            session=session, purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED
        ).order_by("-id")[:2]
    )
    if not last_two:
        return
    now = last_two[0]
    kept, before_count, first_diff = 0, 0, None
    if len(last_two) == 2:
        before = last_two[1].handoff.get("conversation", [])
        after = now.handoff.get("conversation", [])
        before_count = len(before)
        for index, item in enumerate(before):
            if index < len(after) and json.dumps(item, sort_keys=True) == json.dumps(
                after[index], sort_keys=True
            ):
                kept += 1
            else:
                first_diff = {"index": index, "kind": item.get("kind"), "tool": item.get("tool")}
                break
    logger.warning(
        "PREFIX_KEPT session=%s call=%s %s/%s items first_diff=%s input=%s cached=%s written=%s",
        session.pk,
        now.pk,
        kept,
        before_count,
        json.dumps(first_diff),
        now.input_tokens,
        now.cached_tokens,
        now.cache_write_tokens,
    )
