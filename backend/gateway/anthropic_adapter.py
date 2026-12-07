"""Run a Producer turn through the Anthropic Messages API."""

import base64
import logging
from collections.abc import Iterator, Sequence
from time import sleep
from typing import Any, cast

import anthropic
import httpx2
from anthropic.types import Message, MessageParam, ToolParam
from django.conf import settings
from openai.lib._pydantic import to_strict_json_schema

from adforge.retry import OutsideServiceDown, retry_after

from . import catalog, keep_render
from .catalog import CLAUDE_MAX_OUTPUT_TOKENS
from .types import (
    LoadedImage,
    ModelRequestFailed,
    Said,
    Shown,
    StepFinished,
    ToolRequest,
    ToolSpec,
    Turn,
    TurnReply,
    TurnRequest,
    UnusableReply,
)

logger = logging.getLogger(__name__)

# Marks the first tool call even on a turn where Claude wrote no thinking.
_TURN_MARK = {"type": "claude_turn"}
_THINKING_BLOCKS = frozenset({"thinking", "redacted_thinking"})
_THINKING_BETA = "thinking-binding-controls-2026-08-01"
_STREAM_RETRY_DELAYS = (1, 2)
_TRANSIENT_API_ERRORS = (
    anthropic.APIConnectionError,
    anthropic.RateLimitError,
    anthropic.InternalServerError,
)


class AnthropicProvider:
    name = "anthropic"

    def __init__(self) -> None:
        self._client: anthropic.Anthropic | None = None

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        if self._client is None:
            if not settings.CLAUDE_API_KEY:
                raise ModelRequestFailed("Set CLAUDE_API_KEY to enable Claude Producer turns.")
            client = anthropic.Anthropic(
                api_key=settings.CLAUDE_API_KEY,
                base_url=settings.CLAUDE_API_BASE_URL,
                max_retries=2,
                timeout=900,
            )
            # The SDK merges ANTHROPIC_CUSTOM_HEADERS even with explicit credentials.
            # It has no opt-out, so clear that layer before the client can send requests.
            client._custom_headers = {}
            self._client = client
        keep = keep_render.current_session.get() if settings.KEEP_EVERYTHING else None
        system: Any = request.instructions
        meta: keep_render.Rendered | None = None
        if keep:
            meta, messages = _keep_conversation(self._client, request, keep)
            system = keep_render.system_with_mark(request.instructions)
        else:
            messages = _conversation(request)
        started = keep_render.now()
        try:
            try:
                reply, mismatches = _ask(self._client, request, messages, system)
            except anthropic.BadRequestError as error:
                without_thinking = (
                    _keep_conversation(self._client, request, keep, with_thinking=False)[1]
                    if keep
                    else _conversation(request, with_thinking=False)
                )
                if messages == without_thinking or not _refused_thinking(error):
                    raise
                detail = "Claude refused replayed thinking; taking the turn again without it."
                logger.warning("%s", detail)
                if request.on_reasoning_dropped is not None:
                    request.on_reasoning_dropped(detail)
                reply, mismatches = _ask(self._client, request, without_thinking, system)
        except _TRANSIENT_API_ERRORS as error:
            if keep:
                keep_render.meter(keep, {"error": str(error)[:500], "at": started})
            raise OutsideServiceDown(str(error)) from error
        except anthropic.APIError as error:
            if keep:
                keep_render.meter(keep, {"error": str(error)[:500], "at": started})
            raise ModelRequestFailed(str(error)) from error
        if keep and meta is not None:
            _record_meter(keep, request, reply, mismatches, meta, messages, system, started)
        logger.info("Claude turn on %s reported %d thinking mismatches", request.model, mismatches)
        return _read_turn(request, reply, mismatches)


def _ask(
    client: anthropic.Anthropic,
    request: TurnRequest,
    messages: list[dict[str, Any]],
    system: Any = None,
) -> tuple[Message, int]:
    # Only a failure while consuming an open stream raises OutsideServiceDown here.
    # The SDK owns opening retries and raises its own exceptions when those run out.
    for delay in _STREAM_RETRY_DELAYS:
        try:
            return _ask_once(client, request, messages, system)
        except OutsideServiceDown as error:
            sleep(min(max(delay, error.retry_after or 0), settings.LONGEST_RETRY_WAIT_SECONDS))
    return _ask_once(client, request, messages, system)


