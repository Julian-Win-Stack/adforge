"""A scripted stand-in for a model provider, for tests. Each call pops the next scripted
outcome for its purpose: output data to return, a turn an agent takes, an error to raise,
or a turn during which something else happens (see `meanwhile`). A video's frame sheets
and transcript reach the fake in the same request as other text and vision calls.

Pictures, voices and transcripts need no script: the fake draws a plain portrait, makes a
plain picture of its own from other pictures, designs a numbered voice, speaks at
`words_per_second` with `pause_seconds` of silence before and after, and hears exactly the
words it spoke. Script an error for their purpose
to make one fail (a picture made from other pictures also fails on one scripted for
"make_starting_picture", whatever its purpose), or script a transcript for
"transcribe_line", "transcribe_product_video" or "transcribe_reference_ad" to have something
else heard. Script "label_reference_ad" with the hook, pace and the measured shots' labels.

A picture to relight needs no script either: it comes back as sent, unless a test draws it
for "relight_pasted_product" (see `draws`); script an error for that purpose to make it fail.
A picture to enlarge comes back at twice its size the same way, for "sharpen_shop_photo".
A thing cut from a picture by its box ("cut_thing_from_photo") comes back as one mask that
fills the box, unless a test sets `cuts_thing` to make the mask from the picture and the box;
script an error for that purpose to make it fail.
A picture to look in ("see_in_picture") finds nothing, unless a test sees in it itself (see
`sees`); script an error for that purpose to make a look fail.

Music needs no script either: each piece asked for is a low hum as long as was asked, with
its number written into it so each is its own. Script an error for "make_music" to make one
fail.

Clips need no script either: each one asked for is made at once, a real tiny clip that
speaks the audio a talking clip was asked for. H3 clips with speech tags have a voice tone;
other B-roll clips are silent for exactly the seconds asked for, so ffmpeg can cut and join
them: set `clips_short_by` to make B-roll
ones shorter. What each B-roll clip was sent, pieces of video and all, is kept in
`broll_clips_asked`. The fake makes talking clips and B-roll ones alike, and its clip
scripts are keyed "make_clip" and "collect_clip" whichever purpose asked:
{"state": "working"} for "collect_clip" to have a clip still being made when asked,
{"state": "failed", "error": ...} to have it fail, or an error for "make_clip" or
"collect_clip"."""

import functools
import io
import itertools
import math
import re
import subprocess
import tempfile
import wave
from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import PIL.Image
from django.conf import settings
from pydantic import BaseModel, ValidationError

from .types import (
    EDITING_FOR,
    TRANSCRIBING_FOR,
    AnswerBrokeItsRules,
    ClipStatus,
    LoadedPiece,
    ModelReply,
    ModelRequest,
    ModelRequestFailed,
    Picture,
    PictureQuality,
    ToolInputSoFar,
    ToolRequest,
    ToolSpec,
    Transcription,
    Turn,
    TurnReply,
    TurnRequest,
    Word,
)

# Numbers the scripted tool calls, so each has its own id as a real model's would.
_call_ids = itertools.count(1)

# The `why` a scripted call is given when its script names none, for a tool that asks for one
# (the producer's, spec #247 point 7).
DEFAULT_WHY = "It is the next step the work needs."


def turn(says: str = "", *, calls: Sequence[tuple[str, dict[str, Any]]] = ()) -> Turn:
    """A turn for a fake agent to take: what it says, and each tool it calls with its
    arguments. A turn that calls no tool is the agent's reply. A call whose arguments name
    no `why` is given DEFAULT_WHY, which a tool that asks for none never sees. A test that
    wants a call with no `why` at all builds its Turn itself."""
    return Turn(
        says=says,
        calls=tuple(
            ToolRequest(
                call_id=f"call_{next(_call_ids)}",
                tool=tool,
                arguments={**arguments, "why": arguments.get("why", DEFAULT_WHY)},
            )
            for tool, arguments in calls
        ),
    )


def _as_the_tools_take(outcome: Turn, tools: Sequence[ToolSpec]) -> Turn:
    """`outcome` as a real model given these tools' shapes would send it: for an agent whose
    tools ask for no `why`, its calls without one. An agent whose tools ask for one keeps it
    on every call, a call to a tool it made up too."""
    if any("why" in spec.arguments.model_fields for spec in tools):
        return outcome
    return Turn(
        says=outcome.says,
        reasoning_items=outcome.reasoning_items,
        calls=tuple(
            ToolRequest(
                call_id=call.call_id,
                tool=call.tool,
                arguments={key: value for key, value in call.arguments.items() if key != "why"},
            )
            for call in outcome.calls
        ),
    )


