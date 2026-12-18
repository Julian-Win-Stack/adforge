"""Run a Producer turn through the Anthropic Messages API."""

import base64
import hashlib
import io
import json
import logging
import random
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from time import monotonic, sleep
from typing import Any, cast

import anthropic
import httpx2
import jiter
import PIL.Image
from anthropic.types import (
    AnthropicBetaParam,
    CacheControlEphemeralParam,
    Message,
    MessageParam,
    RawMessageStreamEvent,
    TextBlockParam,
    ToolParam,
)
from anthropic.types.beta import (
    BetaCompactionConfigParam,
    BetaMessage,
    BetaMessageParam,
    BetaOutputConfigParam,
    BetaThinkingConfigAdaptiveParam,
    BetaToolParam,
)
from django.conf import settings
from openai.lib._pydantic import to_strict_json_schema

from adforge.retry import OutsideServiceDown, retry_after
from jobs.picture_rules import split_picture_answer

from .catalog import CLAUDE_MAX_OUTPUT_TOKENS
from .claude_files import file_ids_for
from .types import (
    OPENAI_COMPACTION,
    ChatTooLong,
    Happened,
    Image,
    LoadedImage,
    ModelRequestFailed,
    RefusedForMoney,
    Said,
    Shown,
    StepFinished,
    Summary,
    ToolInputSoFar,
    ToolRequest,
    ToolSpec,
    Turn,
    TurnReply,
    TurnRequest,
    UnusableReply,
)

logger = logging.getLogger(__name__)

# Claude through the Anthropic API, or through Amazon Bedrock when a Bedrock key is set.
type _Client = anthropic.Anthropic | anthropic.AnthropicBedrockMantle
# Kept apart from the module's name, which tests replace with a factory.
_BEDROCK_CLIENT = anthropic.AnthropicBedrockMantle
# Bedrock's global door is bedrock-runtime in the region, reached as a plain Anthropic client.
_GLOBAL_HOST_PREFIX = "bedrock-runtime."
_BEDROCK_DOORS = ("regional", "global")

# Marks the first tool call even on a turn where Claude wrote no thinking.
_TURN_MARK = {"type": "claude_turn"}
_THINKING_BLOCKS = frozenset({"thinking", "redacted_thinking"})
_THINKING_BETA = "thinking-binding-controls-2026-08-01"
_COMPACTION_BETA = "compact-2026-09-04"
_SUMMARY_MAX_OUTPUT_TOKENS = 32_000
_CACHE_CONTROL: CacheControlEphemeralParam = {"type": "ephemeral"}
_STREAM_RETRY_DELAYS = (1, 2)
# Waits between asking an overloaded Bedrock again, in a chat that waits it out; the last
# repeats until CLAUDE_OVERLOAD_WAIT_SECONDS have passed.
_OVERLOAD_WAITS = (10.0, 20.0, 40.0, 60.0)
# Kept apart from `sleep` and `monotonic` so tests can put the wait on a clock of their own.
_overload_clock = monotonic
_overload_sleep = sleep
_TRANSIENT_API_ERRORS = (
    anthropic.APIConnectionError,
    anthropic.RateLimitError,
    anthropic.InternalServerError,
)
# Failures of Bedrock itself, after the SDK's own retries: any API error, a broken stream,
# or the connection under it. Not Claude's own answer (UnusableReply) and not our code.
_BEDROCK_FAILURES = (anthropic.APIError, OutsideServiceDown, httpx2.TransportError)
_TRANSIENT_ERROR_TYPES = ("overloaded_error", "api_error", "rate_limit_error")


@dataclass(frozen=True)
class SummaryReply:
    block: dict[str, Any]
    fresh: int
    read: int
    written: int
    output_tokens: int


