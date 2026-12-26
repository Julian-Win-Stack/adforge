import base64
import hashlib
import io
import json
import logging
import math
import re
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from typing import Any, cast

import httpx2
import jiter
import openai
import PIL.Image
from django.conf import settings
from openai.lib._pydantic import to_strict_json_schema
from openai.types import ImagesResponse
from openai.types.responses import (
    FunctionToolParam,
    Response,
    ResponseFunctionCallOutputItemListParam,
    ResponseInputImageContentParam,
    ResponseInputImageParam,
    ResponseInputMessageContentListParam,
    ResponseInputParam,
    ResponseStreamEvent,
)
from pydantic import BaseModel

from adforge.retry import OutsideServiceDown, first_of_several_tries, retry_after

from . import catalog
from .types import (
    OPENAI_COMPACTION,
    AnswerBrokeItsRules,
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    CompactionRefused,
    CompactionReply,
    GptProducerSettings,
    LoadedImage,
    ModelReply,
    ModelRequest,
    ModelRequestFailed,
    NotSetUp,
    Picture,
    PictureModeration,
    PictureQuality,
    RefusedForMoney,
    Said,
    Shown,
    StepFinished,
    Summary,
    ToolInputSoFar,
    ToolRequest,
    ToolSpec,
    ToolUse,
    Turn,
    TurnReply,
    TurnRequest,
    UnusableReply,
    broke_its_rules,
)

logger = logging.getLogger(__name__)

# Errors that may pass if we try again. Anything else (bad request, bad key) will not.
_WORTH_RETRYING = (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)
# What OpenAI answers with once the account's spend limit or quota is reached. It comes as a
# rate limit (429), but trying again in a few seconds gets the same answer.
_OUT_OF_MONEY_CODES = {"insufficient_quota", "billing_hard_limit_reached"}
# What the safety filter answers with: Azure's, for a picture and for text, and OpenAI's own
# for a picture (docs/adr/0012-legacy/real-api-replies.md).
_BLOCKED_CODES = {"content_policy_violation", "content_filter", "moderation_blocked"}
# Why an answer stopped before the end when the safety filter stopped what the model wrote.
_FILTERED = "content_filter"
# How Bedrock refuses reasoning or a summary another service sealed (seen Dec 26 2026).
_BEDROCK_REFUSED_SEALS: dict[tuple[str | None, str], str] = {
    ("validation_error", "invalid encrypted reasoning"): "reasoning",
    ("validation_error", "invalid encrypted summary"): "summary",
}
# Upright, the shape of the clips the portrait becomes.
_PORTRAIT_SIZE: Any = catalog.DRAW_SIZE


def _decode_tool_float(number: str) -> float | str:
    """Keep overflowing numeric arguments as JSON-safe text for tool validation."""
    value = float(number)
    return value if math.isfinite(value) else number


def _seconds_to_answer(purpose: str) -> float:
    """How long `purpose` may take to answer this try: a slow purpose's own time, a quick
    one's on a first try that is tried again after (catalog.ASKED_AGAIN_AFTER_SECONDS), or
    the usual."""
    if purpose in catalog.SLOW_ANSWER_SECONDS:
        return catalog.SLOW_ANSWER_SECONDS[purpose]
    if purpose in catalog.ASKED_AGAIN_AFTER_SECONDS and first_of_several_tries():
        return catalog.ASKED_AGAIN_AFTER_SECONDS[purpose]
    return catalog.ANSWER_SECONDS