def _ask_once(
    client: anthropic.Anthropic,
    request: TurnRequest,
    messages: list[dict[str, Any]],
    system: Any = None,
) -> tuple[Message, int]:
    betas = _THINKING_BETA
    if any(
        block.get("type") == "compaction"
        for message in messages[:1]
        for block in message["content"]
    ):
        betas += "," + keep_render.COMPACT_BETA
    with client.messages.stream(
        model=request.model,
        max_tokens=CLAUDE_MAX_OUTPUT_TOKENS,
        system=system if system is not None else request.instructions,
        messages=cast(list[MessageParam], messages),
        tools=[_tool(spec) for spec in request.tools],
        thinking={"type": "adaptive"},
        output_config={"effort": "medium"},
        extra_headers={"anthropic-beta": betas},
    ) as stream:
        try:
            # The SDK keeps unknown fields on events but doesn't accumulate them from deltas.
            transformations = None
            for event in stream:
                if event.type == "message_delta":
                    extra = event.model_extra or {}
                    delta_extra = event.delta.model_extra or {}
                    transformations = extra.get(
                        "input_transformations",
                        delta_extra.get("input_transformations", transformations),
                    )
            reply = stream.get_final_message()
        except (httpx2.TransportError, *_TRANSIENT_API_ERRORS) as error:
            raise OutsideServiceDown(str(error), retry_after(stream.response.headers)) from error
        except anthropic.APIError as error:
            # The HTTP status may be 200 when the API reports an error as a stream event.
            if _error_body(error).get("type") in (
                "overloaded_error",
                "api_error",
                "rate_limit_error",
            ):
                raise OutsideServiceDown(
                    str(error), retry_after(stream.response.headers)
                ) from error
            raise
        except AssertionError as error:
            # The SDK has no message to return when the stream ends before message_start.
            raise UnusableReply(
                f"{request.model}'s stream ended without a message",
                input_tokens=0,
                output_tokens=0,
            ) from error
    if transformations is None:
        transformations = (reply.model_extra or {}).get("input_transformations")
    return reply, _count_mismatches(transformations)


def _count_mismatches(transformations: object) -> int:
    if not isinstance(transformations, list):
        return 0
    return sum(
        isinstance(entry, dict)
        and entry.get("type") in ("thinking_dropped", "thinking_mismatch_allowed")
        and str(entry.get("reason")).endswith("_binding_mismatch")
        for entry in transformations
    )


def _error_body(error: anthropic.APIError) -> dict[str, Any]:
    body = error.body
    if isinstance(body, dict):
        if isinstance(detail := body.get("error"), dict):
            return detail
        return body
    return {}


def _refused_thinking(error: anthropic.BadRequestError) -> bool:
    detail = str(_error_body(error).get("message", error.message)).lower()
    return "thinking" in detail and any(
        phrase in detail
        for phrase in (
            "signature",
            "bound to a different conversation",
            "thinking blocks cannot be modified",
            "thinking or redacted_thinking blocks",
        )
    )


def _read_turn(request: TurnRequest, reply: Message, mismatches: int) -> TurnReply:
    usage = reply.usage
    read = usage.cache_read_input_tokens or 0
    written = usage.cache_creation_input_tokens or 0
    total_in = (usage.input_tokens or 0) + read + written
    output = usage.output_tokens or 0

    def unusable(why: str) -> UnusableReply:
        return UnusableReply(
            f"{request.model}'s turn for {request.purpose} can't be used: {why}",
            input_tokens=total_in,
            output_tokens=output,
            cached_tokens=read,
            cache_write_tokens=written,
            thinking_mismatches=mismatches,
        )

    if reply.stop_reason == "refusal":
        category = reply.stop_details.category if reply.stop_details else None
        raise unusable(f"it refused (category: {category or 'unknown'})")
    if reply.stop_reason not in ("end_turn", "tool_use", "stop_sequence"):
        raise unusable(f"it stopped before the end ({reply.stop_reason})")

    says, calls, thinking = [], [], []
    for block in reply.content:
        if block.type == "thinking":
            thinking.append(
                {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
            )
        elif block.type == "redacted_thinking":
            thinking.append({"type": "redacted_thinking", "data": block.data})
        elif block.type == "text":
            says.append(block.text)
        elif block.type == "tool_use":
            if not isinstance(block.input, dict):
                raise unusable(f"its arguments for {block.name} aren't a JSON object")
            calls.append(ToolRequest(call_id=block.id, tool=block.name, arguments=block.input))
    if reply.stop_reason == "tool_use" and not calls:
        raise unusable("it stopped for a tool call without giving one")
    text = "\n\n".join(says).strip()
    if not (text or calls):
        raise unusable("it gave no words or tool calls")
    return TurnReply(
        turn=Turn(
            says=text,
            calls=tuple(calls),
            reasoning_items=tuple(thinking or [_TURN_MARK]) if calls else (),
        ),
        input_tokens=total_in,
        output_tokens=output,
        cached_tokens=read,
        cache_write_tokens=written,
        thinking_mismatches=mismatches,
    )


def _tool(spec: ToolSpec) -> ToolParam:
    # Claude limits strict tools to 20 per request. The Producer validates its calls itself.
    return {
        "name": spec.name,
        "description": spec.description,
        "input_schema": to_strict_json_schema(spec.arguments),
    }


def _with_pictures(
    text: str, pictures: Sequence[Shown], images: Iterator[LoadedImage]
) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = [{"type": "text", "text": text or "(empty)"}]
    for picture in pictures:
        image = next(images)
        assert (image.label, image.key) == (picture.label, picture.key)
        blocks.extend(
            [
                {"type": "text", "text": image.label},
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": image.media_type,
                        "data": base64.b64encode(image.data).decode("ascii"),
                    },
                },
            ]
        )
    return blocks


