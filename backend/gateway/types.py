from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Literal, Protocol, Self, TypedDict

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    model_serializer,
    model_validator,
)

from adforge.retry import OutsideServiceDown


class Handoff(BaseModel):
    """What one part of the system hands a model. Strict, so a decimal where a whole
    number belongs, or a missing field, fails before any money is spent."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    # The fields a model reads after the pictures it is shown rather than before them, such
    # as the planner's page text after the library's sheets. A call with no pictures is handed
    # every field at once.
    AFTER_IMAGES: ClassVar[frozenset[str]] = frozenset()

    def around_images(self) -> tuple[str, str | None]:
        """The handoff as JSON in two parts: the fields that go before the pictures, and
        those in AFTER_IMAGES that go after them (None when there are none), each in the
        handoff's own field order."""
        if not self.AFTER_IMAGES:
            return self.model_dump_json(), None
        return (
            self.model_dump_json(exclude=set(self.AFTER_IMAGES)),
            self.model_dump_json(include=set(self.AFTER_IMAGES)),
        )


class Judgement(BaseModel):
    """Every judgement is a decision plus one sentence saying why, written for a person.
    Subclasses narrow `decision` to the allowed choices."""

    decision: str
    reason: str = Field(description="One sentence saying why, written for a person to read.")


@dataclass(frozen=True)
class Image:
    """A picture to show the model: the label it knows the picture by, such as "Photo 1",
    and the picture's key in the file store."""

    label: str
    key: str


@dataclass(frozen=True)
class LoadedImage(Image):
    """An Image read from the file store, ready to send."""

    media_type: str
    data: bytes


@dataclass(frozen=True)
class ModelRequest[Out: BaseModel]:
    purpose: str
    model: str
    instructions: str
    handoff: Handoff
    output: type[Out]
    images: tuple[LoadedImage, ...] = ()


@dataclass(frozen=True)
class ModelReply[Out: BaseModel]:
    output: Out
    input_tokens: int
    output_tokens: int
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    web_searches: int = 0


class UnusableReply(Exception):
    """The provider answered, and billed for it, but the answer can't be used: a refusal,
    or output cut off before it was complete."""

    def __init__(
        self,
        message: str,
        *,
        input_tokens: int,
        output_tokens: int,
        cached_tokens: int = 0,
        cache_write_tokens: int = 0,
        thinking_mismatches: int | None = None,
        cache_end: str = "",
        web_searches: int = 0,
    ) -> None:
        super().__init__(message)
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cached_tokens = cached_tokens
        self.cache_write_tokens = cache_write_tokens
        self.thinking_mismatches = thinking_mismatches
        self.cache_end = cache_end
        self.web_searches = web_searches


class AnswerBrokeItsRules(UnusableReply):
    """An answer, billed and whole, that broke a rule of its output's shape, such as a field's
    check: inside a producer's tool call the model is told why and asked again (spec #247
    point 8, `gateway.asking_again`)."""


def rules_broken(broke: AnswerBrokeItsRules) -> str:
    """Each rule `broke`'s answer broke, as the model is told it: the field, if any, and the
    rule in the output's own words, with nothing of the call's (no model, purpose or link)."""
    cause = broke.__cause__
    assert isinstance(cause, ValidationError), "raised from the answer's ValidationError"
    rules = []
    for error in cause.errors():
        # A rule of the output's own says why in its own words, without "Value error, ".
        why = str(error["ctx"]["error"]) if error["type"] == "value_error" else error["msg"]
        field = ".".join(str(part) for part in error["loc"])
        rules.append(f"{field}: {why}" if field else why)
    # Joined into one sentence: a rule's own full stop would end it early.
    return "; ".join(rule.rstrip(".") for rule in rules)


def broke_its_rules(error: ValueError) -> bool:
    """Whether reading an answer failed on a rule of its output, the answer itself whole: not
    JSON cut off or unreadable."""
    return isinstance(error, ValidationError) and all(
        each["type"] != "json_invalid" for each in error.errors()
    )


class AnswerTookTooLong(Exception):
    """A model took longer to answer than its purpose allows (catalog.SLOW_ANSWER_SECONDS).
    Not asked again: a stalled ask would hold up whatever waits on it for every try."""