class OpenAIProvider:
    name = "openai"

    def __init__(self) -> None:
        # The gateway does the retrying, so each attempt gets its own record.
        self._client = openai.OpenAI(
            api_key=settings.OPENAI_API_KEY,
            base_url=settings.OPENAI_BASE_URL or None,
            max_retries=0,
            timeout=catalog.ANSWER_SECONDS,
        )
        # Pictures are drawn on OpenAI's own servers, whichever answers the other calls.
        self._pictures_client = (
            openai.OpenAI(
                api_key=settings.OPENAI_PICTURES_KEY,
                base_url=settings.OPENAI_PICTURES_BASE_URL or None,
                max_retries=0,
                timeout=catalog.ANSWER_SECONDS,
            )
            if settings.OPENAI_PICTURES_KEY
            else None
        )
        # Our Azure copy of the picture model, which draws once OpenAI refuses for money.
        self._azure_pictures_client = (
            openai.OpenAI(
                api_key=settings.AZURE_PICTURES_KEY,
                base_url=settings.AZURE_PICTURES_BASE_URL,
                max_retries=0,
                timeout=catalog.ANSWER_SECONDS,
            )
            if settings.AZURE_PICTURES_KEY
            else None
        )

        # A second Azure account, in another region, for the models it names: those our
        # main account's region doesn't offer. Only beside the main Azure account, so its calls
        # are recorded, and their safety-filter blocks handled, as Azure's.
        self._second_azure_models = settings.AZURE_SECOND_MODELS
        self._second_azure_client = (
            openai.OpenAI(
                api_key=settings.AZURE_SECOND_KEY,
                base_url=settings.AZURE_SECOND_BASE_URL,
                max_retries=0,
                timeout=catalog.ANSWER_SECONDS,
            )
            if settings.AZURE_SECOND_KEY and settings.OPENAI_TEXT_ON_AZURE
            else None
        )

        # Staff's GPT Producer chats run on Amazon Bedrock while its key is set.
        self._bedrock_client = (
            openai.OpenAI(
                api_key=settings.OPENAI_BEDROCK_API_KEY,
                base_url=settings.OPENAI_BEDROCK_BASE_URL,
                max_retries=0,
                timeout=catalog.ANSWER_SECONDS,
            )
            if settings.OPENAI_BEDROCK_API_KEY
            else None
        )

    def _turn_client(self, request: TurnRequest, on_openai: bool) -> tuple[openai.OpenAI, str]:
        """The client an agent's turn is asked of, and the model's name there."""
        if not request.on_gpt_bedrock or on_openai:
            return self._text_client(on_openai, request.model), request.model
        if self._bedrock_client is None:
            raise NotSetUp("The chat runs on Amazon Bedrock, and OPENAI_BEDROCK_API_KEY is not set")
        return self._bedrock_client, catalog.BEDROCK_GPT_MODELS[request.model]

    def _text_client(self, on_openai: bool, model: str) -> openai.OpenAI:
        if not on_openai:
            if self._second_azure_client and model in self._second_azure_models:
                return self._second_azure_client
            return self._client
        if self._pictures_client is None:
            raise NotSetUp(
                "The text fallback needs OpenAI's own API, and OPENAI_API_KEY is not set"
            )
        return self._pictures_client

    def complete[Out: BaseModel](
        self, request: ModelRequest[Out], *, on_openai: bool = False
    ) -> ModelReply[Out]:
        try:
            raw = (
                self._text_client(on_openai, request.model)
                .with_options(timeout=_seconds_to_answer(request.purpose))
                .responses.with_raw_response.parse(
                    model=request.model,
                    instructions=request.instructions,
                    input=_input(request),
                    text_format=request.output,
                    tools=(
                        [{"type": "web_search"}]
                        if request.purpose in catalog.WEB_SEARCH_PURPOSES
                        else openai.omit
                    ),
                )
            )
        except openai.APITimeoutError as error:
            if request.purpose in catalog.SLOW_ANSWER_SECONDS:
                raise AnswerTookTooLong(str(error)) from error
            raise OutsideServiceDown(str(error)) from error
        except _WORTH_RETRYING as error:
            raise _down_or_out_of_money(error) from error
        except openai.APIError as error:
            if isinstance(error, openai.BadRequestError):
                refusal = _blocked_or(error)
                if refusal is not error:
                    raise refusal from error
            raise ModelRequestFailed(str(error)) from error
        # Read what we were billed before reading the answer, which can fail after billing.
        answer = json.loads(raw.text)
        usage = answer.get("usage") or {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        details = usage.get("input_tokens_details") or {}
        cached = int(details.get("cached_tokens") or 0)
        written = int(details.get("cache_write_tokens") or 0)
        searches = _web_searches(answer) if request.purpose in catalog.WEB_SEARCH_PURPOSES else 0
        _raise_if_filtered(
            answer,
            request.model,
            request.purpose,
            input_tokens,
            output_tokens,
            web_searches=searches,
        )
        try:
            output = raw.parse().output_parsed
        except ValueError as error:  # Includes pydantic's ValidationError for cut-off JSON.
            # Whole JSON that broke a rule of the output may be asked again; cut-off JSON isn't.
            unusable = AnswerBrokeItsRules if broke_its_rules(error) else UnusableReply
            raise unusable(
                f"{request.model} gave an answer for {request.purpose} that could not be "
                f"read: {error}",
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached,
                cache_write_tokens=written,
                web_searches=searches,
            ) from error
        if output is None:
            raise UnusableReply(
                f"{request.model} gave no usable answer for {request.purpose}",
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached,
                cache_write_tokens=written,
                web_searches=searches,
            )
        return ModelReply(
            output=output,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached,
            cache_write_tokens=written,
            web_searches=searches,
        )

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        cache_ends: list[_CacheEnd] | None = (
            [] if request.purpose == "produce" and settings.GPT_PRODUCER_CACHE_MARKS else None
        )
        items = _conversation(request, cache_ends=cache_ends)
        cache_end = _mark_conversation(cache_ends, request.previous_cache_end) if cache_ends else ""
        options = _reasoning()
        if request.purpose == "produce":
            options.update(store=False, include=["reasoning.encrypted_content"])
            kept = _gpt_settings_body(request)
            if kept_reasoning := kept.pop("reasoning", None):
                options.setdefault("reasoning", {}).update(kept_reasoning)
            if kept:
                # The Responses API accepts image options. This SDK has no named argument yet.
                options["extra_body"] = kept
        client, model = self._turn_client(request, on_openai)
        create = partial(
            _turn_response,
            client,
            request,
            model=model,
            instructions=request.instructions,
            tools=[_tool(spec) for spec in request.tools],
            **options,
        )
        try:
            answer, read_response = _ask_with_encrypted_recovery(request, on_openai, items, create)
        except _WORTH_RETRYING as error:
            raise _down_or_out_of_money(error) from error
        except openai.BadRequestError as error:
            raise _blocked_or(error) from error
        # Read what we were billed before reading the answer, which can fail after billing.
        usage = answer.get("usage") or {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        details = (usage.get("input_tokens_details") or {}) if request.purpose == "produce" else {}
        cached = int(details.get("cached_tokens") or 0)
        written = int(details.get("cache_write_tokens") or 0)
        if request.on_gpt_settings is not None:
            request.on_gpt_settings(_reported_gpt_settings(answer))
        _raise_if_filtered(
            answer, request.model, request.purpose, input_tokens, output_tokens, cache_end=cache_end
        )

        def unusable(why: str) -> UnusableReply:
            return UnusableReply(
                f"{request.model}'s turn for {request.purpose} can't be used: {why}",
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached,
                cache_write_tokens=written,
                cache_end=cache_end,
            )

        response = read_response() if callable(read_response) else read_response
        if response.status != "completed":
            details = response.incomplete_details
            raise unusable(f"it stopped before the end ({details.reason if details else '?'})")
        says = []
        calls = []
        reasoning = []
        reasoning_items: list[dict[str, Any]] = []
        for item in response.output:
            if item.type == "reasoning":
                reasoning += [part.text for part in item.summary]
                if request.purpose == "produce":
                    reasoning_items.append(
                        item.model_dump(include={"type", "id", "summary", "encrypted_content"})
                    )
            elif item.type == "message":
                for part in item.content:
                    if part.type == "refusal":
                        raise unusable(f"it refused: {part.refusal}")
                    says.append(part.text)
            elif item.type == "function_call":
                if path := settings.ADFORGE_RAW_ARGUMENTS_LOG:
                    try:
                        with open(path, "a", encoding="utf-8") as log:
                            log.write(json.dumps({"tool": item.name, "raw": item.arguments}) + "\n")
                    except OSError as error:
                        logger.warning("Could not append raw tool arguments: %s", error)
                try:
                    arguments = json.loads(
                        item.arguments, parse_float=_decode_tool_float, parse_constant=str
                    )
                except ValueError as error:
                    raise unusable(f"its arguments for {item.name} aren't JSON") from error
                if not isinstance(arguments, dict):
                    raise unusable(f"its arguments for {item.name} aren't a JSON object")
                calls.append(ToolRequest(call_id=item.call_id, tool=item.name, arguments=arguments))
        return TurnReply(
            turn=Turn(
                says="\n\n".join(says),
                calls=tuple(calls),
                reasoning_items=tuple(reasoning_items) if calls else (),
            ),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached,
            cache_write_tokens=written,
            reasoning="\n\n".join(reasoning),
            cache_end=cache_end,
        )

    def compact(self, request: TurnRequest, *, on_openai: bool = False) -> CompactionReply:
        cache_ends: list[_CacheEnd] | None = [] if settings.GPT_PRODUCER_CACHE_MARKS else None
        items = _conversation(request, cache_ends=cache_ends)
        client, model = self._turn_client(request, on_openai)
        # The compact endpoint is stateless. Its raw output can retain input messages
        # that are not described by the SDK's output item union.
        ask = partial(
            client.responses.with_raw_response.compact,
            model=model,
            instructions=request.instructions,
            extra_body=_gpt_settings_body(request) or None,
        )
        try:
            raw = _ask_with_encrypted_recovery(request, on_openai, items, ask)
        except _WORTH_RETRYING as error:
            raise _down_or_out_of_money(error) from error
        except openai.BadRequestError as error:
            raise _blocked_or(error) from error
        except openai.APIError as error:
            raise ModelRequestFailed(str(error)) from error

        answer = json.loads(raw.text)
        usage = answer.get("usage") or {}
        details = usage.get("input_tokens_details") or {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        cached_tokens = int(details.get("cached_tokens") or 0)
        cache_write_tokens = int(details.get("cache_write_tokens") or 0)
        output = answer.get("output")
        if (
            not isinstance(output, list)
            or not all(isinstance(item, dict) for item in output)
            or not any(
                item.get("type") == "compaction" and item.get("encrypted_content")
                for item in output
            )
        ):
            raise UnusableReply(
                f"{request.model} returned no sealed summary",
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                cache_write_tokens=cache_write_tokens,
            )
        return CompactionReply(
            output, input_tokens, output_tokens, cached_tokens, cache_write_tokens
        )

    def draw(
        self,
        *,
        model: str,
        prompt: str,
        quality: PictureQuality = "high",
        on_azure: bool = False,
    ) -> Picture:
        client, asked_for = self._picture_client(model, on_azure)
        return _picture(
            model,
            _asked(
                lambda: client.images.generate(
                    model=asked_for, prompt=prompt, size=_PORTRAIT_SIZE, quality=quality
                )
            ),
        )

    def edit(
        self,
        *,
        model: str,
        prompt: str,
        pictures: Sequence[bytes],
        size: str,
        quality: PictureQuality = "high",
        on_azure: bool = False,
        moderation: PictureModeration | None = None,
    ) -> Picture:
        client, asked_for = self._picture_client(model, on_azure)
        image = [
            (f"picture-{number}", data, _picture_type(data))
            for number, data in enumerate(map(_editable, pictures), 1)
        ]
        return _picture(
            model,
            _asked(
                lambda: client.images.edit(
                    model=asked_for,
                    image=image,
                    prompt=prompt,
                    size=size,
                    quality=quality,
                    # The SDK exposes moderation on generations but not on edits.
                    extra_body={"moderation": moderation} if moderation and not on_azure else None,
                )
            ),
        )

    def _picture_client(self, model: str, on_azure: bool) -> tuple[openai.OpenAI, str]:
        """The client to draw with, and the model's name there. Azure only has a copy of
        catalog.AZURE_PICTURE_MODEL, so it is always asked for that, by its deployment's name
        when one is set, whatever `model` OpenAI would draw on."""
        if on_azure:
            if self._azure_pictures_client is None:
                raise NotSetUp(
                    "Pictures are drawn on Azure once OpenAI refuses for money, and "
                    "ADFORGE_AZURE_OPENAI_KEY or ADFORGE_AZURE_OPENAI_BASE_URL is not set"
                )
            return (
                self._azure_pictures_client,
                settings.AZURE_PICTURES_DEPLOYMENT or catalog.AZURE_PICTURE_MODEL,
            )
        if self._pictures_client is None:
            raise NotSetUp("Pictures are drawn on OpenAI's own API, and OPENAI_API_KEY is not set")
        return self._pictures_client, model


def _turn_response(
    client: openai.OpenAI, request: TurnRequest, **options: Any
) -> tuple[dict[str, Any], Response | Callable[[], Response]]:
    if request.purpose != "produce":
        raw = client.responses.with_raw_response.create(**options)
        return json.loads(raw.text), raw.parse

    tell = request.on_tool_input if settings.LIVE_CARD_WORDS else None
    inputs = _InputsAsWritten(tell) if tell is not None else None
    # The client's HTTP read timeout applies to a wait for the next bytes. Leaving the
    # response open lets an active turn run longer than ANSWER_SECONDS in total.
    with client.responses.create(stream=True, **options) as stream:
        try:
            for event in stream:
                if not isinstance(getattr(event, "type", None), str):
                    raise ValueError("The stream event has no type")
                if event.type in ("response.completed", "response.incomplete", "response.failed"):
                    response = getattr(event, "response", None)
                    if not isinstance(response, Response):
                        raise ValueError("The last stream event has no response")
                    if response.status == "completed" and not isinstance(
                        getattr(response, "output", None), list
                    ):
                        raise ValueError("The completed stream response has no output")
                    return response.model_dump(), response
                if event.type == "error":
                    raise _stream_error(request.model, stream.response, event.model_dump())
                if inputs is not None:
                    inputs.read(event)
        except (openai.BadRequestError, *_WORTH_RETRYING):
            raise
        except openai.APIError as error:
            # The SDK raises before yielding when the event puts its details under "error".
            body = error.body if isinstance(error.body, dict) else {}
            raise _stream_error(request.model, stream.response, body) from error
        except ValueError as error:
            raise OutsideServiceDown(f"{request.model}'s stream could not be read") from error
    raise OutsideServiceDown(f"{request.model}'s stream ended without a final response")


def _stream_error(model: str, response: httpx2.Response, body: dict[str, Any]) -> Exception:
    """Route in-stream refusals as the corresponding errors at the start of an HTTP call."""
    code = body.get("code")
    code = code if isinstance(code, str) else None
    kind = body.get("type")
    kind = kind if isinstance(kind, str) else None
    message = body.get("message")
    message = message if isinstance(message, str) else "The service refused the streamed turn"
    if code in _OUT_OF_MONEY_CODES or kind in _OUT_OF_MONEY_CODES or code == "rate_limit_exceeded":
        return openai.RateLimitError(message, response=response, body=body)
    if (
        code in _BLOCKED_CODES
        or code in {"invalid_encrypted_content", "invalid_request_error"}
        or kind == "invalid_request_error"
    ):
        return openai.BadRequestError(message, response=response, body=body)
    return OutsideServiceDown(f"{model}'s stream failed ({code or kind or 'unknown error'})")


class _InputsAsWritten:
    def __init__(self, tell: Callable[[ToolInputSoFar], None]) -> None:
        self._tell = tell
        self._calls: dict[int, tuple[str, str]] = {}

    def read(self, event: ResponseStreamEvent) -> None:
        try:
            if event.type == "response.output_item.added" and event.item.type == "function_call":
                self._calls[event.output_index] = (event.item.name, event.item.arguments)
            elif event.type == "response.function_call_arguments.delta":
                if (call := self._calls.get(event.output_index)) is not None:
                    name, written = call
                    written += event.delta
                    self._calls[event.output_index] = (name, written)
                    self._tell_so_far(name, written, ended=False)
            elif event.type == "response.function_call_arguments.done":
                if (call := self._calls.pop(event.output_index, None)) is not None:
                    self._tell_so_far(call[0], event.arguments, ended=True)
        except Exception:
            logger.warning("Couldn't tell a tool call's input as it arrived", exc_info=True)

    def _tell_so_far(self, tool: str, written: str, *, ended: bool) -> None:
        arguments = (
            jiter.from_json(written.encode(), partial_mode="trailing-strings") if written else {}
        )
        if isinstance(arguments, dict):
            self._tell(ToolInputSoFar(tool, arguments, ended=ended))


def _asked(ask: Callable[[], ImagesResponse]) -> ImagesResponse:
    """A picture model's reply to `ask`, its errors raised as the gateway tells them apart:
    out of money, worth trying again, blocked by the safety filter, or the request's own."""
    try:
        return ask()
    except openai.APIStatusError as error:
        if _out_of_money(error):
            raise RefusedForMoney(str(error)) from error
        if isinstance(error, _WORTH_RETRYING):
            raise OutsideServiceDown(str(error), retry_after=_retry_after(error)) from error
        if isinstance(error, openai.BadRequestError):
            raise _blocked_or(error) from error
        raise
    except _WORTH_RETRYING as error:
        raise OutsideServiceDown(str(error)) from error


def _down_or_out_of_money(error: openai.APIError) -> Exception:
    """What a text call's failure worth retrying is: out of money arrives as a rate limit,
    but waiting won't bring money back, so it isn't retried."""
    if isinstance(error, openai.APIStatusError) and _out_of_money(error):
        return RefusedForMoney(str(error), service="OpenAI")
    return OutsideServiceDown(str(error), retry_after=_retry_after(error))


def _retry_after(error: openai.APIError) -> float | None:
    """How many seconds the service said to wait before asking again, if it said: Azure
    paces its picture deployment this way. An answer never had says nothing."""
    if isinstance(error, openai.APIStatusError):
        return retry_after(error.response.headers)
    return None


def _out_of_money(error: openai.APIStatusError) -> bool:
    """Whether OpenAI refused because the account's spend limit or quota is reached."""
    return error.code in _OUT_OF_MONEY_CODES or error.type in _OUT_OF_MONEY_CODES


def _editable(data: bytes) -> bytes:
    """A picture as the picture model takes it: a GIF, which it refuses, as a PNG of its
    first frame; any other picture as it is."""
    with PIL.Image.open(io.BytesIO(data)) as picture:
        if picture.format != "GIF":
            return data
        png = io.BytesIO()
        picture.convert("RGBA").save(png, format="PNG")
        return png.getvalue()


def _picture_type(data: bytes) -> str:
    """The media type of a picture, judged by what the bytes hold. OpenAI refuses a picture
    sent without one."""
    with PIL.Image.open(io.BytesIO(data)) as picture:
        return PIL.Image.MIME.get(picture.format or "", "application/octet-stream")


def _picture(model: str, reply: ImagesResponse) -> Picture:
    if not reply.data or not reply.data[0].b64_json:
        raise ValueError(f"{model} sent back no picture")
    usage = reply.usage
    return Picture(
        data=base64.b64decode(reply.data[0].b64_json),
        input_tokens=usage.input_tokens if usage else 0,
        output_tokens=usage.output_tokens if usage else 0,
        picture_input_tokens=usage.input_tokens_details.image_tokens if usage else 0,
    )


def _input[Out: BaseModel](request: ModelRequest[Out]) -> str | ResponseInputParam:
    if not request.images:
        return request.handoff.model_dump_json()
    before, after = request.handoff.around_images()
    content: ResponseInputMessageContentListParam = [{"type": "input_text", "text": before}]
    for image in request.images:
        content += [{"type": "input_text", "text": image.label}, _image_part(image)]
    if after is not None:
        content.append({"type": "input_text", "text": after})
    return [{"role": "user", "content": content}]


def _image_part(image: LoadedImage) -> ResponseInputImageParam:
    # "high" detail shows the model the picture as sent (the gateway has already shrunk it to
    # fit MAX_IMAGE_SIDE), so small print and look-alike products can be told apart. It costs
    # more than "low" per picture; decided for every call alike in #1 step 1.
    return {"type": "input_image", "image_url": _data_url(image), "detail": "high"}


def _output_image(image: LoadedImage) -> ResponseInputImageContentParam:
    # As sharp as `_image_part`'s, for the same reasons.
    return {"type": "input_image", "image_url": _data_url(image), "detail": "high"}


def _data_url(image: LoadedImage) -> str:
    return f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}"


def _message_content(
    text: str, pictures: Sequence[Shown], images: Iterator[LoadedImage], *, as_blocks: bool
) -> str | ResponseInputMessageContentListParam:
    if not pictures and not as_blocks:
        return text
    content: ResponseInputMessageContentListParam = [{"type": "input_text", "text": text}]
    for picture in pictures:
        image = next(images)
        assert (image.label, image.key) == (picture.label, picture.key)
        content += [{"type": "input_text", "text": image.label}, _image_part(image)]
    return content


type _CacheEnd = tuple[str | None, dict[str, Any]]


def _conversation(
    request: TurnRequest, *, cache_ends: list[_CacheEnd] | None = None
) -> ResponseInputParam:
    """The agent's conversation as OpenAI takes it: each tool it called is the call, then
    what the tool handed back, paired by the call's id: its words, then each picture after
    its label. What the system tells it, such as that background work finished, comes from
    the developer, above the user."""
    # The gateway loads pictures before handing an OpenAI turn to the adapter.
    images = iter(cast(tuple[LoadedImage, ...], request.images))
    items: ResponseInputParam = []
    for each in request.handoff.conversation:
        if isinstance(each, Summary):
            if each.block.get("type") != OPENAI_COMPACTION:
                raise ModelRequestFailed("A Claude summary can only be replayed through Anthropic.")
            items.extend(cast(ResponseInputParam, each.block["items"]))
            continue
        items.extend(_conversation_items(each, images, as_blocks=cache_ends is not None))
        if cache_ends is not None:
            cache_ends.append((each.source_id, cast(dict[str, Any], items[-1])))
    return items


def _conversation_items(
    each: Said | StepFinished | ToolUse, images: Iterator[LoadedImage], *, as_blocks: bool
) -> ResponseInputParam:
    if isinstance(each, Said):
        return [
            {
                "role": "user" if each.by == "user" else "assistant",
                "content": _message_content(each.text, each.pictures, images, as_blocks=as_blocks),
            }
        ]
    if isinstance(each, StepFinished):
        # The model takes no picture from the developer (gpt-6.2-sol: "Supported values
        # are: 'input_text' and 'encrypted_content'"), so the pictures follow as the user's.
        items: ResponseInputParam = [
            {
                "role": "developer",
                "content": _message_content(each.text, (), images, as_blocks=as_blocks),
            }
        ]
        if each.pictures:
            items.append(
                {
                    "role": "user",
                    "content": _message_content(
                        "The pictures that go with the system note above:",
                        each.pictures,
                        images,
                        as_blocks=as_blocks,
                    ),
                }
            )
        return items
    # Keep the reasoning items together before the turn's first function call.
    replayable = [
        item
        for item in each.reasoning
        if isinstance(content := item.get("encrypted_content"), str) and content.strip()
    ]
    output: str | ResponseFunctionCallOutputItemListParam = each.result
    if each.pictures or as_blocks:
        output = [{"type": "input_text", "text": each.result}]
        for picture in each.pictures:
            image = next(images)
            assert (image.label, image.key) == (picture.label, picture.key)
            output += [{"type": "input_text", "text": image.label}, _output_image(image)]
    return [
        *cast(ResponseInputParam, replayable),
        {
            "type": "function_call",
            "call_id": each.call_id,
            "name": each.tool,
            "arguments": json.dumps(each.arguments),
        },
        {"type": "function_call_output", "call_id": each.call_id, "output": output},
    ]


def _mark_conversation(ends: list[_CacheEnd], previous: str) -> str:
    current = _cache_point(*ends[-1])
    if previous and previous != current:
        previous_source, _, _ = previous.rpartition(":")
        matches = [
            item
            for source, item in ends[:-1]
            if (source or "") == previous_source and _cache_point(source, item) == previous
        ]
        if len(matches) == 1:
            _mark_end(matches[0])
    _mark_end(ends[-1][1])
    return current


def _cache_point(source: str | None, item: dict[str, Any]) -> str:
    digest = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
    return f"{source or ''}:{digest}"


def _mark_end(item: dict[str, Any]) -> None:
    blocks = item["output"] if item.get("type") == "function_call_output" else item["content"]
    blocks[-1]["prompt_cache_breakpoint"] = {"mode": "explicit"}


def _reasoning() -> dict[str, Any]:
    """The summary of its reasoning an agent's model is asked for, as settings say."""
    summary = settings.OPENAI_REASONING_SUMMARY
    return {"reasoning": {"summary": summary}} if summary else {}


def _gpt_settings_body(request: TurnRequest) -> dict[str, dict[str, str]]:
    kept = request.gpt_settings
    body = {}
    if effort := kept.get("reasoning_effort"):
        body["reasoning"] = {"effort": effort}
    # Bedrock refuses a request that names any image option (Dec 26 2026).
    if (compression := kept.get("context_compression")) and not request.on_gpt_bedrock:
        body["image"] = {"context_compression": compression}
    return body


def _reported_gpt_settings(answer: dict[str, Any]) -> GptProducerSettings:
    reported: GptProducerSettings = {}
    reasoning = answer.get("reasoning")
    if (
        isinstance(reasoning, dict)
        and isinstance(effort := reasoning.get("effort"), str)
        and effort
    ):
        reported["reasoning_effort"] = effort
    image = answer.get("image")
    if (
        isinstance(image, dict)
        and isinstance(pack := image.get("context_compression"), str)
        and pack
    ):
        reported["context_compression"] = pack
    return reported


def _tool(spec: ToolSpec) -> FunctionToolParam:
    # Strict, so the arguments the model sends always have the tool's shape.
    return {
        "type": "function",
        "name": spec.name,
        "description": spec.description,
        "parameters": to_strict_json_schema(spec.arguments),
        "strict": True,
    }


def _ask_with_encrypted_recovery[Reply](
    request: TurnRequest,
    on_openai: bool,
    items: ResponseInputParam,
    ask: Callable[..., Reply],
) -> Reply:
    """Try without rejected reasoning, or let the gateway replace a foreign summary."""
    summary = next(
        (item for item in request.handoff.conversation if isinstance(item, Summary)), None
    )
    retained = len(summary.block["items"]) if summary is not None else 0
    prefix, live = items[:retained], items[retained:]
    reasoning = [item for item in live if item.get("type") == "reasoning"]
    ids = [id_ for item in reasoning if isinstance(id_ := item.get("id"), str)]
    service = catalog.text_service(on_gpt_bedrock=request.on_gpt_bedrock, on_openai=on_openai)
    foreign = summary is not None and summary.block.get("service") != service
    dropped = False
    sent = items
    while True:
        try:
            return ask(input=sent)
        except openai.BadRequestError as error:
            detail = _bad_request_detail(error)
            # Bedrock names the kind of item it can't read, not which one.
            bedrock_kind = _BEDROCK_REFUSED_SEALS.get((error.code, detail))
            named_live = not dropped and (
                bedrock_kind == "reasoning"
                or _mentions_encrypted_item(error, detail, live, offset=retained, kind="reasoning")
            )
            unreadable = error.code == "invalid_encrypted_content" or bedrock_kind is not None
            if unreadable and foreign and not named_live:
                raise CompactionRefused(
                    f"{service} rejected the Producer's sealed summary", reasoning_dropped=dropped
                ) from None

            named_prefix = bedrock_kind == "summary" or _mentions_encrypted_item(
                error, detail, prefix
            )
            if (
                reasoning
                and not dropped
                and (named_live or not named_prefix)
                and (unreadable or _refused_reasoning(error.code, detail, ids))
            ):
                safe = _redact_encrypted(detail, prefix)
                safe = _redact_encrypted(safe, reasoning, placeholder="[encrypted reasoning]")
                message = f"REASONING_DROPPED for {request.purpose} on {request.model}: {safe}"
                logger.warning("%s", message)
                if request.on_reasoning_dropped is not None:
                    request.on_reasoning_dropped(message)
                sent = [*prefix, *(item for item in live if item.get("type") != "reasoning")]
                dropped = True
                continue

            safe = _redact_encrypted(str(error), prefix)
            if safe != str(error):
                if error.code in _BLOCKED_CODES:
                    raise _blocked_or(error, message=safe) from None
                raise ModelRequestFailed(safe) from None
            raise


def _mentions_encrypted_item(
    error: openai.BadRequestError,
    detail: str,
    items: ResponseInputParam,
    *,
    offset: int = 0,
    kind: str | None = None,
) -> bool:
    param = re.match(r"input(?:\[(\d+)\]|\.(\d+))(?:[.\[]|$)", error.param or "")
    named = int(param.group(1) or param.group(2)) if param else None
    for index, item in enumerate(items, offset):
        secret = item.get("encrypted_content")
        if (kind is not None and item.get("type") != kind) or not isinstance(secret, str):
            continue
        if named == index or (secret and secret in detail):
            return True
        if isinstance(item_id := item.get("id"), str) and re.search(
            rf"(?<![\w-]){re.escape(item_id)}(?![\w-])", detail
        ):
            return True
    return False


def _redact_encrypted(
    detail: str, items: ResponseInputParam, *, placeholder: str = "[encrypted content]"
) -> str:
    for item in items:
        if isinstance(secret := item.get("encrypted_content"), str) and secret:
            detail = detail.replace(secret, placeholder)
    return detail


def _bad_request_detail(error: openai.BadRequestError) -> str:
    if isinstance(error.body, dict) and isinstance(message := error.body.get("message"), str):
        return message
    return error.message


def _refused_reasoning(code: str | None, message: str, ids: Sequence[str]) -> bool:
    if code not in (None, "invalid_request_error"):
        return False
    # A pairing or missing-item error must identify reasoning we actually sent.
    normalized = message.replace("’", "'").replace("‘", "'").replace('"', "'")
    return any(
        f"Item '{id_}' of type 'reasoning' was provided without its required following item"
        in normalized
        or f"Item with id '{id_}' not found" in normalized
        for id_ in ids
    )


def _blocked_or(error: openai.BadRequestError, *, message: str | None = None) -> Exception:
    """The safety filter's refusal as such, or the request's own error. OpenAI's picture
    filter says which it refused: what it was sent, or the picture once drawn ("output")."""
    if error.code not in _BLOCKED_CODES:
        return error
    details = error.body.get("moderation_details") if isinstance(error.body, dict) else None
    stage = details.get("moderation_stage") if isinstance(details, dict) else None
    return BlockedBySafetyFilter(message or str(error), of_what_was_made=stage == "output")


def _web_searches(answer: dict[str, Any]) -> int:
    """How many web searches the answer was billed for. One search step in its output can
    hold several, so the API's own count is used; the steps are counted only without one."""
    counted = ((answer.get("tool_usage") or {}).get("web_search") or {}).get("num_requests")
    if counted is not None:
        return int(counted)
    return sum(
        item.get("type") == "web_search_call" and (item.get("action") or {}).get("type") == "search"
        for item in answer.get("output") or []
    )


def _raise_if_filtered(
    answer: dict[str, Any],
    model: str,
    purpose: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cache_end: str = "",
    web_searches: int = 0,
) -> None:
    """Raise the safety filter's refusal of what the model wrote, billed as it was, when the
    filter stopped the `answer` before the end."""
    details = answer.get("incomplete_details") or {}
    if answer.get("status") == "incomplete" and details.get("reason") == _FILTERED:
        tokens = (answer.get("usage") or {}).get("input_tokens_details") or {}
        raise BlockedBySafetyFilter(
            f"the safety filter stopped {model}'s answer for {purpose} before the end "
            f"({_FILTERED})",
            of_what_was_made=True,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=int(tokens.get("cached_tokens") or 0),
            cache_write_tokens=int(tokens.get("cache_write_tokens") or 0),
            cache_end=cache_end,
            web_searches=web_searches,
        )