def _conversation(request: TurnRequest, *, with_thinking: bool = True) -> list[dict[str, Any]]:
    """Put a turn's calls together and give their results back in a single user message."""
    images = iter(request.images)
    messages: list[dict[str, Any]] = []
    pending_results: list[dict[str, Any]] = []

    def add(role: str, blocks: list[dict[str, Any]]) -> None:
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})

    def flush_results() -> None:
        if pending_results:
            add("user", pending_results.copy())
            pending_results.clear()

    for each in request.handoff.conversation:
        if isinstance(each, Said):
            flush_results()
            add(
                "user" if each.by == "user" else "assistant",
                _with_pictures(each.text, each.pictures, images),
            )
            continue
        if isinstance(each, StepFinished):
            flush_results()
            add("user", _with_pictures(f"[System note] {each.text}", each.pictures, images))
            continue

        thinking = (
            [item for item in each.reasoning if item.get("type") in _THINKING_BLOCKS]
            if with_thinking
            else []
        )
        use = {"type": "tool_use", "id": each.call_id, "name": each.tool, "input": each.arguments}
        if each.reasoning:
            flush_results()
        if messages and messages[-1]["role"] == "assistant":
            # When the Producer spoke on this turn, its words are already here.
            messages[-1]["content"] = thinking + messages[-1]["content"] + [use]
        else:
            add("assistant", thinking + [use])
        pending_results.append(
            {
                "type": "tool_result",
                "tool_use_id": each.call_id,
                "content": _with_pictures(each.result, each.pictures, images),
            }
        )

    flush_results()
    if messages:
        messages[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
    if request.handoff.snapshot:
        add("user", [{"type": "text", "text": f"[System note] {request.handoff.snapshot}"}])
    if not messages or messages[0]["role"] != "user":
        messages.insert(0, {"role": "user", "content": [{"type": "text", "text": "(start)"}]})
    return messages


def _keep_conversation(
    client: anthropic.Anthropic,
    request: TurnRequest,
    session_id: str,
    *,
    with_thinking: bool = True,
) -> tuple[keep_render.Rendered, list[dict[str, Any]]]:
    """Prototype: the conversation with nothing earlier changed, pictures by file id, the
    saved summary in place of what it replaced, and the cache marks (see keep_render)."""
    meta = keep_render.render(request, client, with_thinking=with_thinking)
    messages = meta.messages
    saved = keep_render.state(session_id)
    end = keep_render.shifted(meta.end, meta.swapped)
    previous = keep_render.shifted(saved.get("prev_end"), meta.swapped)
    if previous is not None and previous != end:
        keep_render.mark(messages, previous)
    keep_render.mark(messages, end)
    if request.handoff.snapshot:
        block = {"type": "text", "text": f"[System note] {request.handoff.snapshot}"}
        if messages and messages[-1]["role"] == "user":
            messages[-1]["content"].append(block)
        else:
            messages.append({"role": "user", "content": [block]})
    return meta, messages


def _record_meter(
    session_id: str,
    request: TurnRequest,
    reply: Message,
    mismatches: int,
    meta: keep_render.Rendered,
    messages: list[dict[str, Any]],
    system: Any,
    started: float,
) -> None:
    usage = reply.usage
    fresh = usage.input_tokens or 0
    read = usage.cache_read_input_tokens or 0
    written = usage.cache_creation_input_tokens or 0
    total = fresh + read + written
    with keep_render.locked_state(session_id) as saved:
        before = saved.get("last_started")
        saved["last_started"] = started
        saved["prev_end"] = list(meta.end) if meta.end else None
        saved["steps"] = saved.get("steps", 0) + 1
        step = saved["steps"]
    body = {"system": system, "messages": messages, "tools": [_tool(t) for t in request.tools]}
    keep_render.meter(
        session_id,
        {
            "step": step,
            "at": started,
            "seconds_since_previous": round(started - before, 1) if before else None,
            "pictures": meta.pictures_sent,
            "messages": len(messages),
            "fresh": fresh,
            "read": read,
            "written": written,
            "input": total,
            "share_read": round(read / total, 3) if total else 0,
            "output": usage.output_tokens or 0,
            "cost": float(
                catalog.cost_usd(
                    request.model,
                    total,
                    usage.output_tokens or 0,
                    cached_tokens=read,
                    cache_write_tokens=written,
                )
            ),
            "thinking_mismatches": mismatches,
            "request_mb": keep_render.request_megabytes(body),
            "swapped": meta.swapped,
            "seconds": round(keep_render.now() - started, 1),
        },
    )
