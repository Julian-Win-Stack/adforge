"""Prototype: Claude's on-demand compaction for the Producer, the only way its conversation
ever shrinks (keep everything otherwise).

Trigger A: before a turn, when the last turn's input passed COMPACT_AT_TOKENS.
Trigger B: COMPACT_IDLE_SECONDS after the Producer's last turn, when no work runs and the
owner has not written since. If the owner writes before it is saved, it is thrown away.

The app picks the cut (always before a Claude reply, so no tool call is left open and the
kept turns start with Claude's own message). Right after the kept turns the app adds one
note: the photos in use and the tip pages the current step needs."""

import json
import logging
import time
from datetime import timedelta
from decimal import Decimal
from typing import Any

import anthropic
from celery import shared_task
from django.conf import settings
from django.utils import timezone

from chat.models import Message, Session
from gateway import catalog, keep_render
from gateway import gateway as gw
from gateway.anthropic_adapter import _THINKING_BETA, _tool
from gateway.models import ModelCall
from gateway.types import TurnRequest
from jobs.models import SceneStep
from jobs.presenter_words import presenter_words

from . import playbooks

logger = logging.getLogger(__name__)

SUMMARY_INSTRUCTIONS = """\
Summarize this conversation between a shop owner, the app, and you, the agent that makes the \
shop's video ads with tools. The summary replaces the earlier messages; the most recent turns \
follow it word for word. Do not call tools; respond with the summary text only.

Keep, in this order:
1. Every request, rule and preference the shop owner gave, copied word for word in quotes, \
with when it was given (which message, before or after which ad work). Never paraphrase them \
and never drop one, even small ones.
2. The ads asked for and the ideas chosen for each (titles, the story, who is in it, the \
length), and the options and prices to show.
3. Each decision made so far with its reason: plans, scenes, pictures and clips kept, music, \
words on screen, end cards.
4. What failed and why, and what was done about it.
5. The names and numbers of pictures, photos, scenes, versions and files that later work \
refers to (library photo numbers, starting pictures, clip tries, finished ad versions).
6. What is finished, what was delivered to the owner, and what is still open or was offered.
"""

KEEP_ASSISTANT_TURNS = {"A": 12, "B": 3}


def _client() -> anthropic.Anthropic:
    client = anthropic.Anthropic(
        api_key=settings.CLAUDE_API_KEY,
        base_url=settings.CLAUDE_API_BASE_URL,
        max_retries=2,
        timeout=900,
    )
    client._custom_headers = {}
    return client


def turn_request(session: Session) -> TurnRequest:
    """The Producer's request as it stands now (the conversation built as for a turn)."""
    from .loop import _conversation, _show_marks, without_refused_pictures
    from .producer import PRODUCER

    conversation, read_up_to, _, _ = _conversation(PRODUCER, session)
    conversation, _ = _show_marks(session, conversation)
    conversation = without_refused_pictures(session, PRODUCER.purpose, conversation)
    ads = list(session.jobs.order_by("number")[:2])
    job = ads[0] if len(ads) == 1 else None
    words = presenter_words(job.person_gender if job else "")
    return request_for(
        conversation,
        words.render(PRODUCER.instructions),
        [words.tool(spec) for spec in PRODUCER.tool_specs()],
    )


def request_for(conversation: Any, instructions: str, tools: Any) -> TurnRequest:
    from .producer import PRODUCER

    handoff, shown = gw._turn_input(conversation, tools)
    return TurnRequest(
        purpose=PRODUCER.purpose,
        model=catalog.MODEL_FOR_PURPOSE[PRODUCER.purpose],
        instructions=instructions,
        handoff=handoff,
        tools=tuple(tools),
        images=tuple(gw._load_for_turn(PRODUCER.purpose, image) for image in shown),
    )


def _cut(messages: list[dict[str, Any]], keep: int, after: int) -> int | None:
    """Index of the first kept message: the `keep`-th last assistant message, past `after`."""
    starts = [
        index
        for index, message in enumerate(messages)
        if message["role"] == "assistant" and index > after
    ]
    if len(starts) <= keep:
        return None
    return starts[-keep]