class AnthropicProvider:
    name = "anthropic"

    def __init__(self) -> None:
        self._client: _Client | None = None
        self._direct: anthropic.Anthropic | None = None
        self._global: anthropic.Anthropic | None = None

    def _sdk(self) -> _Client:
        if self._client is None and settings.CLAUDE_BEDROCK_API_KEY:
            # Bedrock has no Files API: pictures go inline (_picture_sources).
            self._client = anthropic.AnthropicBedrockMantle(
                api_key=settings.CLAUDE_BEDROCK_API_KEY,
                aws_region=settings.CLAUDE_BEDROCK_REGION,
                max_retries=2,
                timeout=900,
            )
            self._client._custom_headers = {}
        if self._client is None:
            self._client = self._direct_sdk()
        return self._client

    def _direct_sdk(self) -> anthropic.Anthropic:
        if self._direct is None:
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
            self._direct = client
        return self._direct

    def _global_sdk(self) -> anthropic.Anthropic:
        """Bedrock's global door: the Anthropic Messages API on bedrock-runtime, on the same
        Bedrock key, where the global profile lets Amazon pick a region with room."""
        if self._global is None:
            client = anthropic.Anthropic(
                api_key=settings.CLAUDE_BEDROCK_API_KEY,
                base_url=f"https://{_GLOBAL_HOST_PREFIX}{settings.CLAUDE_BEDROCK_REGION}"
                ".amazonaws.com/anthropic",
                max_retries=2,
                timeout=900,
            )
            client._custom_headers = {}
            self._global = client
        return self._global

    def _door(self, name: str) -> _Client:
        return self._global_sdk() if name == "global" else self._sdk()

    def _routed[Reply](self, request: TurnRequest, call: Callable[[_Client], Reply]) -> Reply:
        """`call` on Bedrock's doors in order (CLAUDE_BEDROCK_DOORS), from the one the chat is
        on (`request.bedrock_door`), each next one asked when one is too busy; then on the
        direct API when the chat was moved there (`request.direct`) or every door is too busy
        for it now, unless the chat keeps to Bedrock (no `request.on_bedrock_busy`); or straight
        there when the first door failed in any other way, for a chat that may go
        (`request.on_bedrock_failed`). A chat that keeps to Bedrock and waits out an overload
        (`request.on_overload_wait`) asks every door again after growing waits. The request is
        the same on every route, its pictures inside it; only the client and the model's name
        differ."""
        if not _on_bedrock():
            return call(self._sdk())
        falls_back = bool(settings.CLAUDE_FALLBACK_TO_DIRECT and settings.CLAUDE_API_KEY)
        if falls_back and request.direct:
            return call(self._direct_sdk())
        try:
            return self._on_doors(request, call)
        except _EveryDoorBusy as every:
            busy = every.busy
        except _BEDROCK_FAILURES as error:
            # Any other failure of Bedrock itself, on the first door: a user's chat goes
            # straight to the direct API (Julian, Dec 17), the other doors not tried.
            if not falls_back or request.on_bedrock_failed is None:
                raise
            return self._direct_instead(call, error, request.on_bedrock_failed, "failed")
        if not falls_back or request.on_bedrock_busy is None:
            return _waiting_out_overload(request, busy, lambda: self._on_doors(request, call))
        return self._direct_instead(call, busy, request.on_bedrock_busy, "is too busy")

    def _direct_instead[Reply](
        self,
        call: Callable[[_Client], Reply],
        bedrock_error: Exception,
        tell: Callable[[str], None],
        how: str,
    ) -> Reply:
        """`call` on the direct API after Bedrock was `how` (`bedrock_error`); told once it
        answered. When it fails too, `bedrock_error` goes up and the chat stays on Bedrock, as
        if there were no direct route."""
        logger.warning("Bedrock %s for Claude; asking the direct API: %s", how, bedrock_error)
        try:
            reply = call(self._direct_sdk())
        except Exception as direct_error:
            logger.warning("The direct API failed too after Bedrock %s", how, exc_info=True)
            # Our direct account out of money is its own news: every chat stops on it.
            if isinstance(direct_error, anthropic.APIError) and _out_of_money(direct_error):
                raise direct_error from None
            raise bedrock_error from None
        tell(str(bedrock_error))
        return reply

    def _on_doors[Reply](self, request: TurnRequest, call: Callable[[_Client], Reply]) -> Reply:
        """`call` on Bedrock's doors in order, the next one asked when one is too busy;
        _EveryDoorBusy, with the first door's error, when none could answer."""
        doors = _bedrock_doors(request.bedrock_door)
        busy: Exception | None = None
        for door in doors:
            try:
                reply = call(self._door(door))
            except Exception as error:
                # Only a busy first door sends the call on. A later door that fails in any
                # way (busy, or refusing the call: a profile not enabled) is passed over,
                # and the first door's overload stands, as if that door weren't there.
                if busy is None and not _door_busy(error, door):
                    raise
                if busy is not None and not isinstance(
                    error, (anthropic.APIError, OutsideServiceDown)
                ):
                    raise
                logger.warning("Bedrock's %s door couldn't answer Claude: %s", door, error)
                busy = busy or error
                continue
            if busy is not None and request.on_bedrock_door is not None:
                request.on_bedrock_door(door, str(busy))
            return reply
        assert busy is not None
        raise _EveryDoorBusy(busy)

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        try:
            reply, mismatches, cache_end = self._routed(
                request, lambda client: _take_with_recovery(client, request)
            )
        except _TRANSIENT_API_ERRORS as error:
            raise OutsideServiceDown(str(error)) from error
        except anthropic.APIError as error:
            if (too_long := _over_the_input_limit(error)) is not None:
                tokens, limit = too_long
                raise ChatTooLong(str(error), tokens=tokens, limit=limit) from error
            if _out_of_money(error):
                raise RefusedForMoney(str(error), service="Claude") from error
            raise ModelRequestFailed(str(error)) from error
        logger.info("Claude turn on %s reported %d thinking mismatches", request.model, mismatches)
        return _read_turn(request, reply, mismatches, cache_end)

    def summarize(self, request: TurnRequest, instructions: str) -> SummaryReply:
        thinking: BetaThinkingConfigAdaptiveParam = {"type": "adaptive"}
        output_config: BetaOutputConfigParam = {"effort": "medium"}
        compaction: BetaCompactionConfigParam = {"type": "summarize", "instructions": instructions}
        betas: list[AnthropicBetaParam] = [_THINKING_BETA, _COMPACTION_BETA]

        def ask(client: _Client, messages: list[dict[str, Any]]) -> BetaMessage:
            # Streamed: Claude reads the whole chat before it writes, and a silent request
            # that long is cut by the gateway in front of the API (a 504 after about 80 s).
            with client.beta.messages.stream(
                model=_model_id(request.model, client),
                max_tokens=_SUMMARY_MAX_OUTPUT_TOKENS,
                system=_marked_instructions(request.instructions),
                messages=cast(list[BetaMessageParam], messages),
                tools=cast(list[BetaToolParam], [_tool(spec) for spec in request.tools]),
                thinking=thinking,
                output_config=output_config,
                betas=betas,
                compaction=compaction,
            ) as stream:
                return stream.get_final_message()

        def summarize_on(client: _Client) -> BetaMessage:
            # One compaction per trigger. A transient error is retried after a later run.
            once = client.with_options(max_retries=0)
            # The SDK constructor also reloads environment headers when copying a client.
            once._custom_headers = {}
            reply, _ = _with_recovery(
                once,
                request,
                partial(ask, once),
                retrying="Claude refused replayed thinking in a summary request; "
                "asking for the summary again without it.",
            )
            return reply

        try:
            # One try by design: a summary is retried after a later run, never waited for.
            reply = self._routed(replace(request, on_overload_wait=None), summarize_on)
        except (httpx2.TransportError, *_TRANSIENT_API_ERRORS) as error:
            raise OutsideServiceDown(str(error)) from error
        except anthropic.APIError as error:
            # The HTTP status may be 200 when the API reports an error as a stream event.
            if _error_body(error).get("type") in _TRANSIENT_ERROR_TYPES:
                raise OutsideServiceDown(str(error)) from error
            if _out_of_money(error):
                raise RefusedForMoney(str(error), service="Claude") from error
            raise ModelRequestFailed(str(error)) from error

        usage = tuple(reply.usage.iterations) if reply.usage.iterations else (reply.usage,)
        fresh = sum(each.input_tokens or 0 for each in usage)
        read = sum(each.cache_read_input_tokens or 0 for each in usage)
        written = sum(each.cache_creation_input_tokens or 0 for each in usage)
        output = sum(each.output_tokens or 0 for each in usage)
        block = reply.content[0] if reply.content else None
        if (
            reply.stop_reason != "compaction"
            or block is None
            or block.type != "compaction"
            or not block.content
            or not block.signature
        ):
            raise UnusableReply(
                f"Claude stopped with {reply.stop_reason!r} without a signed summary.",
                input_tokens=fresh + read + written,
                output_tokens=output,
                cached_tokens=read,
                cache_write_tokens=written,
            )
        return SummaryReply(block.to_dict(), fresh, read, written, output)