class BlockedBySafetyFilter(Exception):
    """The provider's safety filter refused the call. Either it refused what it was sent,
    such as a product photo it took for something it isn't: asking again sends the same
    thing, so it isn't retried. Or, `of_what_was_made`, it refused what the model had just
    made, a picture it drew or a turn it wrote: a new try makes something new, which passes
    as often as not, so the gateway makes it again (REMAKES_AFTER_A_REFUSAL). A refused turn
    was billed for its tokens, as an UnusableReply's are."""

    def __init__(
        self,
        message: str,
        *,
        of_what_was_made: bool = False,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_tokens: int = 0,
        cache_write_tokens: int = 0,
        cache_end: str = "",
        web_searches: int = 0,
    ) -> None:
        super().__init__(message)
        self.of_what_was_made = of_what_was_made
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cached_tokens = cached_tokens
        self.cache_write_tokens = cache_write_tokens
        self.cache_end = cache_end
        self.web_searches = web_searches


class RefusedForMoney(Exception):
    """The provider refused the call because the account is out of money: its spend limit or
    its quota is reached. Asking again soon gets the same answer, so it isn't retried.
    `service` names the account, when it isn't the picture model's."""

    def __init__(self, message: str, *, service: str = "") -> None:
        super().__init__(message)
        self.service = service


class PictureTimedOut(OutsideServiceDown):
    """A picture model on Azure never answered in the time a picture may take."""


class PictureModelFailed(Exception):
    """A picture model on Azure turned one request down for a reason of its own, or answered
    without a picture. Another model may still draw it."""


class NotSetUp(Exception):
    """The app has no key for a service it needs, such as OpenAI's own API for pictures.
    Asking again sends the same thing, so it isn't retried."""


class ModelRequestFailed(Exception):
    """A provider API rejected a model request outside the usual retry or filter cases."""


class CompactionRefused(ModelRequestFailed):
    """The service rejected a sealed GPT summary created on a different service."""

    def __init__(self, message: str, *, reasoning_dropped: bool = False) -> None:
        super().__init__(message)
        self.reasoning_dropped = reasoning_dropped


class CompactionNeedsPictureRoom(ModelRequestFailed):
    """A saved compacted prefix leaves less space for new pictures on this service."""


class ChatTooLong(ModelRequestFailed):
    """Claude refused a turn because its request is over the model's input limit, as Claude
    counted it: the conversation is full, and asking again sends more, not less."""

    def __init__(self, message: str, *, tokens: int, limit: int) -> None:
        super().__init__(message)
        self.tokens = tokens
        self.limit = limit


class ModelProvider(Protocol):
    """Talks to one model provider. Raises OutsideServiceDown for errors worth retrying,
    and UnusableReply for an answer that was billed but can't be used."""

    name: str

    def complete[Out: BaseModel](
        self, request: ModelRequest[Out], *, on_openai: bool = False
    ) -> ModelReply[Out]: ...


class Shown(Handoff):
    """A picture given to an agent, by its label and its key in the file store."""

    label: str = Field(min_length=1)
    key: str = Field(min_length=1)


class ConversationItem(Handoff):
    # Identity of the source row (and, for a synthetic note, its use of that row).
    # Internal metadata: it is neither sent to a model nor used to match a paid turn.
    source_id: str | None = Field(default=None, exclude=True, repr=False)


class Said(ConversationItem):
    """Something said in an agent's conversation: by the user, or by the agent itself."""

    kind: Literal["said"] = "said"
    by: Literal["user", "agent"]
    text: str
    first_reply: bool = False
    pictures: list[Shown] = Field(default_factory=list)
    marked_message: int | None = None

    @model_serializer(mode="wrap")
    def _omit_unused_fields(self, dump: SerializerFunctionWrapHandler) -> dict[str, Any]:
        said: dict[str, Any] = dump(self)
        if not self.first_reply:
            said.pop("first_reply", None)
        if not self.pictures:
            said.pop("pictures", None)
        if self.marked_message is None:
            said.pop("marked_message", None)
        return said


