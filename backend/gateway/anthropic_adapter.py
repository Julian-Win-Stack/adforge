"""The Producer's turns on Claude, for a test beside the prototype (not for main).

Same TurnRequest in, same TurnReply out as OpenAIProvider.take_turn. Every other model call
stays on OpenAI. Chosen for the Producer when settings.PRODUCER_ON_CLAUDE is set.
"""

import base64
import logging
import os
from collections.abc import Iterator, Sequence
from decimal import Decimal
from typing import Any

import anthropic
from openai.lib._pydantic import to_strict_json_schema

from adforge.retry import OutsideServiceDown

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


def _marks() -> tuple[int | None, int | None]:
    """The loop's marker places for this turn (agents/steady_pictures.py), if it set any."""
    from agents.steady_pictures import cache_marks

    return cache_marks.get()


CLAUDE_MODEL = "claude-opus-5-5"
# US dollars per million tokens: input, output, cache read, cache write (5 minutes).
_PRICES = (Decimal("4"), Decimal("20"), Decimal("0.20"), Decimal("5"))
# Marks a turn's first call even when Claude wrote no thinking block, so turns stay apart.
_TURN_MARK = {"type": "claude_turn"}
_WORTH_RETRYING = (
    anthropic.APIConnectionError,
    anthropic.RateLimitError,
    anthropic.InternalServerError,
)


class AnthropicProvider:
    name = "anthropic"

    def __init__(self) -> None:
        # The session's own ANTHROPIC_BASE_URL points elsewhere: name the API outright.
        self._client = anthropic.Anthropic(
            api_key=os.environ.get("CLAUDE_API_KEY") or os.environ.get("ANTHROPIC_API_KEY"),
            base_url="https://api.anthropic.com",
            max_retries=2,
            timeout=900,
        )

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        messages = _conversation(request, with_thinking=True)
        try:
            try:
                reply = self._ask(request, messages)
            except anthropic.BadRequestError as error:
                if "thinking" not in str(error):
                    raise
                logger.warning("CLAUDE_THINKING_DROPPED: %s", error)
                if request.on_reasoning_dropped is not None:
                    request.on_reasoning_dropped(f"Claude refused replayed thinking: {error}")
                reply = self._ask(request, _conversation(request, with_thinking=False))
        except _WORTH_RETRYING as error:
            raise OutsideServiceDown(str(error)) from error
        except anthropic.APIError as error:
            raise ModelRequestFailed(str(error)) from error

        usage = reply.usage
        fresh = usage.input_tokens or 0
        read = usage.cache_read_input_tokens or 0
        written = usage.cache_creation_input_tokens or 0
        out = usage.output_tokens or 0
        cost = (
            fresh * _PRICES[0] + out * _PRICES[1] + read * _PRICES[2] + written * _PRICES[3]
        ) / 1_000_000
        logger.warning(
            "CLAUDE_TURN stop=%s in=%s read=%s written=%s out=%s cost=%s",
            reply.stop_reason,
            fresh,
            read,
            written,
            out,
            cost,
        )
        total_in = fresh + read + written

        def unusable(why: str) -> UnusableReply:
            return UnusableReply(
                f"{CLAUDE_MODEL}'s turn for {request.purpose} can't be used: {why}",
                input_tokens=total_in,
                output_tokens=out,
            )

        if reply.stop_reason == "refusal":
            logger.warning("CLAUDE_REFUSAL %s", reply.stop_details)
            raise unusable(f"it refused ({reply.stop_details})")
        if reply.stop_reason == "max_tokens":
            raise unusable("it stopped before the end (max_tokens)")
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
        return TurnReply(
            turn=Turn(
                says="\n\n".join(says).strip(),
                calls=tuple(calls),
                reasoning_items=tuple(thinking or [_TURN_MARK]) if calls else (),
            ),
            input_tokens=total_in,
            output_tokens=out,
            cost_usd=cost,
            cached_tokens=read,
            cache_write_tokens=written,
        )

    def _ask(self, request: TurnRequest, messages: list[dict[str, Any]]) -> Any:
        with self._client.messages.stream(
            model=CLAUDE_MODEL,
            max_tokens=64000,
            # Marker 1: tools and instructions, the same for every chat.
            system=[
                {
                    "type": "text",
                    "text": request.instructions,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=messages,  # type: ignore[arg-type]
            tools=[_tool(spec) for spec in request.tools],  # type: ignore[misc]
            output_config={"effort": "medium"},
        ) as stream:
            return stream.get_final_message()


def _tool(spec: ToolSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "description": spec.description,
        "input_schema": to_strict_json_schema(spec.arguments),
        # Not strict: the API allows at most 20 strict tools and the Producer has 47.
        # Our own code checks every call's arguments, as it does for GPT.
    }


def _image(image: LoadedImage) -> dict[str, Any]:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": image.media_type,
            "data": base64.b64encode(image.data).decode("ascii"),
        },
    }