def _take_with_recovery(client: _Client, request: TurnRequest) -> tuple[Message, int, str]:
    (reply, mismatches), cache_end = _with_recovery(
        client,
        request,
        lambda messages: _ask(client, request, messages),
        retrying="Claude refused replayed thinking; taking the turn again without it.",
    )
    return reply, mismatches, cache_end


def _with_recovery[Reply](
    client: _Client,
    request: TurnRequest,
    ask: Callable[[list[dict[str, Any]]], Reply],
    *,
    retrying: str,
) -> tuple[Reply, str]:
    """Ask once, again with every picture uploaded afresh when Claude lost one, and again
    without the replayed thinking when Claude refuses it (`retrying` says so)."""
    file_ids = {} if _on_bedrock() else file_ids_for(cast(anthropic.Anthropic, client), request)
    with_thinking = True
    replaced_file = False
    sources = _picture_sources(request, file_ids)
    messages, cache_end = _conversation(request, sources)
    while True:
        try:
            return ask(messages), cache_end
        except anthropic.APIError as error:
            if not replaced_file and _rejected_file_ids(error, file_ids.values()):
                file_ids = _replace_every_file(cast(anthropic.Anthropic, client), request, file_ids)
                replaced_file = True
                sources = _picture_sources(request, file_ids)
                messages, cache_end = _conversation(request, sources, with_thinking=with_thinking)
                continue
            if not (
                with_thinking
                and isinstance(error, anthropic.BadRequestError)
                and _refused_thinking(error)
            ):
                raise
            without_thinking, cache_end = _conversation(request, sources, with_thinking=False)
            if messages == without_thinking:
                raise
            logger.warning("%s", retrying)
            if request.on_reasoning_dropped is not None:
                request.on_reasoning_dropped(retrying)
            with_thinking = False
            messages = without_thinking