class ToolUse(ConversationItem):
    """A tool the agent called earlier in its conversation, and what the tool handed back:
    its words, and any pictures, which the agent is shown with their labels in this order."""

    kind: Literal["tool_use"] = "tool_use"
    call_id: str
    tool: str
    arguments: dict[str, Any]
    result: str
    pictures: list[Shown] = Field(default_factory=list)
    # The model's reasoning items from the turn that made this call, given back right before
    # it: only on a turn's first call, and only since the owner last spoke.
    reasoning: list[dict[str, Any]] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def _no_pictures_left_out(self, dump: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # A text-only tool's use is recorded exactly as before pictures could be handed back.
        dumped: dict[str, Any] = dump(self)
        if not self.pictures:
            dumped.pop("pictures", None)
        if not self.reasoning:
            dumped.pop("reasoning", None)
        return dumped


class StepFinished(ConversationItem):
    """Work a tool started in the background finished or failed: what the agent is told,
    by the system rather than the user."""

    kind: Literal["step_finished"] = "step_finished"
    text: str
    pictures: list[Shown] = Field(default_factory=list)
    passive: bool = False
    scene_step_id: int | None = None
    system_note_id: int | None = None

    @model_serializer(mode="wrap")
    def _omit_empty_pictures(self, dump: SerializerFunctionWrapHandler) -> dict[str, Any]:
        dumped: dict[str, Any] = dump(self)
        if not self.pictures:
            dumped.pop("pictures", None)
        if not self.passive:
            dumped.pop("passive", None)
        if self.scene_step_id is None:
            dumped.pop("scene_step_id", None)
        if self.system_note_id is None:
            dumped.pop("system_note_id", None)
        return dumped


OPENAI_COMPACTION = "openai_compaction"


def compaction_picture_count(items: Sequence[dict[str, Any]]) -> int:
    """Pictures retained as explicit inputs in an OpenAI compacted prefix."""

    def is_picture(item: object) -> bool:
        return isinstance(item, dict) and item.get("type") == "input_image"

    total = 0
    for item in items:
        total += is_picture(item)
        for name in ("content", "output"):
            if isinstance(parts := item.get(name), list):
                total += sum(is_picture(part) for part in parts)
    return total


class Summary(ConversationItem):
    """A provider's replacement for the older part of the Producer conversation."""

    kind: Literal["summary"] = "summary"
    summary_id: int
    block: dict[str, Any]
    # Visible images retained in the provider's GPT summary, beyond the regular pictures.
    compaction_picture_count: int = Field(default=0, exclude=True)
    pictures: ClassVar[tuple[Shown, ...]] = ()


# One thing in an agent's conversation.
type Happened = Said | ToolUse | StepFinished | Summary


class TurnHandoff(Handoff):
    """What an agent is given for one turn: its conversation so far and the names of the tools
    it may call."""

    conversation: list[Happened]
    tools: list[str]
    # The Producer's status note, given after the conversation until #1426 removed it. Kept
    # so a turn recorded with one still loads; nothing sends it any more.
    snapshot: str = ""

    @model_serializer(mode="wrap")
    def _no_snapshot_left_out(self, dump: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # A turn with no status note is recorded exactly as before it was given.
        dumped: dict[str, Any] = dump(self)
        if not self.snapshot:
            dumped.pop("snapshot", None)
        return dumped


@dataclass(frozen=True)
class ToolSpec:
    """A tool offered to an agent: its name, what it does in words the model reads, and the
    shape of the arguments the model fills in."""

    name: str
    description: str
    arguments: type[BaseModel]
    # Whether the model sends the call's input as it is written rather than one whole
    # argument at a time, so `TurnRequest.on_tool_input` can show it while it arrives.
    streams_input: bool = False


@dataclass(frozen=True)
class ToolInputSoFar:
    """A tool call's input as it arrives: what the model has written of it so far, a string
    being written cut where the writing is, and whether the input is complete (`ended`)."""

    tool: str
    arguments: dict[str, Any]
    ended: bool


class GptProducerSettings(TypedDict, total=False):
    """Request settings the service reported on this chat's first GPT Producer turn."""

    reasoning_effort: str
    context_compression: str


@dataclass(frozen=True)
class TurnRequest:
    """One turn to take. `images` are in the order each message or tool result names them.

    Claude loads the bytes only for pictures that need uploading. Other providers get
    the loaded images with the request.
    """

    purpose: str
    model: str
    instructions: str
    handoff: TurnHandoff
    tools: tuple[ToolSpec, ...]
    images: tuple[Image, ...] = ()
    on_reasoning_dropped: Callable[[str], None] | None = field(
        default=None, repr=False, compare=False
    )
    on_file_rejected: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    load_image: Callable[[Image], LoadedImage] | None = field(
        default=None, repr=False, compare=False
    )
    previous_cache_end: str = ""
    gpt_settings: GptProducerSettings = field(default_factory=GptProducerSettings)
    # Receives the first GPT Producer response's settings even if it was billed but unusable.
    on_gpt_settings: Callable[[GptProducerSettings], None] | None = field(
        default=None, repr=False, compare=False
    )
    # Told each tool call's input while the model writes it, for a provider that streams it.
    # A failure in it never fails the turn.
    on_tool_input: Callable[[ToolInputSoFar], None] | None = field(
        default=None, repr=False, compare=False
    )
    # Claude only: the chat moved to the direct API when Bedrock was too busy, and stays
    # there until its work is done.
    direct: bool = False
    # Claude only: told, with Bedrock's error, once a call Bedrock was too busy for was
    # answered on the direct API.
    # None keeps the call on Bedrock however busy it is, as for staff chats.
    on_bedrock_busy: Callable[[str], None] | None = field(default=None, repr=False, compare=False)
    # Claude only: told, with Bedrock's error, once a call Bedrock failed in any other way
    # (refused, unreachable, broken; not Claude's own answer) was answered on the direct API.
    # None keeps the call on Bedrock, as for staff chats (Julian, Dec 17).
    on_bedrock_failed: Callable[[str], None] | None = field(default=None, repr=False, compare=False)
    # Claude only, for a chat that keeps to Bedrock (staff): an overloaded Bedrock is waited
    # out, asked again with growing waits up to CLAUDE_OVERLOAD_WAIT_SECONDS. Told the seconds
    # waited and whether Bedrock answered. None gives up after the usual quick tries.
    on_overload_wait: Callable[[float, bool], None] | None = field(
        default=None, repr=False, compare=False
    )
    # Claude on Bedrock only: the Bedrock door the chat's calls start at ("" = the first of
    # CLAUDE_BEDROCK_DOORS), where a door was too busy for an earlier call of its work.
    bedrock_door: str = ""
    # Claude on Bedrock only: told the door and the busy door's error once a later Bedrock
    # door answered a call the first one was too busy for.
    on_bedrock_door: Callable[[str, str], None] | None = field(
        default=None, repr=False, compare=False
    )


@dataclass(frozen=True)
class ToolRequest:
    """A tool the agent asked for in its turn. `call_id` pairs the result with the request."""

    call_id: str
    tool: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class Turn:
    """What an agent did with one turn: what it said, and the tools it asked for. A turn
    that asks for no tool is its reply."""

    says: str
    calls: tuple[ToolRequest, ...]
    # The turn's provider reasoning blocks, given back with its calls on later turns.
    reasoning_items: tuple[dict[str, Any], ...] = ()


def step_line_text(value: object) -> str | None:
    """The optional scene explanation if PostgreSQL can record its full text."""
    if not isinstance(value, str) or "\x00" in value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


@dataclass(frozen=True)
class TurnReply:
    """A turn taken, what it was billed, and the summary of the model's reasoning for it:
    blank when it gave none."""

    turn: Turn
    input_tokens: int
    output_tokens: int
    reasoning: str = ""
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    thinking_mismatches: int | None = None
    cache_end: str = ""


@dataclass(frozen=True)
class CompactionReply:
    """The complete prefix returned by GPT compaction and the tokens it billed."""

    items: list[dict[str, Any]]
    input_tokens: int
    output_tokens: int
    cached_tokens: int = 0
    cache_write_tokens: int = 0


class CompactingProvider(Protocol):
    def compact(self, request: TurnRequest, *, on_openai: bool = False) -> CompactionReply: ...


class AgentProvider(Protocol):
    """Runs agents' turns. Raises OutsideServiceDown for errors worth retrying, and
    UnusableReply for an answer that was billed but can't be used."""

    name: str

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply: ...


type PictureQuality = Literal["high", "medium"]
type PictureModeration = Literal["low"]


class PortraitHandoff(Handoff):
    prompt: str = Field(min_length=1)
    quality: PictureQuality | None = Field(default=None, exclude_if=lambda value: value is None)


# The purpose a picture is being made from other pictures for, while the provider makes it:
# what a stand-in provider for tests knows the picture by.
EDITING_FOR: ContextVar[str | None] = ContextVar("editing_for", default=None)


class PictureEditHandoff(Handoff):
    """A picture to make from other pictures: what to make, and each picture's key in the
    file store, in the order the prompt refers to them."""

    prompt: str = Field(min_length=1)
    pictures: list[str] = Field(min_length=1)
    quality: PictureQuality | None = Field(default=None, exclude_if=lambda value: value is None)
    moderation: PictureModeration | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # The size to draw at, "<width>x<height>", when not the usual tall picture: a wide picture
    # of an ad's product shots side by side (agents.product_shots).
    size: str | None = Field(default=None, exclude_if=lambda value: value is None)
    # Caller context kept with the drawing request, never sent to the picture model.
    details: dict[str, Any] = Field(default_factory=dict, exclude_if=lambda value: not value)


class TranscriptionHandoff(Handoff):
    """Audio to transcribe, with a source video key when needed to find a paid result."""

    audio: str = Field(min_length=1)
    source_video: str | None = Field(default=None, exclude_if=lambda value: value is None)


# How a stand-in provider distinguishes transcriptions made with the same model.
TRANSCRIBING_FOR: ContextVar[str] = ContextVar("transcribing_for", default="transcribe_line")


@dataclass(frozen=True)
class Picture:
    """A picture a model drew, and the tokens it was billed for. Of the input tokens,
    `picture_input_tokens` were pictures it was given, which cost more than words."""

    data: bytes
    input_tokens: int
    output_tokens: int
    picture_input_tokens: int = 0


class PictureProvider(Protocol):
    """Draws pictures, on OpenAI's own servers or, `on_azure`, on our Azure copy of the same
    picture model. Raises OutsideServiceDown for errors worth retrying, and RefusedForMoney
    when the account is out of money."""

    name: str

    def draw(
        self,
        *,
        model: str,
        prompt: str,
        quality: PictureQuality = "high",
        on_azure: bool = False,
    ) -> Picture: ...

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
        """Make a picture from `pictures`, as `prompt` says, `size` ("<width>x<height>")."""
        ...


@dataclass(frozen=True)
class Word:
    """One word heard, and when it was said, in seconds from the start of the audio."""

    text: str
    start: float
    end: float


@dataclass(frozen=True)
class Transcription:
    """What was heard in some audio, word by word, exactly as it was said. `audio_seconds`
    is how long the audio was, which is what transcription is billed by."""

    text: str
    words: tuple[Word, ...]
    audio_seconds: float


class TranscriptionProvider(Protocol):
    """Hears audio and writes down what was said. Raises OutsideServiceDown for errors worth
    retrying."""

    name: str

    def transcribe(self, *, model: str, audio: bytes) -> Transcription:
        """Write down every word said in `audio`, a WAV file, with when it was said."""
        ...


# The longest and shortest talking clips a handoff asks for.
MOST_CLIP_SECONDS = 20
LEAST_CLIP_SECONDS = 1


# Boreal-H3 makes B-roll clips of 3 to 15 whole seconds, and takes up to 9 example pictures,
# the first 5 for free (docs/adr/0012-legacy/broll-picture-logic.md, "What Boreal-H3 takes"; spec
# #210 point
# 13 and Further Notes).
LEAST_BROLL_SECONDS = 3
MOST_BROLL_SECONDS = 15
MOST_EXAMPLE_PICTURES = 9
FREE_EXAMPLE_PICTURES = 5


# Boreal-H3 takes reference videos of 2 to 15 seconds, and no more than 15 seconds of them
# in all (spec #210, point 14).
LEAST_PIECE_SECONDS = 2
MOST_PIECE_SECONDS = 15
# Why a piece holds fewer seconds than its moment: the moment ran past MOST_PIECE_SECONDS and
# was cut to its first seconds, the pieces ran past it together and the last was cut to fit,
# or the moment ran past its video's end and was cut there.
PieceTrim = Literal["moment_over_limit", "pieces_over_limit", "video_ended"]


class ReferenceVideo(Handoff):
    """A piece of a page video, sent beside the example pictures to show how the product
    moves: the cut piece by its key in the file store, the page video it was cut from, also
    by its key, and the seconds of that video it holds. `trim` says why it was cut shorter
    than the seconds asked for, so the record can say so; None when it holds all of them."""

    file: str = Field(min_length=1)
    video: str = Field(min_length=1)
    start: float = Field(ge=0)
    end: float
    trim: PieceTrim | None = None

    @property
    def seconds(self) -> float:
        return self.end - self.start

    @model_validator(mode="after")
    def _within_the_window(self) -> Self:
        # A hair either way, as seconds counted in floats can be, isn't out of it.
        if not LEAST_PIECE_SECONDS - 1e-6 <= self.seconds <= MOST_PIECE_SECONDS + 1e-6:
            raise ValueError(
                f"a reference video is {LEAST_PIECE_SECONDS} to {MOST_PIECE_SECONDS} seconds "
                f"long, and this one is {self.seconds:g}"
            )
        return self


class BrollClipHandoff(Handoff):
    """A B-roll clip to make, with no sound, each picture by its key in the file store: from
    a starting picture, its exact first frame, or from example pictures that show how things
    look, never both; with example pictures, any pieces of page videos that show how the
    product moves. How long it is, in whole seconds, and the prompt saying what happens."""

    starting_picture: str | None = Field(default=None, min_length=1)
    end_picture: str | None = Field(default=None, min_length=1)
    example_pictures: list[Annotated[str, Field(min_length=1)]] = Field(
        default_factory=list, max_length=MOST_EXAMPLE_PICTURES
    )
    reference_videos: list[ReferenceVideo] = Field(default_factory=list)
    seconds: int = Field(ge=LEAST_BROLL_SECONDS, le=MOST_BROLL_SECONDS)
    prompt: str = Field(min_length=1)

    prompt_enhancement: bool

    @model_validator(mode="after")
    def _made_one_way(self) -> Self:
        if self.end_picture is not None and self.starting_picture is None:
            raise ValueError("an end picture needs a starting picture, without reference pictures")
        # The video service refuses both at once (docs/runs/second-run-review/check/).
        if self.starting_picture is not None and self.example_pictures:
            raise ValueError(
                "a B-roll clip is made from a starting picture or from example pictures, never both"
            )
        if self.starting_picture is None and not self.example_pictures:
            raise ValueError("a B-roll clip needs a starting picture or example pictures")
        if self.starting_picture is not None and self.reference_videos:
            raise ValueError(
                "a B-roll clip made from a starting picture takes no reference videos: they go "
                "beside example pictures"
            )
        sent = sum(piece.seconds for piece in self.reference_videos)
        if sent > MOST_PIECE_SECONDS + 1e-6:
            raise ValueError(
                f"a B-roll clip takes at most {MOST_PIECE_SECONDS} seconds of reference video "
                f"in all, and this one is sent {sent:g}"
            )
        return self

    @model_serializer(mode="wrap")
    def _no_videos_left_out(self, dump: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # A clip sent no piece is recorded exactly as before pieces could be sent, so a clip
        # asked for then is still found by its handoff, and not paid for again.
        dumped: dict[str, Any] = dump(self)
        if not self.reference_videos:
            dumped.pop("reference_videos", None)
        if self.end_picture is None:
            dumped.pop("end_picture", None)
        return dumped


class ClipCollectHandoff(Handoff):
    """A clip asked for earlier, to wait for and fetch, by the id the video service gave it."""

    video_id: str = Field(min_length=1)


@dataclass(frozen=True)
class ClipStatus:
    """How a clip asked for is getting on. `video_url` is where a made clip can be fetched
    from, for a short while; `error` is why one couldn't be made."""

    state: Literal["working", "completed", "failed"]
    video_url: str | None = None
    error: str | None = None


class ClipFailed(Exception):
    """The video service couldn't make a clip. Asking again would pay for it again."""


class ClipCollector(Protocol):
    """Waits for clips a video service was asked for, then fetches them. Making one takes a
    while, so it is asked for, then waited for, then fetched. Raises OutsideServiceDown for
    errors worth retrying."""

    name: str

    def status(self, *, video_id: str) -> ClipStatus: ...

    def download(self, *, url: str) -> bytes: ...


@dataclass(frozen=True)
class LoadedPiece:
    """A ReferenceVideo read from the file store, ready to send: the piece's file, what kind
    of file it is, and the piece as it was handed over."""

    data: bytes
    media_type: str
    piece: ReferenceVideo


class BrollClipProvider(ClipCollector, Protocol):
    """Makes B-roll clips, with no sound."""

    def submit_broll(
        self,
        *,
        starting_picture: bytes | None,
        end_picture: bytes | None = None,
        example_pictures: Sequence[bytes],
        seconds: int,
        prompt: str,
        reference_videos: Sequence[LoadedPiece] = (),
        prompt_enhancement: bool,
    ) -> str:
        """Ask for a `seconds`-long clip as `prompt` says, starting on `starting_picture`, or
        with things looking as in `example_pictures` and moving as in `reference_videos`.
        Returns its id."""
        ...


class MusicHandoff(Handoff):
    """The brief for the provider and the app's target length for the saved music."""

    prompt: str = Field(min_length=1)
    seconds: int = Field(ge=1, le=600)


class MusicRequestFailed(Exception):
    """A music attempt ended without audio the app can use."""

    def __init__(self, message: str, *, billable_units: Decimal | None = None) -> None:
        super().__init__(message)
        self.billable_units = billable_units


class MusicRefused(MusicRequestFailed):
    """The music service rejected the prompt under its content policy."""


class MusicDownloadFailed(MusicRequestFailed):
    """The provider made a track but its download failed."""


class MusicProvider(Protocol):
    """Makes background music from a description. Raises OutsideServiceDown for errors worth
    retrying."""

    name: str

    def compose(self, *, model: str, prompt: str, seconds: int) -> bytes:
        """Return audio made from `prompt`. `seconds` is the app's target for the track."""
        ...


class RelightHandoff(Handoff):
    """A picture to relight: what to do, and the picture's key in the file store."""

    prompt: str = Field(min_length=1)
    picture: str = Field(min_length=1)


class RelightFailed(Exception):
    """A relight ended without a picture the app can use: the service refused it under its
    content policy, or the picture it made couldn't be fetched. `billable_units` is what it
    billed, when it did."""

    def __init__(self, message: str, *, billable_units: Decimal | None = None) -> None:
        super().__init__(message)
        self.billable_units = billable_units


class FaceSwapHandoff(Handoff):
    """A masked head edit using a cast portrait. The images are file-store keys."""

    face: str = Field(min_length=1)
    picture: str = Field(min_length=1)
    mask: str = Field(min_length=1)
    prompt: str = Field(min_length=1)


class FaceSwapFailed(Exception):
    """A masked head edit did not return a usable picture."""

    def __init__(self, message: str, *, billable_units: Decimal | None = None) -> None:
        super().__init__(message)
        self.billable_units = billable_units


class FaceSwapper(Protocol):
    name: str

    def swap_face(
        self, *, model: str, face: bytes, picture: bytes, mask: bytes, prompt: str
    ) -> bytes:
        """Redraw the black area of the mask as the person in the cast portrait."""
        ...


class PictureRelighter(Protocol):
    """Relights a picture as its prompt says. Raises OutsideServiceDown when the service
    can't be reached or answers that it is busy or down."""

    name: str

    def relight(self, *, model: str, prompt: str, picture: bytes) -> bytes:
        """Return the picture `picture` relit as `prompt` says."""
        ...