def meanwhile(happens: Callable[[], object], then: Turn) -> Callable[[], Turn]:
    """A turn the model takes long enough over for `happens` to happen while it works, such
    as the user sending another message."""

    def taking() -> Turn:
        happens()
        return then

    return taking


@dataclass(frozen=True)
class InParts:
    """A turn whose call to `tool` the model writes in `parts`, see `written_in_parts`."""

    tool: str
    parts: tuple[dict[str, Any], ...]
    then: Turn
    after_each: Callable[[], object] | None

    def play(self, request: TurnRequest) -> Turn:
        told = [ToolInputSoFar(self.tool, part, ended=False) for part in self.parts]
        told += [
            ToolInputSoFar(self.tool, call.arguments, ended=True)
            for call in self.then.calls
            if call.tool == self.tool
        ]
        for each in told:
            if request.on_tool_input is not None:
                request.on_tool_input(each)
            if self.after_each is not None:
                self.after_each()
        return self.then


def written_in_parts(
    tool: str,
    parts: Sequence[dict[str, Any]],
    *,
    then: Turn,
    after_each: Callable[[], object] | None = None,
) -> InParts:
    """A turn whose call to `tool` arrives as a streaming model writes it: the turn's listener
    (`TurnRequest.on_tool_input`) is told each of `parts` in order, the input written so far,
    then the whole input of `then`'s call to `tool` as ended, and `after_each` runs after each,
    before the turn returns `then`. A `then` without that call is a turn whose call was never
    finished."""
    return InParts(tool, tuple(parts), then, after_each)


# What Claude answers, with a 400, to a request whose last message is not the user's.
PREFILL_REFUSED = (
    "This model does not support assistant message prefill. The conversation must end with "
    "a user message."
)


def ends_on_the_user_side(messages: Sequence[dict[str, Any]]) -> bool:
    """Whether a Claude request's messages end with a user message, as Claude requires."""
    return bool(messages) and messages[-1].get("role") == "user"


def _refuse_prefill(request: TurnRequest) -> None:
    """Refuse a Claude turn whose request, as the adapter would send it, does not end with a
    user message, as Claude does."""
    from .anthropic_adapter import ends_with_the_user

    if not ends_with_the_user(request.handoff.conversation):
        raise ModelRequestFailed(f"Error code: 400 - {PREFILL_REFUSED}")


type Outcome = dict[str, Any] | Turn | InParts | BaseException | Callable[[], Turn | dict[str, Any]]
type TextProvider = Literal["azure", "openai"]