def _ask(
    client: _Client,
    request: TurnRequest,
    messages: list[dict[str, Any]],
) -> tuple[Message, int]:
    # Only a failure while consuming an open stream raises OutsideServiceDown here, or
    # tool input Claude streamed unchecked that can't be read (_UnreadableToolInput).
    # The SDK owns opening retries and raises its own exceptions when those run out.
    unreadable: list[_UnreadableToolInput] = []
    for delay in _STREAM_RETRY_DELAYS:
        try:
            return _ask_once(client, request, messages)
        except OutsideServiceDown as error:
            sleep(min(max(delay, error.retry_after or 0), settings.LONGEST_RETRY_WAIT_SECONDS))
        except _UnreadableToolInput as error:
            logger.warning("Asking Claude for the turn again: %s", error)
            unreadable.append(error)
            sleep(delay)
    try:
        return _ask_once(client, request, messages)
    except _UnreadableToolInput as error:
        # Every unreadable answer was billed: the turn's record counts them all.
        raise _UnreadableToolInput.adding(error, unreadable) from error


class _UnreadableToolInput(UnusableReply):
    """Claude's streamed answer can't be read: in practice a tool's input it streamed as
    written, unchecked, that isn't JSON (the SDK raises ValueError reading it). Asked again
    like a broken stream, then unusable."""

    @classmethod
    def adding(
        cls, last: _UnreadableToolInput, earlier: Sequence[_UnreadableToolInput]
    ) -> _UnreadableToolInput:
        every = [*earlier, last]
        return cls(
            str(last),
            input_tokens=sum(each.input_tokens for each in every),
            output_tokens=sum(each.output_tokens for each in every),
            cached_tokens=sum(each.cached_tokens for each in every),
            cache_write_tokens=sum(each.cache_write_tokens for each in every),
        )


class _InputsAsWritten:
    """Reads a turn's stream events and tells `tell` each tool call's input so far, a string
    being written cut where it stands. A failure here is logged, never the turn's."""

    def __init__(self, tell: Callable[[ToolInputSoFar], None]) -> None:
        self._tell = tell
        self._tools: dict[int, str] = {}
        self._written: dict[int, str] = {}

    def read(self, event: RawMessageStreamEvent) -> None:
        try:
            if event.type == "content_block_start" and event.content_block.type == "tool_use":
                self._tools[event.index] = event.content_block.name
                self._written[event.index] = ""
            elif (
                event.type == "content_block_delta"
                and event.delta.type == "input_json_delta"
                and event.index in self._tools
            ):
                self._written[event.index] += event.delta.partial_json
                self._tell_so_far(event.index, ended=False)
            elif event.type == "content_block_stop" and event.index in self._tools:
                self._tell_so_far(event.index, ended=True)
        except Exception:
            logger.warning("Couldn't tell a tool call's input as it arrived", exc_info=True)

    def _tell_so_far(self, index: int, *, ended: bool) -> None:
        written = self._written[index]
        so_far = (
            jiter.from_json(written.encode(), partial_mode="trailing-strings") if written else {}
        )
        if isinstance(so_far, dict):
            self._tell(ToolInputSoFar(tool=self._tools[index], arguments=so_far, ended=ended))


def _ask_once(
    client: _Client,
    request: TurnRequest,
    messages: list[dict[str, Any]],
) -> tuple[Message, int]:
    with client.messages.stream(
        model=_model_id(request.model, client),
        max_tokens=CLAUDE_MAX_OUTPUT_TOKENS,
        system=_marked_instructions(request.instructions),
        messages=cast(list[MessageParam], messages),
        tools=[_tool(spec) for spec in request.tools],
        thinking={"type": "adaptive"},
        output_config={"effort": "medium"},
        extra_headers={"anthropic-beta": _turn_betas(request)},
    ) as stream:
        inputs = (
            _InputsAsWritten(request.on_tool_input) if request.on_tool_input is not None else None
        )
        try:
            # The SDK keeps unknown fields on events but doesn't accumulate them from deltas.
            transformations = None
            for event in stream:
                if inputs is not None:
                    inputs.read(cast(RawMessageStreamEvent, event))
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
            if _error_body(error).get("type") in _TRANSIENT_ERROR_TYPES:
                raise OutsideServiceDown(
                    str(error), retry_after(stream.response.headers)
                ) from error
            raise
        except ValueError as error:
            # The SDK's reading of a tool's streamed input raises it. Its message ends with the
            # whole input, hidden boxes and all: kept out of logs and notices.
            why, _, _ = str(error).partition(". JSON:")
            usage = stream.current_message_snapshot.usage
            read = usage.cache_read_input_tokens or 0
            written = usage.cache_creation_input_tokens or 0
            raise _UnreadableToolInput(
                f"{request.model}'s streamed answer couldn't be read: {why}",
                input_tokens=(usage.input_tokens or 0) + read + written,
                output_tokens=usage.output_tokens or 0,
                cached_tokens=read,
                cache_write_tokens=written,
            ) from error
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