def _note(
    session: Session, summarized: list[dict[str, Any]]
) -> tuple[list[dict], list[str], list[str]]:
    """The app's note after a summary: photos in use (latest copy of each shop library sheet,
    and the owner's own photos) and the tip pages the current step needs."""
    from . import producer_tips

    pictures: dict[str, dict[str, Any]] = {}
    labels: dict[str, str] = {}

    def look(blocks: list[dict[str, Any]]) -> None:
        last_label = None
        for block in blocks:
            if block.get("type") == "tool_result" and isinstance(block.get("content"), list):
                look(block["content"])
            elif block.get("type") == "text":
                last_label = block["text"]
            elif block.get("type") == "image" and last_label:
                label = last_label
                if label.startswith("Library picture") or "owner photo" in label.lower():
                    pictures[label] = block
                    labels[label] = block["source"]["file_id"]

    for message in summarized:
        if message["role"] == "user":
            look(message["content"])
    work = producer_tips.fold_protection(session)
    names: set[str] = set(work.scene_advice)
    if work.planning:
        names |= set(producer_tips.PAGE)
    if work.planning or work.making_scenes:
        names |= set(producer_tips.EARLY_SCENE_ADVICE) | {"sound"}
    if work.making_scenes:
        names |= set(producer_tips.PLANNED)
    if work.ads_to_show:
        names |= set(producer_tips.EDITING)
    tips = sorted(names)
    blocks: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                "[System note] From the app, not the shop owner: the earlier part of this "
                "conversation was summarized above; the turns after the summary are word for "
                "word. Pictures from the summarized part are no longer in view: read_ad, see, "
                "see_page and read_earlier_call show any of them again. "
                + (
                    "The photos in use are shown again below."
                    if pictures
                    else "No shop or owner photos are in use."
                )
            ),
        }
    ]
    for label, block in pictures.items():
        blocks.extend(
            [{"type": "text", "text": label}, {"type": "image", "source": block["source"]}]
        )
    if tips:
        blocks.append(
            {
                "type": "text",
                "text": "Advice for the step now\n\n"
                + "\n\n".join(playbooks.read(name) for name in tips),  # type: ignore[arg-type]
            }
        )
    keys = []
    # Picture keys of the note, so a later answer showing the same picture names it instead.
    known = {}
    try:
        known = json.loads((keep_render._folder() / "claude-files.json").read_text())
    except FileNotFoundError:
        pass
    by_id = {value: key for key, value in known.items()}
    keys = [
        by_id[block["source"]["file_id"]]
        for block in pictures.values()
        if block["source"]["file_id"] in by_id
    ]
    return blocks, keys, tips


def _summarize(
    client: anthropic.Anthropic,
    request: TurnRequest,
    messages: list[dict[str, Any]],
) -> tuple[Any, float, dict[str, Any]]:
    started = time.time()
    keep_render.mark(messages, (len(messages) - 1, len(messages[-1]["content"]) - 1))
    reply = client.beta.messages.create(
        model=request.model,
        max_tokens=32000,
        system=keep_render.system_with_mark(request.instructions),
        tools=[_tool(spec) for spec in request.tools],
        thinking={"type": "adaptive"},
        output_config={"effort": "medium"},
        messages=messages,
        betas=[keep_render.COMPACT_BETA, _THINKING_BETA],
        compaction={"type": "summarize", "instructions": SUMMARY_INSTRUCTIONS},
    )
    seconds = time.time() - started
    usage = reply.usage
    parts = [usage] + list(getattr(usage, "iterations", None) or [])
    fresh = read = written = out = 0
    for part in getattr(usage, "iterations", None) or [usage]:
        fresh += getattr(part, "input_tokens", 0) or 0
        read += getattr(part, "cache_read_input_tokens", 0) or 0
        written += getattr(part, "cache_creation_input_tokens", 0) or 0
        out += getattr(part, "output_tokens", 0) or 0
    total = fresh + read + written
    cost = catalog.cost_usd(
        request.model, total, out, cached_tokens=read, cache_write_tokens=written
    )
    del parts
    return (
        reply,
        seconds,
        {
            "fresh": fresh,
            "read": read,
            "written": written,
            "input": total,
            "output": out,
            "cost": float(cost),
            "stop_reason": reply.stop_reason,
            "usage": reply.usage.to_dict(),
        },
    )


def _record(
    session: Session, request: TurnRequest, numbers: dict[str, Any], seconds: float
) -> None:
    ModelCall.objects.create(
        session=session,
        purpose="produce_compact",
        provider="anthropic",
        model=request.model,
        attempt=1,
        handoff={},
        output=numbers,
        outcome=ModelCall.Outcome.SUCCEEDED,
        input_tokens=numbers["input"],
        output_tokens=numbers["output"],
        cost_usd=Decimal(str(numbers["cost"])),
        duration_ms=int(seconds * 1000),
    )