def _with_pictures(
    text: str, pictures: Sequence[Shown], images: Iterator[LoadedImage]
) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = [{"type": "text", "text": text or "(empty)"}]
    for picture in pictures:
        image = next(images)
        assert (image.label, image.key) == (picture.label, picture.key)
        blocks += [{"type": "text", "text": image.label}, _image(image)]
    return blocks


def _conversation(
    request: TurnRequest,
    *,
    with_thinking: bool,
    marks: tuple[int | None, int | None] | None = None,
) -> list[dict[str, Any]]:
    """The conversation as Claude takes it. A turn's calls go in one assistant message, its
    thinking first; their results in one user message. A turn starts at a call that carries
    reasoning; calls after it without reasoning belong to the same turn. What the system says
    (OpenAI's developer role) is a user message marked as the system's."""
    images = iter(request.images)
    messages: list[dict[str, Any]] = []

    def add(role: str, blocks: list[dict[str, Any]], new_message: bool = False) -> None:
        if messages and messages[-1]["role"] == role and not new_message:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})

    pending_results: list[dict[str, Any]] = []
    # The last block of each conversation item, for the markers.
    last_block: list[dict[str, Any]] = []

    def flush_results() -> None:
        if pending_results:
            add("user", list(pending_results))
            pending_results.clear()

    for each in request.handoff.conversation:
        if isinstance(each, Said):
            flush_results()
            role = "user" if each.by == "user" else "assistant"
            blocks = _with_pictures(each.text, each.pictures, images)
            add(role, blocks)
            last_block.append(blocks[-1])
            continue
        if isinstance(each, StepFinished):
            flush_results()
            blocks = _with_pictures(f"[System note] {each.text}", each.pictures, images)
            add("user", blocks)
            last_block.append(blocks[-1])
            continue
        # A tool use.
        starts_turn = bool(each.reasoning)
        thinking = [
            item for item in each.reasoning if item.get("type") in ("thinking", "redacted_thinking")
        ]
        thinking = thinking if with_thinking else []
        use = {"type": "tool_use", "id": each.call_id, "name": each.tool, "input": each.arguments}
        last = messages[-1] if messages else None
        if not starts_turn and last is not None and last["role"] == "assistant":
            # Another call of the same turn.
            last["content"].append(use)
        elif (
            starts_turn and not pending_results and last is not None and last["role"] == "assistant"
        ):
            # The turn's words are already there: its thinking goes first, its call after.
            last["content"] = thinking + last["content"] + [use]
        else:
            flush_results()
            messages.append({"role": "assistant", "content": thinking + [use]})
        result: list[dict[str, Any]] = _with_pictures(each.result, each.pictures, images)
        block = {"type": "tool_result", "tool_use_id": each.call_id, "content": result}
        pending_results.append(block)
        last_block.append(block)
    flush_results()
    # Marker 2: the picture frontier, the last block before the first item (after the page
    # read) that shows pictures, as it stood before this turn's clean-up: a clean-up only
    # edits items from there on. Marker 3: where the previous request's conversation ended.
    frontier, previous_end = marks if marks is not None else _marks()
    places = {frontier - 1 if frontier is not None else None, previous_end}
    for index in places:
        if index is not None and 0 <= index < len(last_block) - 1:
            last_block[index]["cache_control"] = {"type": "ephemeral"}
    # Marker 4: everything so far is the same next turn: cache up to here.
    if messages:
        messages[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
    if request.handoff.snapshot:
        add("user", [{"type": "text", "text": f"[System note] {request.handoff.snapshot}"}])
    if not messages or messages[0]["role"] != "user":
        messages.insert(0, {"role": "user", "content": [{"type": "text", "text": "(start)"}]})
    return messages