def _turn_betas(request: TurnRequest) -> str:
    if request.handoff.conversation and isinstance(request.handoff.conversation[0], Summary):
        return f"{_THINKING_BETA},{_COMPACTION_BETA}"
    return _THINKING_BETA


def _marked_instructions(instructions: str) -> str | list[TextBlockParam]:
    if not instructions:
        return ""
    return [{"type": "text", "text": instructions, "cache_control": _CACHE_CONTROL}]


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


# How Claude says our account is out of money (a 400 invalid_request_error): prepaid credits
# used up, a spend limit set in the Console (an account's or a workspace's), or the
# organisation's monthly tier limit. Asking again gets the same answer until it is topped up.
_SAYS_OUT_OF_MONEY = re.compile(
    r"credit balance is too low|reached your (specified )?(workspace )?API usage limits",
    re.IGNORECASE,
)


def _out_of_money(error: anthropic.APIError) -> bool:
    """Whether Claude refused the call because our account is out of money."""
    body = _error_body(error)
    details = body.get("details")
    if isinstance(details, dict) and details.get("error_code") == "enforced_spend_limit_reached":
        return True
    return bool(_SAYS_OUT_OF_MONEY.search(str(body.get("message", error.message))))


# Claude's 400 for a request over the model's input limit, e.g.
# "prompt is too long: 1012345 tokens > 1000000 maximum".
_OVER_THE_INPUT_LIMIT = re.compile(r"prompt is too long: (\d+) tokens > (\d+) maximum")


def _over_the_input_limit(error: anthropic.APIError) -> tuple[int, int] | None:
    """The request's tokens and the model's limit, when Claude refused it as too long."""
    if not isinstance(error, anthropic.BadRequestError):
        return None
    detail = str(_error_body(error).get("message", error.message))
    found = _OVER_THE_INPUT_LIMIT.search(detail)
    return (int(found[1]), int(found[2])) if found else None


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


def _replace_every_file(
    client: anthropic.Anthropic, request: TurnRequest, file_ids: dict[str, str]
) -> dict[str, str]:
    # Claude names one missing file per error, and after a key switch every saved id
    # belongs to the old account, so one round replaces all of them.
    if request.on_file_rejected is not None:
        request.on_file_rejected()
    return file_ids_for(client, request, replacing=frozenset(file_ids.values()))


def _rejected_file_ids(error: anthropic.APIError, sent: Iterable[str]) -> frozenset[str]:
    detail = str(_error_body(error).get("message", error.message))
    if not any(
        phrase in detail.lower()
        for phrase in (
            "not found",
            "could not find",
            "does not exist",
            "no longer exists",
            "expired",
        )
    ):
        return frozenset()
    return frozenset(sent).intersection(re.findall(r"\bfile_[\w-]+", detail))


def _read_turn(request: TurnRequest, reply: Message, mismatches: int, cache_end: str) -> TurnReply:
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
            cache_end=cache_end,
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
        cache_end=cache_end,
    )


def _tool(spec: ToolSpec) -> ToolParam:
    # Claude limits strict tools to 20 per request. The Producer validates its calls itself.
    tool: ToolParam = {
        "name": spec.name,
        "description": spec.description,
        "input_schema": to_strict_json_schema(spec.arguments),
    }
    if spec.streams_input and settings.LIVE_CARD_WORDS:
        # Claude sends the input as it is written, unchecked: _InputsAsWritten reads it, the
        # Producer validates the whole call as any other, and _UnreadableToolInput is asked
        # again.
        tool["eager_input_streaming"] = True
    return tool


def _with_pictures(
    text: str,
    pictures: Sequence[Shown],
    sources: Mapping[str, dict[str, Any]],
    *,
    guidance_last: bool = False,
) -> list[dict[str, Any]]:
    closing = ""
    if guidance_last and pictures:
        text, closing = split_picture_answer(text)
    blocks: list[dict[str, Any]] = [{"type": "text", "text": text or "(empty)"}]
    for picture in pictures:
        blocks.extend(
            [
                {"type": "text", "text": picture.label},
                {
                    "type": "image",
                    "source": sources[picture.key],
                },
            ]
        )
    if closing:
        blocks.append({"type": "text", "text": closing})
    return blocks