def compact(session: Session, request: TurnRequest, why: str, *, extra_copies: int = 0) -> bool:
    """Summarize the older part of the Producer's conversation and save the swap."""
    session_id = str(session.pk)
    token = keep_render.current_session.set(session_id)
    client = _client()
    try:
        saved = keep_render.state(session_id)
        full = keep_render.render(request, client)
        swapped = full.swapped if full.swapped > 0 else 0
        # Full coordinates: rebuild without the swap to pick the cut.
        if swapped:
            old_k = saved["compaction"]["k"]
            unswapped_count = len(full.messages) - 1 + old_k
        else:
            old_k = 0
            unswapped_count = len(full.messages) - (1 if full.swapped == -1 else 0)
        # Cut chosen in the request as sent; then translated to full coordinates.
        sent = full.messages
        offset = 1 if (swapped or full.swapped == -1) else 0
        cut = _cut(sent, KEEP_ASSISTANT_TURNS[why], after=offset - 1 if offset else 0)
        if cut is None:
            logger.warning("KEEP_EVERYTHING nothing to compact (%s)", why)
            return False
        summarized = [json.loads(json.dumps(m)) for m in sent[:cut]]
        before_tokens = saved.get("last_input", None)
        reply, seconds, numbers = _summarize(client, request, summarized)
        _record(session, request, numbers, seconds)
        texts = []
        if reply.stop_reason != "compaction":
            keep_render.meter(session_id, {"compaction_failed": why, **numbers})
            return False
        block = reply.content[0].to_dict()
        texts.append(block.get("content"))
        for _ in range(extra_copies):
            again, more_seconds, more = _summarize(
                client, request, [json.loads(json.dumps(m)) for m in sent[:cut]]
            )
            _record(session, request, more, more_seconds)
            extra = again.content[0].to_dict() if again.stop_reason == "compaction" else {}
            texts.append(extra.get("content"))
            keep_render.meter(session_id, {"extra_summary": True, **more})
        if why == "B" and _owner_wrote_since(
            session, keep_render.state(session_id).get("b_started")
        ):
            keep_render.meter(session_id, {"compaction_discarded": why, **numbers})
            return False
        if why == "B" and Session.objects.filter(pk=session.pk, producer_running=True).exists():
            keep_render.meter(session_id, {"compaction_discarded_producer_running": why, **numbers})
            return False
        k_full = cut - offset + old_k if swapped else cut - offset
        note_blocks, note_keys, tips = _note(session, summarized)
        conversation = list(request.handoff.conversation)
        with keep_render.locked_state(session_id) as state:
            state["compaction"] = {
                "k": k_full,
                "block": block,
                "at": timezone.now().isoformat(),
                "why": why,
            }
            state.setdefault("notes", []).append(
                {
                    "after_item": keep_render.item_id(conversation[-1]),
                    "blocks": note_blocks,
                    "picture_keys": note_keys,
                    "tips": tips,
                    "at": timezone.now().isoformat(),
                }
            )
            state.setdefault("summaries", []).append(
                {
                    "why": why,
                    "at": timezone.now().isoformat(),
                    "cut_full_message": k_full,
                    "messages_before": len(sent),
                    "messages_summarized": cut,
                    "input_before": numbers["input"],
                    "tokens_before_last_turn": before_tokens,
                    "texts": texts,
                    "numbers": numbers,
                    "note_tips": tips,
                    "note_pictures": len(note_keys),
                }
            )
            state["tips_fresh_from"] = timezone.now().isoformat()
            state["tips_given"] = tips
        keep_render.meter(
            session_id,
            {
                "compaction": why,
                "cut": cut,
                "messages": len(sent),
                "seconds": round(seconds, 1),
                **numbers,
            },
        )
        return True
    finally:
        keep_render.current_session.reset(token)


def _owner_wrote_since(session: Session, since: str | None) -> bool:
    if not since:
        return False
    return session.messages.filter(role=Message.Role.USER, created_at__gt=since).exists()


def before_turn(session: Session, request: TurnRequest) -> None:
    """Trigger A: the last turn's input passed the safety line."""
    if not settings.KEEP_EVERYTHING:
        return
    last = (
        ModelCall.objects.filter(
            session=session, purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED
        )
        .order_by("created_at")
        .last()
    )
    if last is None or (last.input_tokens or 0) < settings.COMPACT_AT_TOKENS:
        return
    saved = keep_render.state(str(session.pk))
    if saved.get("a_done_after") == last.pk:
        return
    with keep_render.locked_state(str(session.pk)) as state:
        state["a_done_after"] = last.pk
        state["last_input"] = last.input_tokens
    compact(session, request, "A")


@shared_task(acks_late=False)
def compact_when_idle(session_id: str) -> None:
    """Trigger B."""
    session = Session.objects.get(pk=session_id)
    if session.producer_running:
        return
    last = (
        ModelCall.objects.filter(
            session=session, purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED
        )
        .order_by("created_at")
        .last()
    )
    if last is None:
        return
    if timezone.now() - last.created_at < timedelta(seconds=settings.COMPACT_IDLE_SECONDS - 5):
        return
    if session.messages.filter(role=Message.Role.USER, created_at__gt=last.created_at).exists():
        return
    if SceneStep.objects.filter(tool_call__session=session, finished_at__isnull=True).exists():
        return
    saved = keep_render.state(session_id)
    if saved.get("b_done_after") == last.pk:
        return
    with keep_render.locked_state(session_id) as state:
        state["b_done_after"] = last.pk
        state["b_started"] = timezone.now().isoformat()
        state["last_input"] = last.input_tokens
    copies = 2 if not saved.get("extra_copies_done") else 0
    done = compact(session, turn_request(session), "B", extra_copies=copies)
    if done and copies:
        with keep_render.locked_state(session_id) as state:
            state["extra_copies_done"] = True