class FakeModel:
    name = "fake"
    INPUT_TOKENS = 1_000
    OUTPUT_TOKENS = 100
    SAMPLE_RATE = 8_000
    # The voice speaks in a steady tone at this pitch, and the music hums at this one, far
    # enough apart for a test to measure each on its own.
    VOICE_HERTZ = 440
    MUSIC_HERTZ = 110
    # A test sets this to have the music beat, a loud knock every so many seconds over its
    # hum, from MUSIC_FIRST_BEAT; else it is a held hum with no beat.
    music_beat_every: float | None = None
    MUSIC_FIRST_BEAT = 0.3
    # A whole song, as the music model writes one whatever length is asked (#1180): the
    # hum and its knocks play until this second, then a final hit of its own tone rings out
    # to silence over SONG_RING_SECONDS, and the song lasts one second more. Or, with
    # music_fades_out, the hum and knocks fade out over the song's last seconds instead.
    music_final_hit: float | None = None
    music_fades_out = False
    FINAL_HIT_HERTZ = 660
    SONG_RING_SECONDS = 4.0

    def __init__(self) -> None:
        self._scripts: defaultdict[str, deque[Outcome]] = defaultdict(deque)
        # What lies on a pasted product (jobs/hand_front.py): nothing, as `see` finds nothing,
        # unless a test says.
        self._unscripted: dict[str, Callable[[Any], dict[str, Any] | Turn]] = {
            NAME_ON_PRODUCT: lambda _: {"product_box": [0, 0, 0, 0], "on_product": []}
        }
        self._provider_scripts: dict[tuple[TextProvider, str], deque[Outcome]] = {}
        self._provider_unscripted: dict[
            tuple[TextProvider, str], Callable[[Any], dict[str, Any] | Turn]
        ] = {}
        self.words_per_second = 2.0
        # Silence before and after the words in every audio spoken, as a real voice leaves.
        self.pause_seconds = 0.0
        self.voices = 0
        # The voice account: each voice kept, its name by its id, as the real service keeps
        # them; at most `voice_room` of them when set, as a real account's plan allows; and
        # every voice deleted, in turn.
        self.voice_account: dict[str, str] = {}
        self.voice_room: int | None = None
        self.voices_deleted: list[str] = []
        self.edits = 0
        # The purpose and the size of every picture made from other pictures, in turn.
        self.edits_asked: list[tuple[str | None, str]] = []
        # The prompt and the pictures, in order, of every picture made from other pictures,
        # and the prompt of every picture drawn from words alone, in turn.
        self.edits_sent: list[tuple[str, list[bytes]]] = []
        self.draws_sent: list[str] = []
        # Pictures a test draws itself from the pictures sent, by purpose (see `draws`).
        self._drawings: dict[str, Callable[[Sequence[bytes]], bytes]] = {}
        # Where each picture was drawn, in turn: "openai", or "azure" once OpenAI refused for
        # money.
        self.pictures_drawn_on: list[str] = []
        self.picture_qualities: list[PictureQuality] = []
        # Every script the fake has been asked to speak, so a test can show that work paid
        # for once was not paid for again.
        self.spoken: list[str] = []
        # What each audio the fake spoke says, so hearing it gives back those words.
        self.heard: dict[bytes, str] = {}
        # Every audio the fake was asked to transcribe.
        self.transcribed: list[bytes] = []
        # The id of every clip the fake was asked to make, and of every one it handed over.
        self._clip_ids = itertools.count(1)
        self.clips_submitted: list[str] = []
        self.clips_downloaded: list[str] = []
        # What each clip was asked for with, in turn: its seconds, whether it speaks audio,
        # and its motion prompt.
        self.clips_asked: list[tuple[float, bool, str]] = []
        # What each B-roll clip was sent, in turn: its starting picture or example pictures,
        # its reference videos (each piece's file, the seconds of its page video it holds and
        # any trim), its seconds and its prompt.
        self.broll_clips_asked: list[dict[str, Any]] = []
        # How much shorter than asked each silent clip is made, as a real model's may be.
        self.clips_short_by = 0.0
        # The audio each clip asked for speaks, and each clip made, by its id.
        self._clip_audio: dict[str, bytes] = {}
        self.clips: dict[str, bytes] = {}
        # Every piece of music made, in turn.
        self.music: list[bytes] = []
        # The prompt and the picture of every picture asked to be relit, in turn.
        self.relights_sent: list[tuple[str, bytes]] = []
        # The picture of every picture asked to be enlarged, in turn.
        self.upscales_sent: list[bytes] = []
        # The box of every thing asked to be cut from a picture, in turn, and what makes its
        # mask (from the picture and the box) when a test sets it.
        self.cuts_sent: list[tuple[int, int, int, int]] = []
        self.cuts_thing: Callable[[bytes, tuple[int, int, int, int]], bytes] | None = None
        # The words and the picture of every look in a picture, in turn, and what a test
        # finds in a picture itself (see `sees`).
        self.looks_sent: list[tuple[str, bytes]] = []
        self._seeing: Callable[[bytes, str], list[bytes]] | None = None
        # Every turn an agent was asked to take, as it was sent, pictures and all.
        self.turns_taken: list[TurnRequest] = []
        # The summary of its reasoning every agent's turn comes with, as a real model gives
        # one when asked: none unless a test sets it.
        self.reasoning = ""
        # Every answer the fake was asked for, other than a turn or a watched video, as it was
        # sent: what the model was told and handed.
        self.asked: list[ModelRequest[Any]] = []

    def respond(
        self, purpose: str, *outcomes: Outcome, provider: TextProvider | None = None
    ) -> None:
        """Script either text service separately, or any service when no provider is named."""
        if provider is None:
            self._scripts[purpose].extend(outcomes)
        else:
            self._provider_scripts.setdefault((provider, purpose), deque()).extend(outcomes)

    def answer_unscripted(
        self,
        purpose: str,
        answer: Callable[[Any], dict[str, Any] | Turn],
        *,
        provider: TextProvider | None = None,
    ) -> None:
        """Answer every call or turn for `purpose` that has nothing scripted with what
        `answer` makes from the request, rather than failing: output for a call, a turn for
        an agent."""
        if provider is None:
            self._unscripted[purpose] = answer
        else:
            self._provider_unscripted[provider, purpose] = answer

    def draws(self, purpose: str, drawing: Callable[[Sequence[bytes]], bytes]) -> None:
        """Make every picture for `purpose` with `drawing`, from the pictures it is sent, in
        place of the plain picture of its own the fake makes."""
        self._drawings[purpose] = drawing

    def sees(self, seeing: Callable[[bytes, str], list[bytes]]) -> None:
        """Answer every look in a picture with the masks `seeing` finds, from the picture (a
        JPEG) and the words, in place of finding nothing."""
        self._seeing = seeing

    def left(self, purpose: str) -> int:
        """How many scripted outcomes for `purpose` haven't been used yet."""
        return len(self._scripts[purpose]) + sum(
            len(scripted)
            for (_, scripted_purpose), scripted in self._provider_scripts.items()
            if scripted_purpose == purpose
        )

    def scripts_left(self) -> dict[str, int]:
        """Every purpose with scripted outcomes not used yet, and how many."""
        purposes = set(self._scripts) | {purpose for _, purpose in self._provider_scripts}
        return {purpose: left for purpose in purposes if (left := self.left(purpose))}

    def complete[Out: BaseModel](
        self, request: ModelRequest[Out], *, on_openai: bool = False
    ) -> ModelReply[Out]:
        self.asked.append(request)
        provider = self._text_provider(on_openai)
        unscripted = self._provider_unscripted.get((provider, request.purpose))
        unscripted = unscripted or self._unscripted.get(request.purpose)
        script = self._script(request.purpose, provider)
        if unscripted is not None and not script:
            outcome: dict[str, Any] | Turn = unscripted(request)
        else:
            outcome = self._next(request.purpose, provider)
        assert isinstance(outcome, dict), f"{request.purpose!r} was scripted a turn, not output"
        try:
            output = request.output.model_validate(outcome)
        except ValidationError as error:
            # Match the adapter's handling of an answer that breaks the output's rules.
            raise AnswerBrokeItsRules(
                f"{request.model} gave an answer for {request.purpose} that could not be "
                f"read: {error}",
                input_tokens=self.INPUT_TOKENS,
                output_tokens=self.OUTPUT_TOKENS,
            ) from error
        return ModelReply(
            output=output, input_tokens=self.INPUT_TOKENS, output_tokens=self.OUTPUT_TOKENS
        )

    def _text_provider(self, on_openai: bool) -> TextProvider:
        return "azure" if settings.OPENAI_TEXT_ON_AZURE and not on_openai else "openai"

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        self.turns_taken.append(request)
        if request.model.startswith("claude-"):
            _refuse_prefill(request)
        provider = self._text_provider(on_openai)
        unscripted = self._provider_unscripted.get((provider, request.purpose))
        unscripted = unscripted or self._unscripted.get(request.purpose)
        if unscripted is not None and not self._script(request.purpose, provider):
            outcome: dict[str, Any] | Turn = unscripted(request)
        else:
            outcome = self._next(request.purpose, provider, request)
        assert isinstance(outcome, Turn), f"{request.purpose!r} was scripted output, not a turn"
        return TurnReply(
            turn=_as_the_tools_take(outcome, request.tools),
            input_tokens=self.INPUT_TOKENS,
            output_tokens=self.OUTPUT_TOKENS,
            reasoning=self.reasoning,
        )

    def _script(self, purpose: str, provider: TextProvider | None) -> deque[Outcome]:
        if provider is not None:
            scripted = self._provider_scripts.get((provider, purpose))
            if scripted:
                return scripted
            if (provider, purpose) in self._provider_unscripted:
                return deque()
        return self._scripts[purpose]

    def _next(
        self,
        purpose: str,
        provider: TextProvider | None = None,
        request: TurnRequest | None = None,
    ) -> dict[str, Any] | Turn:
        script = self._script(purpose, provider)
        if not script:
            raise AssertionError(f"No scripted model response left for {purpose!r}")
        outcome = script.popleft()
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, InParts):
            assert request is not None, f"{purpose!r} was scripted a turn, not output"
            return outcome.play(request)
        if callable(outcome):
            return outcome()
        return outcome

    def draw(
        self,
        *,
        model: str,
        prompt: str,
        quality: PictureQuality = "high",
        on_azure: bool = False,
    ) -> Picture:
        self.pictures_drawn_on.append("azure" if on_azure else "openai")
        self.picture_qualities.append(quality)
        self.draws_sent.append(prompt)
        self._fail_if_scripted("draw_person")
        portrait = io.BytesIO()
        PIL.Image.new("RGB", (72, 128), "tan").save(portrait, format="PNG")
        return Picture(
            data=portrait.getvalue(),
            input_tokens=self.INPUT_TOKENS,
            output_tokens=self.OUTPUT_TOKENS,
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
    ) -> Picture:
        self.pictures_drawn_on.append("azure" if on_azure else "openai")
        self.picture_qualities.append(quality)
        # An error scripted for the edit's own purpose, else, as older tests script any
        # edit's, for the starting picture's.
        purpose = EDITING_FOR.get()
        self.edits_asked.append((purpose, size))
        self.edits_sent.append((prompt, list(pictures)))
        self._fail_if_scripted(
            purpose if purpose is not None and self._scripts[purpose] else "make_starting_picture"
        )
        self.edits += 1
        made = io.BytesIO()
        if purpose in self._drawings:
            made.write(self._drawings[purpose](pictures))
        else:
            # Each picture made is its own, as a real model's would be.
            PIL.Image.new("RGB", (72, 128), (self.edits, 120, 90)).save(made, format="PNG")
        return Picture(
            data=made.getvalue(),
            input_tokens=self.INPUT_TOKENS,
            output_tokens=self.OUTPUT_TOKENS,
            picture_input_tokens=self.INPUT_TOKENS // 2,
        )

    def transcribe(self, *, model: str, audio: bytes) -> Transcription:
        purpose = TRANSCRIBING_FOR.get()
        script = self._scripts[purpose]
        scripted = (
            self._next(purpose)
            if script
            else self._unscripted[purpose](audio)
            if purpose in self._unscripted
            else None
        )
        assert not isinstance(scripted, Turn), f"{purpose!r} was scripted a turn"
        self.transcribed.append(audio)
        # Unscripted, audio the fake didn't speak has nothing said in it.
        text = scripted["text"] if scripted else self.heard.get(audio, "")
        if scripted and "words" in scripted:
            words = tuple(Word(**word) for word in scripted["words"])
        else:
            # Heard evenly spaced, at the pace the fake speaks.
            pace = 1 / self.words_per_second
            start = self.pause_seconds
            words = tuple(
                Word(
                    text=word,
                    start=round(start + i * pace, 3),
                    end=round(start + (i + 1) * pace, 3),
                )
                for i, word in enumerate(text.split())
            )
        with wave.open(io.BytesIO(audio)) as file:
            seconds = file.getnframes() / file.getframerate()
        return Transcription(text=text, words=words, audio_seconds=seconds)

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
        self._fail_if_scripted("make_clip")
        video_id = f"video-{next(self._clip_ids)}"
        self.clips_submitted.append(video_id)
        self.broll_clips_asked.append(
            {
                "starting_picture": starting_picture,
                **({"end_picture": end_picture} if end_picture is not None else {}),
                "example_pictures": list(example_pictures),
                "reference_videos": [
                    {
                        "file": sent.data,
                        "start": sent.piece.start,
                        "end": sent.piece.end,
                        "seconds": sent.piece.seconds,
                        "trim": sent.piece.trim,
                    }
                    for sent in reference_videos
                ],
                "seconds": seconds,
                "prompt": prompt,
            }
        )
        duration = seconds - self.clips_short_by
        if re.search(r"<d>\[English\].*</d>", prompt, re.DOTALL):
            audio = io.BytesIO()
            with wave.open(audio, "wb") as file:
                file.setnchannels(1)
                file.setsampwidth(2)
                file.setframerate(self.SAMPLE_RATE)
                file.writeframes(_tone_frames(duration, self.SAMPLE_RATE, hertz=self.VOICE_HERTZ))
            self._clip_audio[video_id] = audio.getvalue()
        else:
            self._clip_audio[video_id] = _silence(seconds=duration)
        # Another concurrent fake request may append while its tone is generated.
        return video_id

    def status(self, *, video_id: str) -> ClipStatus:
        scripted = self._next("collect_clip") if self._scripts["collect_clip"] else None
        assert not isinstance(scripted, Turn), "'collect_clip' was scripted a turn"
        if scripted is None:
            return ClipStatus(state="completed", video_url=f"https://fake.fal/{video_id}.mp4")
        return ClipStatus(state=scripted["state"], error=scripted.get("error"))

    def download(self, *, url: str) -> bytes:
        video_id = url.removeprefix("https://fake.fal/").removesuffix(".mp4")
        self.clips_downloaded.append(video_id)
        if video_id not in self.clips:
            self.clips[video_id] = _clip(video_id, self._clip_audio.get(video_id))
        return self.clips[video_id]

    def relight(self, *, model: str, prompt: str, picture: bytes) -> bytes:
        """The picture as it was sent, or as a test's drawing for "relight_pasted_product"
        makes it from it (see `draws`)."""
        self.relights_sent.append((prompt, picture))
        self._fail_if_scripted(RELIGHT)
        drawing = self._drawings.get(RELIGHT)
        return drawing([picture]) if drawing is not None else picture

    def upscale(self, *, model: str, picture: bytes, timeout: float) -> bytes:
        """The picture at twice its size, or as a test's drawing for "sharpen_shop_photo"
        makes it from it (see `draws`)."""
        self.upscales_sent.append(picture)
        self._fail_if_scripted(UPSCALE)
        drawing = self._drawings.get(UPSCALE)
        if drawing is not None:
            return drawing([picture])
        with PIL.Image.open(io.BytesIO(picture)) as opened:
            big = opened.resize((opened.width * 2, opened.height * 2))
        out = io.BytesIO()
        big.save(out, format="PNG")
        return out.getvalue()

    def segment_by_box(
        self, *, model: str, picture: bytes, box: tuple[int, int, int, int], timeout: float
    ) -> list[bytes]:
        """One mask of the thing in `box`: the box filled, or as `cuts_thing` makes it."""
        self.cuts_sent.append(box)
        self._fail_if_scripted(CUT_THING)
        if self.cuts_thing is not None:
            return [self.cuts_thing(picture, box)]
        with PIL.Image.open(io.BytesIO(picture)) as opened:
            size = opened.size
        mask = PIL.Image.new("L", size, 0)
        mask.paste(255, box)
        out = io.BytesIO()
        mask.save(out, format="PNG")
        return [out.getvalue()]

    def see(self, *, model: str, picture: bytes, prompt: str, timeout: float) -> list[bytes]:
        """No mask, or what a test's `sees` finds in the picture."""
        self.looks_sent.append((prompt, picture))
        self._fail_if_scripted(SEE)
        return [] if self._seeing is None else self._seeing(picture, prompt)

    def compose(self, *, model: str, prompt: str, seconds: int) -> bytes:
        self._fail_if_scripted("make_music")
        # A low hum, so a test can hear it under the voice's higher tone, but for its first
        # sound, which numbers it: each piece made is its own, as real music would be.
        music = io.BytesIO()
        with wave.open(music, "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(self.SAMPLE_RATE)
            played = self.music_final_hit if self.music_final_hit is not None else seconds
            frames = _tone_frames(played, self.SAMPLE_RATE, hertz=self.MUSIC_HERTZ)
            if self.music_beat_every is not None:
                frames = _with_knocks(
                    frames, self.SAMPLE_RATE, self.MUSIC_FIRST_BEAT, self.music_beat_every
                )
            if self.music_final_hit is not None:
                frames += _final_hit(self.SAMPLE_RATE, self.FINAL_HIT_HERTZ, self.SONG_RING_SECONDS)
            elif self.music_fades_out:
                frames = _faded_out(frames, self.SAMPLE_RATE, seconds=6.0)
            file.writeframes((len(self.music) + 1).to_bytes(2, "little") + frames[2:])
        self.music.append(music.getvalue())
        return self.music[-1]

    def _fail_if_scripted(self, purpose: str) -> None:
        """Raise the error scripted next for `purpose`, if any: a callable scripted is called
        first, as something that happens while the work is done, and may raise one."""
        script = self._scripts[purpose]
        if script:
            outcome = script.popleft()
            if callable(outcome):
                outcome()
            if isinstance(outcome, BaseException):
                raise outcome


# The purpose of relighting a pasted product (jobs/paste_relight.py).
RELIGHT = "relight_pasted_product"
# The purpose of enlarging a small shop photo (jobs/sharpen.py).
UPSCALE = "sharpen_shop_photo"
# The purpose of cutting one thing out of a shop photo by its box (jobs/photo_pieces.py).
CUT_THING = "cut_thing_from_photo"
# The purpose of tracing what lies on the product, or hands, in a picture (jobs/hand_front.py).
SEE = "see_in_picture"
# The purpose of naming what lies on a pasted product (jobs/hand_front.py).
NAME_ON_PRODUCT = "name_things_on_product"


# The colour of each clip made, in turn, so a test can see which clip plays where.
COLOURS = ("red", "lime", "blue", "yellow")


def _clip(video_id: str, audio: bytes | None) -> bytes:
    """A tiny real clip that speaks `audio` for as long as it lasts, over a plain picture:
    a second of silence for a clip not asked for through the fake. Each clip made is its
    own, as a real one would be: its id is written into it, and video-1 is red, video-2
    lime, and so on through COLOURS."""
    colour = COLOURS[(int(video_id.rsplit("-", 1)[-1]) - 1) % len(COLOURS)]
    with tempfile.TemporaryDirectory() as folder:
        speaks = f"{folder}/audio.wav"
        made = f"{folder}/clip.mp4"
        said = audio or _silence(seconds=1)
        with open(speaks, "wb") as file:
            file.write(said)
        with wave.open(io.BytesIO(said)) as heard:
            seconds = heard.getnframes() / heard.getframerate()
        subprocess.run(
            [
                settings.FFMPEG,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c={colour}:s=72x128:r=25",
                "-i",
                speaks,
                # Exactly as long as the audio: -shortest can run a busy machine's clip on.
                "-t",
                str(seconds),
                "-pix_fmt",
                "yuv420p",
                "-metadata",
                f"title={video_id}",
                made,
            ],
            check=True,
            capture_output=True,
            # No timeout: waiting with one sleeps in a loop, and a test's fake clock would
            # count those sleeps as time passing while the clip is collected.
        )
        with open(made, "rb") as file:
            return file.read()


def _silence(*, seconds: float) -> bytes:
    audio = io.BytesIO()
    with wave.open(audio, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(FakeModel.SAMPLE_RATE)
        file.writeframes(_silence_frames(seconds, FakeModel.SAMPLE_RATE))
    return audio.getvalue()


def _silence_frames(seconds: float, rate: int) -> bytes:
    return b"\0\0" * round(seconds * rate)


def _with_knocks(frames: bytes, rate: int, first: float, every: float) -> bytes:
    """`frames` with a short loud knock every `every` seconds from `first`."""
    samples = bytearray(frames)
    length = round(0.03 * rate)
    at = first
    while round(at * rate) + length < len(samples) // 2:
        start = round(at * rate)
        for i in range(length):
            value = round(30000 * (1 - i / length) * (1 if i % 2 else -1))
            samples[(start + i) * 2 : (start + i) * 2 + 2] = value.to_bytes(
                2, "little", signed=True
            )
        at += every
    return bytes(samples)


def _final_hit(rate: int, hertz: int, ring: float) -> bytes:
    """A loud hit of a tone that decays to silence over `ring` seconds, then a second of
    silence."""
    count = round(ring * rate)
    decay = np.exp(-6.0 * np.arange(count) / count) * np.linspace(1, 0, count)
    tone = 24000 * decay * np.sin(2 * np.pi * hertz * np.arange(count) / rate)
    return tone.round().astype("<i2").tobytes() + b"\x00\x00" * rate


def _faded_out(frames: bytes, rate: int, *, seconds: float) -> bytes:
    """`frames` whose last `seconds` fade to silence."""
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float64)
    count = min(len(samples), round(seconds * rate))
    samples[len(samples) - count :] *= np.linspace(1, 0, count)
    return samples.round().astype("<i2").tobytes()


@functools.cache
def _tone_frames(seconds: float, rate: int, *, hertz: int) -> bytes:
    """A steady tone at `hertz`, loud enough to be heard over silence. Kept once made: a
    test suite asks for the same few tones thousands of times."""
    return b"".join(
        round(8000 * math.sin(2 * math.pi * hertz * i / rate)).to_bytes(2, "little", signed=True)
        for i in range(round(seconds * rate))
    )