def _on_bedrock() -> bool:
    return bool(settings.CLAUDE_BEDROCK_API_KEY)


def _model_id(model: str, client: _Client) -> str:
    """Bedrock names Anthropic's models with an `anthropic.` prefix, and the global profile
    on its global door with a further `global.` prefix. The door is the client's address."""
    if str(client.base_url.host).startswith(_GLOBAL_HOST_PREFIX):
        return f"global.anthropic.{model}"
    return f"anthropic.{model}" if isinstance(client, _BEDROCK_CLIENT) else model


def _bedrock_doors(chat_door: str) -> tuple[str, ...]:
    """The Bedrock doors a call tries in order: CLAUDE_BEDROCK_DOORS, turned round to start
    at the chat's door when it is among them, so a chat on a later door still tries the
    first one when its own is busy."""
    named = [each.strip() for each in settings.CLAUDE_BEDROCK_DOORS.split(",") if each.strip()]
    if unknown := [each for each in named if each not in _BEDROCK_DOORS]:
        logger.warning("CLAUDE_BEDROCK_DOORS names unknown doors, left out: %s", unknown)
    doors = tuple(dict.fromkeys(each for each in named if each in _BEDROCK_DOORS))
    doors = doors or ("regional",)
    if chat_door not in doors:
        return doors
    start = doors.index(chat_door)
    return doors[start:] + doors[:start]


def _door_busy(error: BaseException, door: str) -> bool:
    """Whether a Bedrock door answered `error` as too busy: overloaded, or on the global door
    also a 503, which Amazon gives there for no capacity (today's door keeps its old reading
    of a 503, so with the global door off nothing changes)."""
    if door == "global" and _caused_by(error, 503):
        return True
    return _overloaded(error)


def _caused_by(error: BaseException, status: int) -> bool:
    seen: BaseException | None = error
    while seen is not None:
        if isinstance(seen, anthropic.APIStatusError) and seen.status_code == status:
            return True
        seen = seen.__cause__
    return False


def _overloaded(error: BaseException) -> bool:
    """Whether Claude's route answered `error`, or what caused it, as overloaded: an HTTP 529,
    or an overloaded error inside the stream."""
    if _caused_by(error, 529):
        return True
    seen: BaseException | None = error
    while seen is not None:
        if isinstance(seen, anthropic.APIError) and _error_body(seen).get("type") == (
            "overloaded_error"
        ):
            return True
        seen = seen.__cause__
    return False


def _waiting_out_overload[Reply](
    request: TurnRequest, busy: Exception, every_door: Callable[[], Reply]
) -> Reply:
    """After every Bedrock door was too busy (`busy`, the first door's error): when the chat
    waits it out (`request.on_overload_wait`), ask `every_door` again after growing waits,
    each with jitter, or as long as Bedrock said to wait, until CLAUDE_OVERLOAD_WAIT_SECONDS
    have passed. Any other error goes up at once; an overload that outlasts the wait, or a
    chat that doesn't wait, raises `busy` as it came."""
    told = request.on_overload_wait
    budget = settings.CLAUDE_OVERLOAD_WAIT_SECONDS
    if told is None or budget <= 0:
        raise busy
    started = _overload_clock()
    tries = 0
    while (left := budget - (_overload_clock() - started)) > 0:
        delay = _OVERLOAD_WAITS[min(tries, len(_OVERLOAD_WAITS) - 1)]
        delay *= 1 + random.uniform(0, settings.RETRY_JITTER_SHARE)
        said = _said_wait(busy)
        if said is not None:
            delay = max(delay, min(said, settings.LONGEST_RETRY_WAIT_SECONDS))
        tries += 1
        logger.warning(
            "Bedrock is overloaded for Claude; asking again in %.0f s (try %d): %s",
            min(delay, left),
            tries,
            busy,
        )
        _overload_sleep(min(delay, left))
        try:
            reply = every_door()
        except _EveryDoorBusy as again:
            busy = again.busy
            continue
        except Exception:
            _tell_wait(told, _overload_clock() - started, answered=False)
            raise
        _tell_wait(told, _overload_clock() - started, answered=True)
        return reply
    _tell_wait(told, _overload_clock() - started, answered=False)
    raise busy


class _EveryDoorBusy(Exception):
    """Every Bedrock door was too busy for a call; `busy` is the first door's error."""

    def __init__(self, busy: Exception) -> None:
        super().__init__(str(busy))
        self.busy = busy


def _tell_wait(told: Callable[[float, bool], None], seconds: float, *, answered: bool) -> None:
    """Tell how the wait went; a failure to record it never costs the turn Bedrock answered."""
    try:
        told(seconds, answered)
    except Exception:
        logger.exception("Couldn't record waiting %.0f s for an overloaded Bedrock", seconds)


def _said_wait(error: BaseException) -> float | None:
    """How long Claude's route said to wait (Retry-After), on `error` or what caused it."""
    seen: BaseException | None = error
    while seen is not None:
        if isinstance(seen, OutsideServiceDown) and seen.retry_after is not None:
            return seen.retry_after
        if isinstance(seen, anthropic.APIStatusError):
            return retry_after(seen.response.headers)
        seen = seen.__cause__
    return None


def _picture_sources(request: TurnRequest, file_ids: Mapping[str, str]) -> dict[str, Any]:
    """Each picture by its uploaded file, or sent inline where there is no Files API."""
    if not _on_bedrock():
        return {key: {"type": "file", "file_id": file_id} for key, file_id in file_ids.items()}
    return _inline_pictures(request.images, request.load_image)


# How many bytes of converted pictures each process keeps, newest used first: a chat sends
# the same pictures on every turn, and converting them again took seconds.
_INLINED_KEPT_BYTES = 32 * 1024 * 1024
_inlined_lately: OrderedDict[bytes, str] = OrderedDict()
_inline_lock = threading.Lock()


def _inline_pictures(
    images: Sequence[Image], load_image: Callable[[Image], LoadedImage] | None
) -> dict[str, Any]:
    """Pictures inside the request, as JPEG: Bedrock refuses a request over 32 MB, and a
    2048 px PNG is about five times the size of the same picture as JPEG."""
    sources: dict[str, Any] = {}
    for picture in images:
        if isinstance(picture, LoadedImage):
            image = picture
        else:
            assert load_image is not None
            image = load_image(picture)
        sources[picture.key] = {
            "type": "base64",
            "media_type": "image/jpeg",
            "data": _as_jpeg(image),
        }
    return sources


def sends_pictures_inline() -> bool:
    """Whether Claude's requests carry every picture inside them (Bedrock), not by file."""
    return _on_bedrock()


def request_bytes(history: Sequence[Happened], instructions: str, tools: Sequence[ToolSpec]) -> int:
    """About how many bytes a request carrying `history` takes besides its pictures' data:
    its words, thinking, tools and instructions, as JSON."""
    no_data = {
        picture.key: {"type": "base64", "media_type": "image/jpeg", "data": ""}
        for item in history
        for picture in item.pictures
    }
    messages, _ = _messages(history, no_data)
    request = {
        "system": instructions,
        "tools": [_tool(spec) for spec in tools],
        "messages": messages,
    }
    return len(json.dumps(request))


def inline_size(image: LoadedImage) -> int:
    """How many bytes `image` takes inside a request, as it is sent."""
    return len(_as_jpeg(image))


def jpeg_sent(image: LoadedImage) -> bytes:
    """The picture as JPEG at the same size: a JPEG as it is, anything else at quality 90,
    transparency on white."""
    if image.media_type == "image/jpeg":
        return image.data
    with PIL.Image.open(io.BytesIO(image.data)) as opened:
        opened.seek(0)
        picture = opened.convert("RGBA")
    flat = PIL.Image.new("RGB", picture.size, (255, 255, 255))
    flat.paste(picture, mask=picture.getchannel("A"))
    out = io.BytesIO()
    flat.save(out, format="JPEG", quality=90)
    return out.getvalue()


def _as_jpeg(image: LoadedImage) -> str:
    """The picture as base64 JPEG (`jpeg_sent`). The same picture gives the same bytes on
    every turn, so Claude's cache holds; kept per process, since a chat shows them on every
    turn. A turn's pictures come already as JPEG (`gateway.load_for_claude`)."""
    if image.media_type == "image/jpeg":
        return base64.b64encode(image.data).decode()
    marker = hashlib.sha256(image.data).digest()
    with _inline_lock:
        kept = _inlined_lately.get(marker)
        if kept is not None:
            _inlined_lately.move_to_end(marker)
            return kept
    encoded = base64.b64encode(jpeg_sent(image)).decode()
    with _inline_lock:
        _inlined_lately[marker] = encoded
        held = sum(len(data) for data in _inlined_lately.values())
        while held > _INLINED_KEPT_BYTES and _inlined_lately:
            _, dropped = _inlined_lately.popitem(last=False)
            held -= len(dropped)
    return encoded


def _conversation(
    request: TurnRequest, sources: Mapping[str, dict[str, Any]], *, with_thinking: bool = True
) -> tuple[list[dict[str, Any]], str]:
    return _messages(
        request.handoff.conversation,
        sources,
        previous_cache_end=request.previous_cache_end,
        with_thinking=with_thinking,
    )


def ends_with_the_user(history: Sequence[Happened]) -> bool:
    """Whether a request with this conversation would end with a user message, as Claude
    requires: it answers any other with a 400 ("must end with a user message")."""
    placeholder_ids: dict[str, dict[str, Any]] = {
        picture.key: {} for item in history for picture in item.pictures
    }
    messages, _ = _messages(history, placeholder_ids)
    return bool(messages[-1]["role"] == "user")


def summary_cut(
    history: Sequence[Happened], keep: int, *, allow_opening: bool = False
) -> int | None:
    """Find the first retained item using the same assistant grouping as a live turn."""
    starts: list[int] = []
    placeholder_ids: dict[str, dict[str, Any]] = {
        picture.key: {} for item in history for picture in item.pictures
    }
    _messages(history, placeholder_ids, assistant_starts=starts)
    if len(starts) > keep or (allow_opening and len(starts) == keep and starts[0] > 0):
        return starts[-keep]
    return None


def _messages(
    history: Sequence[Happened],
    sources: Mapping[str, dict[str, Any]],
    *,
    previous_cache_end: str = "",
    with_thinking: bool = True,
    assistant_starts: list[int] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Put a turn's calls together and give their results back in a single user message."""
    messages: list[dict[str, Any]] = []
    pending_results: list[dict[str, Any]] = []
    item_ends: list[tuple[str | None, dict[str, Any]]] = []

    def merges(role: str) -> bool:
        return bool(
            messages
            and messages[-1]["role"] == role
            and messages[-1]["content"][0]["type"] != "compaction"
        )

    def add(role: str, blocks: list[dict[str, Any]]) -> None:
        if merges(role):
            messages[-1]["content"].extend(blocks)
        else:
            if assistant_starts is not None and role == "assistant":
                assistant_starts.append(_index)
            messages.append({"role": role, "content": blocks})

    def flush_results() -> None:
        if pending_results:
            add("user", pending_results.copy())
            pending_results.clear()

    for _index, each in enumerate(history):
        if isinstance(each, Summary):
            if each.block.get("type") == OPENAI_COMPACTION:
                raise ModelRequestFailed("A GPT summary can only be replayed through OpenAI.")
            assert not messages and not pending_results
            messages.append({"role": "assistant", "content": [each.block.copy()]})
            continue
        if isinstance(each, Said):
            flush_results()
            blocks = _with_pictures(each.text, each.pictures, sources)
            add("user" if each.by == "user" else "assistant", blocks)
            item_ends.append((each.source_id, blocks[-1]))
            continue
        if isinstance(each, StepFinished):
            flush_results()
            blocks = _with_pictures(
                f"[System note] {each.text}", each.pictures, sources, guidance_last=True
            )
            add("user", blocks)
            item_ends.append((each.source_id, blocks[-1]))
            continue

        thinking = (
            [item for item in each.reasoning if item.get("type") in _THINKING_BLOCKS]
            if with_thinking
            else []
        )
        use = {"type": "tool_use", "id": each.call_id, "name": each.tool, "input": each.arguments}
        if each.reasoning:
            flush_results()
        if merges("assistant"):
            # When the Producer spoke on this turn, its words are already here.
            messages[-1]["content"] = thinking + messages[-1]["content"] + [use]
        else:
            add("assistant", thinking + [use])
        result = {
            "type": "tool_result",
            "tool_use_id": each.call_id,
            "content": _with_pictures(each.result, each.pictures, sources, guidance_last=True),
        }
        pending_results.append(result)
        item_ends.append((each.source_id, result))

    flush_results()
    cache_end = _mark_conversation(item_ends, previous_cache_end)
    has_summary = bool(history and isinstance(history[0], Summary))
    if not messages or (not has_summary and messages[0]["role"] != "user"):
        messages.insert(0, {"role": "user", "content": [{"type": "text", "text": "(start)"}]})
    return messages, cache_end


def _mark_conversation(
    item_ends: list[tuple[str | None, dict[str, Any]]], previous_cache_end: str
) -> str:
    if not item_ends:
        return ""
    source, last = item_ends[-1]
    current_cache_end = _cache_point(source, last)
    if previous_cache_end and previous_cache_end != current_cache_end:
        previous_source, _, _ = previous_cache_end.rpartition(":")
        matches = [
            block
            for source, block in item_ends[:-1]
            if (source or "") == previous_source
            and _cache_point(source, block) == previous_cache_end
        ]
        # A source can fall out of view after a summary. A caller without source IDs may
        # instead have several identical items. Never mark a different block in either case.
        if len(matches) == 1:
            matches[0]["cache_control"] = _CACHE_CONTROL
    last["cache_control"] = _CACHE_CONTROL
    return current_cache_end


def _cache_point(source: str | None, block: dict[str, Any]) -> str:
    digest = hashlib.sha256(json.dumps(block, sort_keys=True).encode()).hexdigest()
    return f"{source or ''}:{digest}"
