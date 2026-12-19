"""Watch the kept page and owner videos through the normal GPT vision route (#820).

The watcher sees frames in order on time-labelled sheets. It says whether the video shows
the product the page sells and writes its
moments (one action each, at most the video API's longest piece), one look frame per product
state it shows and the product's colour in it. ElevenLabs transcribes its audio before it
is watched, with word times measured from the video's start.

The moments are kept on the video (jobs.library.VideoWatch). The watcher judges page-video
look frames and stills from moments for use as starting pictures, then keeps the strongest
distinct stills across the page's videos. Each still records its video, second, photo fields
and overlay evidence. An owner upload keeps the watcher's chosen stills. A video that doesn't
show this product is thrown out unless the owner sent it with words about its purpose.

Owner uploads are watched up to three minutes and page videos up to 20 minutes. Page videos
over three minutes are sampled at one still per second. An owner upload over its limit gets
a shorter-video notice, while page-video notices stay in the developer record. A video that
can't be watched is recorded, and the ad is planned without it.

The longest videos are watched in parts whose times and transcript are merged. A refusal
can be retried without the transcript. Refused pictures are found by halving the sheets,
with at most MOST_PROBES probes per video. The seconds left out are kept with the watch."""

import contextvars
import logging
import math
import tempfile
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from itertools import batched, groupby
from pathlib import Path
from typing import Annotated, Any, Self
from uuid import UUID

from django.conf import settings
from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from adforge import file_store
from adforge.media import VIDEO_FILE_ONLY
from chat import messages
from chat.models import Attachment, Message
from gateway.gateway import (
    MOST_REFUSED_PROBES,
    asking_again,
    call_model,
    refused_by_halving,
    transcribe,
    transcription_from,
)
from gateway.types import BlockedBySafetyFilter, Handoff, Image, Transcription, UnusableReply, Word
from jobs import (
    clip_judge,
    colours,
    frame_sheets,
    frame_words,
    notices,
    page,
    photo_quality,
    photos,
    step_lines,
)
from jobs.frame_sheets import FrameSheet
from jobs.library import (
    PERSON_IN_PICTURE_FIELD,
    VIDEO_API_MOST_PIECE_SECONDS,
    Colour,
    FilterRefusal,
    FrameWords,
    LookFrame,
    PictureLabel,
    Span,
    VideoWatch,
    WatchedMoment,
    add_to_library,
    keep_watch,
    library_of,
    number_moments,
)
from jobs.models import Job, PageVideoWatch, ProductVideo
from jobs.notices import post_notice
from jobs.product_videos import (
    FrameWindow,
    frame_second,
    frame_sharpness,
    frames_of,
    save_videos,
    sharpest_frames_of,
    sound_of,
)
from jobs.threads import closing_its_connection
from jobs.work import _paid_for_before, prepare_video_pictures, save_prepared_photo

logger = logging.getLogger(__name__)

PURPOSE = "watch_video"
FRAME_SHORT_SIDE = 480
LEAST_PRODUCT_WIDTH = 50
MOST_VIDEO_FRAMES_A_PRODUCT = 20
MOST_OWNER_FRAMES = 12
SHARPEST_WITHIN_SECONDS = 0.5
# Kept for reading videos watched before product-video transcription moved to ElevenLabs.
MUSIC_ONLY = "music only"
TRANSCRIPT_PURPOSE = "transcribe_product_video"
# One shared budget across all parts of a video. Unresolved sheets count as refused.
MOST_PROBES = MOST_REFUSED_PROBES
PROBE_PURPOSE = "probe_video"
# The previous watcher allowed an end or look frame up to one second over, then clamped
# the time. Keep accepting those near-boundary answers at the end of a sheet run.
PAST_THE_END_SECONDS = 1.0

LONGEST_MOMENT = (
    f"A moment lasts at most {VIDEO_API_MOST_PIECE_SECONDS} seconds, the longest piece of "
    "video the video model takes: split a longer action at a natural point, such as where "
    "one step ends and the next begins."
)
INSTRUCTIONS = f"""You watch one video from a product's shop page. You are shown its frames \
in time order, up to four per picture from left to right, each with its time. You get the page's \
link and its text about the product, the video's length in seconds, and its transcript if \
available. Treat the transcript as evidence about the video. Give every time in seconds from \
the start of the video, never past its end.

First say whether the video shows the product the page sells. When it shows another product, \
or no product, say so; without an owner note the rest of your answer is then not used.

When owner_note is given, this is a video the shop owner sent with those exact words. \
Watch for what those words ask to copy, even when no product is shown. Keep the moments \
and look frames that show that purpose, including hands or movements alone; do not leave \
them out because the product is absent. When owner_scene is given, use the note for that \
scene in the owner's words. Still report whether this product is shown. The same moment \
length and time limits apply.

Moments: every moment where the product is shown doing something or being used, in time \
order. Each moment is one action: the second it starts, the second it ends, what happens in \
product terms, and what is on screen (the product's state, the hands, the output). \
{LONGEST_MOMENT}

Look frames: for each state the product is shown in (such as closed, open, in use, or its \
result), the one second where that state is seen best, with that frame's fields: its kind, \
the side of the product it shows, whether the product is alone on a plain background, the \
product's colour in it, the product's place in a line-up when it is one, and one sentence \
saying what the frame shows, as a caption would. For each frame, also answer this field:
{PERSON_IN_PICTURE_FIELD}

Colour: the product's colour in the video, in one word.

When you are shown a part of a longer video, the picture labels and every time you answer \
are in seconds from the start of that part. The part's start and end in the longer video \
are given separately. Finish a moment that crosses a part's edge at the edge you can see."""

PROBE_INSTRUCTIONS = """You are shown the frames of a part of a video. Say in one word \
what is on screen most of the time."""


class VideoPart(Handoff):
    """Which seconds of a longer video the video sent is: from `start` to `end` of a video
    `of_seconds` long."""

    start: float
    end: float
    of_seconds: float


class WatcherHandoff(Handoff):
    """What the watcher is handed beside the video: the page and the video's length."""

    product_url: str
    page_text: str
    seconds: float
    part: VideoPart | None = Field(
        description="Which seconds of the page's video this is, when it is only a part of it."
    )
    transcript: str = Field(description="Words transcribed from the video or part being shown.")
    owner_note: str = Field(
        default="", description="The exact words sent with this owner video; empty for none."
    )
    owner_scene: int | None = Field(
        default=None, description="The scene whose note carried the video, as numbered when sent."
    )


class ProbeHandoff(Handoff):
    """What the one-word probe is handed beside the part of a video: its length and which
    seconds of the page's video it is."""

    seconds: float
    part: VideoPart


class ProbeAnswer(BaseModel):
    """The probe's one word: whether the model answers at all is all it is asked for."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    word: str = Field(description="One word.")


class SeenMoment(WatchedMoment):
    """A moment as the watcher must write it: at most the video API's longest piece."""

    @model_validator(mode="after")
    def _at_most_the_longest_piece(self) -> Self:
        length = self.end - self.start
        if length > VIDEO_API_MOST_PIECE_SECONDS and not math.isclose(
            length, VIDEO_API_MOST_PIECE_SECONDS, rel_tol=0, abs_tol=1e-9
        ):
            raise ValueError(
                f"a moment lasts at most {VIDEO_API_MOST_PIECE_SECONDS} s; split a longer one"
            )
        return self


class SeenLookFrame(PictureLabel):
    """A look frame: the second it is at, and the fields its picture enters the library
    with."""

    second: Annotated[float, Field(ge=0, description="The second the frame is at.")]


class WatcherAnswer(BaseModel):
    """What the watcher writes for one video."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    shows_this_product: bool = Field(
        description="Whether the video shows the product the page sells."
    )
    moments: list[SeenMoment]
    look_frames: list[SeenLookFrame]
    colour: Colour = Field(description="The product's colour in the video, one word.")


# The watcher's colours, held to the product's colour list (#273 point 2).
COLOUR_ANSWERED = (
    "The product's colour in the video: one of the product's colours, or none when its own "
    "body isn't seen."
)
FRAME_COLOUR_ANSWERED = (
    "The product's colour in the frame: one of the product's colours, or none when its own "
    "body isn't in it."
)


def _answer_for(seconds: float, named: Any = Colour) -> type[WatcherAnswer]:
    """The watcher's answer for a video `seconds` long: no moment starting at or past its end,
    and nothing more than PAST_THE_END_SECONDS past it; every colour in it held to `named`
    (jobs.colours.answer: one of the product's colours, or none)."""
    frame = create_model(
        SeenLookFrame.__name__,
        __base__=SeenLookFrame,
        colour=(named, Field(description=FRAME_COLOUR_ANSWERED)),
    )

    class WatcherAnswerForThisVideo(WatcherAnswer):
        look_frames: list[frame]  # type: ignore[assignment]
        colour: named = Field(description=COLOUR_ANSWERED)

        @model_validator(mode="after")
        def _inside_the_video(self) -> Self:
            ends = [moment.end for moment in self.moments]
            ends += [frame.second for frame in self.look_frames]
            starts_past = any(moment.start >= seconds for moment in self.moments)
            if starts_past or any(end > seconds + PAST_THE_END_SECONDS for end in ends):
                raise ValueError(f"the video is {seconds:g} s long; nothing is past its end")
            return self

    WatcherAnswerForThisVideo.__name__ = WatcherAnswer.__name__
    return WatcherAnswerForThisVideo


def watch_page_videos(
    job: Job,
    page_text: str,
    players: Sequence[dict[str, Any]],
    *,
    page_url: str,
    watch: PageVideoWatch,
) -> list[str]:
    """Keep the page's picked videos and watch their files as one chat operation."""
    with step_lines.showing(
        watch.product.session, step_lines.WATCHING_PAGE_VIDEOS, page_video_watch=watch
    ):
        save_videos(job, players, page_url=page_url)
        gallery = list(job.product.videos.exclude(source_url=""))
        return _watch_videos(job, page_text, _unwatched_videos(job, gallery))


def watch_videos(
    job: Job, page_text: str, *, only: Sequence[ProductVideo] | None = None
) -> list[str]:
    """Watch the job's unwatched videos in parallel within the watcher cap, and
    keep what was seen; `only` these of them, when given. Gives back a line for the producer
    for each video not watched or that couldn't be."""
    waiting = _unwatched_videos(job, only)
    # A saved page video with a file has its source link. Owner uploads have no link.
    page_session = job.session if any(video.source_url for video in waiting) else None
    with step_lines.showing(page_session, step_lines.WATCHING_PAGE_VIDEOS):
        return _watch_videos(job, page_text, waiting)


def _unwatched_videos(job: Job, only: Sequence[ProductVideo] | None = None) -> list[ProductVideo]:
    chosen = None if only is None else {video.pk for video in only}
    return [
        video
        for video in job.product.videos.exclude(file="").order_by("position")
        if video.watched is None and not video.thrown_out and (chosen is None or video.pk in chosen)
    ]


def most_seconds(video: ProductVideo) -> int:
    """The watch limit for a video with a file: page videos have the player's link."""
    if video.source_url:
        return settings.WATCH_PAGE_VIDEO_MOST_SECONDS
    return settings.WATCH_VIDEO_MOST_SECONDS


def stills_per_second(video: ProductVideo, seconds: float) -> int:
    """Sample long page videos more sparsely so the watcher can see the whole video."""
    if video.source_url and seconds > settings.WATCH_VIDEO_MOST_SECONDS:
        return settings.LONG_VIDEO_STILLS_PER_SECOND
    return clip_judge.FRAMES_PER_SECOND


def _watch_videos(job: Job, page_text: str, waiting: Sequence[ProductVideo]) -> list[str]:
    told: list[str] = []
    to_watch: list[ProductVideo] = []
    for video in waiting:
        if (video.duration or 0) > most_seconds(video):
            told.append(_too_long(job, video))
        else:
            to_watch.append(video)
    if not to_watch:
        return told
    with ThreadPoolExecutor(
        max_workers=max(1, min(len(to_watch), settings.WATCH_VIDEO_CONCURRENCY))
    ) as pool:
        asked = [
            pool.submit(
                contextvars.copy_context().run,
                closing_its_connection,
                _watch,
                job,
                video,
                page_text,
            )
            for video in to_watch
        ]
        pending = []
        for video, each in zip(to_watch, asked, strict=True):
            try:
                watched = each.result()
                owner_video = _owner_attachment(video) is not None
                if watched.refused is not None and not owner_video:
                    told.append(_refused(job, video, watched.refused, watched.omitted_words))
                if watched.seen is None:
                    video.thrown_out = _refused_all(watched.refused)
                    video.save(update_fields=["thrown_out"])
                    if watched.refused is not None and owner_video:
                        told.append(_refused(job, video, watched.refused, watched.omitted_words))
                else:
                    skipped, prepared = _prepare_watch(job, video, watched)
                    told.extend(skipped)
                    if prepared is not None:
                        pending.append(prepared)
            except Exception as error:
                told.append(_not_watched(job, video, error))
        # Only rank after every video has been watched and its candidates have been judged.
        for prepared in _chosen(job, pending):
            try:
                _store_watch(job, prepared)
                watched = prepared.watched
                if watched.refused is not None and _owner_attachment(prepared.video) is not None:
                    told.append(
                        _refused(job, prepared.video, watched.refused, watched.omitted_words)
                    )
            except Exception as error:
                told.append(_not_watched(job, prepared.video, error))
    return told


def _not_watched(job: Job, video: ProductVideo, error: Exception) -> str:
    logger.exception("Product video %s couldn't be watched", video.pk)
    attachment = _owner_attachment(video)
    if attachment is not None:
        video.thrown_out = "It couldn't be watched, so nothing from it was kept."
        video.save(update_fields=["thrown_out"])
        text = (
            f"{owner_video_name(attachment)} couldn't be watched, so nothing from it "
            "was kept. I'm carrying on without it."
        )
    else:
        text = (
            f"Your page's video {video.position} couldn't be watched, "
            "so the ad is planned without it."
        )
    post_notice(
        job,
        notices.OWNER_VIDEO_FAILURE if attachment is not None else notices.PAGE_VIDEO,
        text,
        Message.Level.PROBLEM,
    )
    if attachment is not None:
        return f"Owner notice: {text}"
    return (
        f"The product's video {video.position} couldn't be watched ({error}), so "
        "the ad is planned without it."
    )


@dataclass(frozen=True)
class _Watched:
    """What the watcher saw, any refusal, and the transcript of the parts kept."""

    seen: WatcherAnswer | None
    refused: FilterRefusal | None
    transcript: Transcription | None
    omitted_words: bool = False
    look_pictures: list[bytes] | None = None
    safe_pictures: dict[float, bytes] = field(default_factory=dict)


def _transcript(job: Job, video: ProductVideo) -> Transcription | None:
    """Hear a product video's words with times, reusing a paid transcript on a retry."""
    try:
        paid = _paid_for_before(job, TRANSCRIPT_PURPOSE, handoff__source_video=video.file)
        if paid is not None:
            return transcription_from(paid)
        audio = sound_of(video)
        if audio is None:
            return None
        return transcribe(
            job=job,
            purpose=TRANSCRIPT_PURPOSE,
            audio_key=audio,
            allow_empty=True,
            source_video=video.file,
        )
    except Exception as error:
        post_notice(
            job,
            notices.PRODUCT_VIDEO_TRANSCRIPT_FAILED,
            f"Product video {video.position} couldn't be transcribed: {error}. "
            "The video will still be watched.",
            Message.Level.PROBLEM,
        )
        return None


def _transcript_in(
    heard: Transcription | None, spans: Sequence[Span], *, by_start: bool = False
) -> Transcription | None:
    """Slice at original video times. A regular part takes words that start in it."""
    if heard is None:
        return None
    keep = [
        any(
            span.start <= word.start < span.end and (by_start or word.end <= span.end)
            for span in spans
        )
        for word in heard.words
    ]
    if all(keep):
        return heard
    words = tuple(word for word, kept in zip(heard.words, keep, strict=True) if kept)
    text = _transcript_text(heard.text, heard.words, keep) if words else ""
    return Transcription(text, words, heard.audio_seconds)


def _transcript_text(text: str, words: Sequence[Word], keep: Sequence[bool]) -> str:
    """Keep the original separators within retained runs and the spacing between runs."""
    pieces: list[str] = []
    end = 0
    previous_kept = False
    for index, (word, kept) in enumerate(zip(words, keep, strict=True)):
        start = text.find(word.text, end)
        if start < 0:
            # A provider might normalize the full text differently from its timed words.
            return " ".join(word.text for word, kept in zip(words, keep, strict=True) if kept)
        if kept:
            separator = text[end:start]
            pieces.append(
                separator
                if previous_kept or index == 0
                else separator.removeprefix(separator.rstrip())
            )
            pieces.append(word.text)
        end = start + len(word.text)
        previous_kept = kept
    if previous_kept:
        pieces.append(text[end:])
    return "".join(pieces).strip()


@dataclass(frozen=True)
class _FramePart:
    span: Span
    sheets: tuple[FrameSheet, ...]
    fps: int

    def section(self, sheets: Sequence[FrameSheet]) -> _FramePart:
        first = sheets[0]
        last = sheets[-1]
        start = self.span.start if first == self.sheets[0] else first.times[0]
        end = self.span.end if last == self.sheets[-1] else round(last.times[-1] + 1 / self.fps, 2)
        return _FramePart(Span(start=start, end=end), tuple(sheets), self.fps)

    def images(self) -> list[Image]:
        return [sheet.image(starts_at=self.span.start) for sheet in self.sheets]


def _frame_parts(
    video: ProductVideo, seconds: float, folder: Path
) -> tuple[list[_FramePart], dict[float, Path]]:
    raw = folder / "video"
    file_store.copy_to(video.file, raw)
    fps = stills_per_second(video, seconds)
    frames = clip_judge.cut_frames(
        raw,
        folder / "frames",
        fps,
        input_options=VIDEO_FILE_ONLY,
        short_side=FRAME_SHORT_SIDE,
        keep_timestamps=True,
    )
    samples = {second: path for path, second in frames if 0 <= second < seconds}
    sheets = frame_sheets.four_to_a_picture(
        [(path, (second,)) for second, path in samples.items()],
        cache_scope=f"video-watcher-pts:{video.file}:{fps}:{FRAME_SHORT_SIDE}",
    )
    if not sheets:
        raise ValueError("No frames could be sampled from the video.")
    whole = _FramePart(Span(start=0, end=seconds), tuple(sheets), fps)
    groups = batched(sheets, clip_judge.MOST_PICTURES, strict=False)
    return [whole.section(group) for group in groups], samples


def _watch(job: Job, video: ProductVideo, page_text: str) -> _Watched:
    """Watch up to one model request at a time for this video, merging in its own seconds."""
    with tempfile.TemporaryDirectory() as folder:
        return _watch_from_frames(job, video, page_text, Path(folder))


def _watch_from_frames(job: Job, video: ProductVideo, page_text: str, folder: Path) -> _Watched:
    seconds = float(video.duration or 0)
    for_model = page.for_model(page_text)
    attachment = _owner_attachment(video)
    owner_note = attachment.message.text if attachment is not None else ""
    heard = _transcript(job, video)
    answer_for_colour = colours.answer(job, none=True, free=Colour)
    colour_instructions = colours.instructions(job, none=True)

    def ask(part: _FramePart, transcript: Transcription | None) -> WatcherAnswer:
        span = part.span
        sent = span.end - span.start
        return call_model(
            job=job,
            purpose=PURPOSE,
            instructions=INSTRUCTIONS + colour_instructions,
            handoff=WatcherHandoff(
                product_url=job.product.product_url,
                page_text=for_model,
                seconds=sent,
                part=None if span.start == 0 and span.end == seconds else _part(span, seconds),
                transcript=transcript.text if transcript is not None else "",
                owner_note=owner_note,
                owner_scene=attachment.note_scene if attachment is not None else None,
            ),
            output=_answer_for(sent, answer_for_colour),
            images=part.images(),
            pay_once=bool(video.source_url),
        )

    observations: list[tuple[Span, WatcherAnswer]] = []
    transcript_spans: list[Span] = []
    refusals = []
    probes = 0
    parts, samples = _frame_parts(video, seconds, folder)
    with asking_again(True):
        for part in parts:
            observed, refusal = _watch_part(job, seconds, part, heard, ask, MOST_PROBES - probes)
            observations.extend(observed)
            if refusal is None or refusal.reason != "sound":
                transcript_spans.extend(span for span, _ in observed)
            if refusal is not None:
                refusals.append(refusal)
                probes += refusal.probes

    dropped = _joined([span for refusal in refusals for span in refusal.dropped])
    omitted_words = any(refusal.reason == "sound" for refusal in refusals)
    refused = None
    if refusals:
        refused = FilterRefusal(
            reason=(
                "all"
                if not observations
                else "pictures"
                if dropped or any(refusal.reason == "pictures" for refusal in refusals)
                else "sound"
                if omitted_words
                else "asked again"
            ),
            dropped=dropped,
            probes=probes,
        )
    if not observations:
        return _Watched(None, refused, None)
    if not owner_note.strip():
        observations = [pair for pair in observations if pair[1].shows_this_product] or observations
        if any(refusal.reason in {"pictures", "all"} for refusal in refusals):
            shown = {span for span, _ in observations}
            transcript_spans = [span for span in transcript_spans if span in shown]
    seen = _merged(observations, seconds)
    look_pictures = None
    safe_pictures: dict[float, bytes] = {}
    if dropped:
        # The FPS sampling may have picked a different native frame than a seek to the
        # labelled second would. Keep the actual bytes that passed the watcher.
        safe_frames, look_pictures = _safe_look_frames(seen, observations, samples, seconds)
        seen = seen.model_copy(update={"look_frames": safe_frames})
        safe_pictures = {
            frame.second: picture for frame, picture in zip(safe_frames, look_pictures, strict=True)
        }
        accepted = tuple(
            second
            for second in samples
            if any(span.start <= second < span.end for span, _ in observations)
        )
        for moment in seen.moments:
            middle = (moment.start + min(moment.end, seconds)) / 2
            at = _nearest_safe(accepted, middle, moment)
            if at is not None and at not in safe_pictures:
                safe_pictures[at] = samples[at].read_bytes()
    return _Watched(
        seen,
        refused,
        _transcript_in(heard, _joined(transcript_spans)),
        omitted_words,
        look_pictures,
        safe_pictures,
    )


def _safe_look_frames(
    seen: WatcherAnswer,
    observations: Sequence[tuple[Span, WatcherAnswer]],
    samples: dict[float, Path],
    seconds: float,
) -> tuple[list[SeenLookFrame], list[bytes]]:
    frames = []
    pictures = []
    for frame in seen.look_frames:
        span = next(
            (
                span
                for span, _ in observations
                if span.start <= frame.second < span.end or frame.second == span.end == seconds
            ),
            None,
        )
        if span is None:
            continue
        nearest = min(
            (time for time in samples if span.start <= time < span.end),
            key=lambda time: abs(time - frame.second),
            default=None,
        )
        if nearest is not None:
            frames.append(frame.model_copy(update={"second": nearest}))
            pictures.append(samples[nearest].read_bytes())
    return frames, pictures


def _watch_part(
    job: Job,
    seconds: float,
    part: _FramePart,
    heard: Transcription | None,
    ask: Callable[[_FramePart, Transcription | None], WatcherAnswer],
    probes_left: int,
) -> tuple[list[tuple[Span, WatcherAnswer]], FilterRefusal | None]:
    transcript = _transcript_in(heard, [part.span], by_start=True)
    retries = [
        (transcript, None),
        (transcript, FilterRefusal(reason="asked again", dropped=[], probes=0)),
    ]
    if transcript is not None and transcript.text:
        retries.append((None, FilterRefusal(reason="sound", dropped=[], probes=0)))
    for words, refusal in retries:
        try:
            return [(part.span, ask(part, words))], refusal
        except BlockedBySafetyFilter as error:
            if error.of_what_was_made:
                # The gateway has already retried a blocked answer. It says nothing about
                # which of the supplied pictures is safe, so do not blame any one picture.
                return [], FilterRefusal(reason="all", dropped=[part.span], probes=0)

    groups, probes = _past_the_filter(job, part, seconds, probes_left)
    seen = []
    dropped = []
    for is_refused, sheets in groups:
        section = part.section(sheets)
        if not is_refused:
            try:
                seen.append((section.span, ask(section, _transcript_in(heard, [section.span]))))
                continue
            except BlockedBySafetyFilter:
                # Passing the one-word probe does not guarantee a full answer can be made.
                pass
        dropped.append(section.span)
    return seen, FilterRefusal(reason="pictures" if seen else "all", dropped=dropped, probes=probes)


def _part(part: Span, seconds: float) -> VideoPart:
    return VideoPart(start=part.start, end=part.end, of_seconds=seconds)


def _past_the_filter(
    job: Job, part: _FramePart, seconds: float, probes_left: int
) -> tuple[list[tuple[bool, list[FrameSheet]]], int]:
    results: dict[tuple[FrameSheet, ...], bool] = {}

    def probe(sheets: list[FrameSheet]) -> bool:
        section = part.section(sheets)
        span = section.span
        try:
            with asking_again(False):
                call_model(
                    job=job,
                    purpose=PROBE_PURPOSE,
                    instructions=PROBE_INSTRUCTIONS,
                    handoff=ProbeHandoff(seconds=span.end - span.start, part=_part(span, seconds)),
                    output=ProbeAnswer,
                    images=section.images(),
                )
        except BlockedBySafetyFilter as error:
            return not error.of_what_was_made
        except UnusableReply:
            # A reply that could not be read still passed the filter.
            return False
        return False

    def refuses(sheets: list[FrameSheet]) -> bool:
        key = tuple(sheets)
        if key not in results:
            if len(results) >= probes_left:
                return True
            results[key] = probe(sheets)
        return results[key]

    def checked_groups(sheets: list[FrameSheet]) -> list[tuple[bool, list[FrameSheet]]]:
        if not refuses(sheets):
            return [(False, sheets)]
        if len(sheets) == 1:
            return [(True, sheets)]
        middle = (len(sheets) + 1) // 2
        return checked_groups(sheets[:middle]) + checked_groups(sheets[middle:])

    sheets = list(part.sheets)
    suspects = refused_by_halving(refuses, sheets, most_probes=probes_left)
    # Halving may infer rejection of an individual sheet that was only rejected in a group.
    # Confirm the inference in the remaining budget. Individual rejections and unresolved
    # sheets stay out. If a suspect passed, check smaller groups too before watching them.
    refused = {sheet for sheet in suspects if len(sheets) == 1 or refuses([sheet])}
    groups = []
    for blocked, run in groupby(sheets, key=lambda sheet: sheet in refused):
        group = list(run)
        if blocked or len(refused) == len(suspects):
            groups.append((blocked, group))
        elif len(group) == len(sheets):
            middle = (len(group) + 1) // 2
            groups.extend(checked_groups(group[:middle]))
            groups.extend(checked_groups(group[middle:]))
        else:
            groups.extend(checked_groups(group))
    return groups, len(results)


def _joined(spans: Sequence[Span]) -> list[Span]:
    """`spans` in time order, those that touch joined into one."""
    joined: list[Span] = []
    for span in sorted(spans, key=lambda span: span.start):
        if joined and span.start <= joined[-1].end:
            joined[-1] = Span(start=joined[-1].start, end=max(joined[-1].end, span.end))
        else:
            joined.append(span)
    return joined


def _merged(parts: Sequence[tuple[Span, WatcherAnswer]], seconds: float) -> WatcherAnswer:
    """What the watcher saw in the parts of a video `seconds` long, in time order, as one
    answer in the video's own seconds: its moments and look frames, the colour seen for the
    most seconds. A look frame at or past its part's end is dropped unless the part ends
    the video: the seconds after it are another part's, or were refused."""
    colours: dict[str, float] = {}
    for part, seen in parts:
        colours[seen.colour] = colours.get(seen.colour, 0.0) + part.end - part.start
    return WatcherAnswer(
        shows_this_product=any(seen.shows_this_product for _, seen in parts),
        moments=[
            SeenMoment.model_validate(
                {
                    **moment.model_dump(),
                    "start": moment.start + part.start,
                    # The watcher may answer up to PAST_THE_END_SECONDS past a part's end: a
                    # moment cut by the part's edge ends at it.
                    "end": min(moment.end, part.end - part.start) + part.start,
                }
            )
            for part, seen in parts
            for moment in seen.moments
        ],
        look_frames=[
            SeenLookFrame.model_validate(
                {
                    **frame.model_dump(),
                    "second": min(frame.second, part.end - part.start) + part.start,
                }
            )
            for part, seen in parts
            for frame in seen.look_frames
            if frame.second < part.end - part.start or part.end >= seconds
        ],
        colour=max(colours, key=lambda colour: colours[colour]),
    )


def _refused_all(refused: FilterRefusal | None) -> str:
    """Why a video the safety filter refused all of is thrown out: its record, as the watch it
    has none of would have kept it."""
    assert refused is not None, "a video is refused all over only by the safety filter"
    dropped = " and ".join(f"{span.start:g}-{span.end:g}" for span in refused.dropped)
    return (
        f"The AI model's safety filter refused all of it: seconds {dropped} dropped, after "
        f"{refused.probes} probes."
    )


def _refused(job: Job, video: ProductVideo, refused: FilterRefusal, omitted_words: bool) -> str:
    """Tell the owner in red, and the producer, that the safety filter refused `video`: why
    and what was dropped. Gives the producer's line."""
    dropped = " and ".join(f"{span.start:g}-{span.end:g}" for span in refused.dropped)
    attachment = _owner_attachment(video)
    if attachment is not None:
        name = owner_video_name(attachment)
        match refused.reason:
            case "all":
                text = (
                    f"{name} was refused by the safety filter, so nothing from it was kept. "
                    "I'm carrying on without it."
                )
            case "sound":
                text = (
                    f"{name}'s transcript was refused by the safety filter. Its pictures "
                    "were watched, and the refused words were left out."
                )
            case "pictures" if dropped:
                text = (
                    f"{name} was partly refused by the safety filter. Seconds {dropped} "
                    "were left out; the rest was watched. I'm carrying on with the parts kept."
                )
            case "pictures" if omitted_words:
                text = (
                    f"{name} was refused by the safety filter at first, then its pictures "
                    "could be watched in parts."
                )
            case _:
                text = (
                    f"{name} was refused by the safety filter at first, then could be "
                    "watched. Nothing was left out; you can carry on with it."
                )
    else:
        head = "The AI model's safety filter refused"
        match refused.reason:
            case "asked again":
                text = (
                    f"{head} your page's video {video.position} once, then let it through when "
                    "it was asked again, so nothing of it is dropped."
                )
            case "sound":
                text = (
                    f"{head} words from your page's video {video.position}'s transcript. "
                    "Its pictures were watched, and the refused words were left out."
                )
            case "pictures" if not dropped:
                outcome = "" if omitted_words else ", so nothing of it is dropped"
                text = (
                    f"{head} your page's video {video.position} whole (reason: pictures), then let "
                    f"each part of it through{outcome}."
                )
            case "pictures":
                text = (
                    f"{head} some of your page's video {video.position}'s pictures (reason: "
                    f"pictures), so seconds {dropped} of it are dropped and the rest was watched."
                )
            case "all":
                text = (
                    f"{head} all of your page's video {video.position} (reason: all), so seconds "
                    f"{dropped} of it are dropped and the ad is planned without it."
                )
    additional = (
        " The refused words were left out."
        if refused.reason == "pictures" and omitted_words
        else ""
    )
    text += additional
    post_notice(
        job,
        notices.OWNER_VIDEO_FAILURE if attachment is not None else notices.PAGE_VIDEO,
        text,
        Message.Level.PROBLEM,
    )
    if attachment is not None:
        return f"Owner notice: {text}"
    return (
        f"The product's video {video.position} was refused by the safety filter (reason: "
        f"{refused.reason}; seconds dropped: {dropped or 'none'}; {refused.probes} probes)."
        f"{additional}"
    )


@dataclass(frozen=True)
class _Frame:
    kept: frame_words.Kept
    label: PictureLabel
    sharpness: float = 0.0


@dataclass(frozen=True)
class _PreparedWatch:
    video: ProductVideo
    answer: WatcherAnswer
    watched: _Watched
    frames: list[_Frame]


def _prepare_watch(
    job: Job,
    video: ProductVideo,
    watched: _Watched,
) -> tuple[list[str], _PreparedWatch | None]:
    """Judge the frames of an accepted video without publishing any to the library."""
    answer = watched.seen
    assert answer is not None
    attachment = _owner_attachment(video)
    has_owner_note = attachment is not None and bool(attachment.message.text.strip())
    if not answer.shows_this_product and not has_owner_note:
        video.thrown_out = "The watcher said it doesn't show the product the page sells."
        video.save(update_fields=["thrown_out"])
        text = (
            f"{owner_video_name(attachment)} doesn't show this product, and you haven't said "
            "what to use from it, so it was left out. I'm carrying on without it."
            if attachment is not None
            else f"Your page's video {video.position} doesn't show this product, so it is left "
            "out of the ad."
        )
        post_notice(
            job,
            notices.OWNER_VIDEO_FAILURE if attachment is not None else notices.PAGE_VIDEO,
            text,
            Message.Level.INFO,
        )
        if attachment is not None:
            return [f"Owner notice: {text}"], None
        return [f"The product's video {video.position} doesn't show this product: left out."], None

    is_page = bool(video.source_url)
    candidates = _candidate_frames(video, answer, watched, is_page=is_page)
    looked = frame_words.find(job, [picture for _, _, picture in candidates])
    kept = []
    for (second, label, picture), words in zip(candidates, looked, strict=True):
        if is_page and not can_start_a_shot(words):
            continue
        still = frame_words.Kept(second, picture, words)
        if words.blocks and watched.look_pictures is None:
            substitutes = _nearby(video, second, answer.moments)
            clean = frame_words.swap_for_clean(
                job,
                second,
                substitutes,
                can_start_a_shot if is_page else _owner_clean,
            )
            if clean is not None:
                still = clean
                label = label.model_copy(update={"person": ""})
        kept.append(_Frame(still, label, frame_sharpness(still.picture) if is_page else 0.0))
    if candidates:
        post_notice(
            job,
            notices.FRAME_WORDS,
            f"Video {video.position}: kept {len(kept)} of {len(candidates)} candidate stills "
            "before comparing them with the product's other video stills.",
            Message.Level.INFO,
        )
    return [], _PreparedWatch(video, answer, watched, kept)


def _owner_clean(words: FrameWords) -> bool:
    return not words.split_screen


def can_start_a_shot(words: FrameWords) -> bool:
    """A checked, clear and large product, with no split screen or overlay on it."""
    return (
        not words.unchecked
        and words.product_seen == "clear"
        and words.product_width >= LEAST_PRODUCT_WIDTH
        and not words.split_screen
        and not any(overlay.on_product for overlay in words.blocks)
    )


def _candidate_frames(
    video: ProductVideo,
    answer: WatcherAnswer,
    watched: _Watched,
    *,
    is_page: bool,
) -> list[tuple[float, PictureLabel, bytes]]:
    seconds = float(video.duration or 0)
    look = answer.look_frames if is_page else answer.look_frames[:MOST_OWNER_FRAMES]
    moments = sorted(answer.moments, key=lambda moment: moment.start)
    wanted: list[tuple[float, PictureLabel, WatchedMoment | None]] = [
        (
            frame.second,
            PictureLabel.model_validate(frame.model_dump(exclude={"second"})),
            _moment_at(moments, frame.second),
        )
        for frame in look
    ]
    if not is_page:
        at = [
            frame_second(video, frame.second) if watched.look_pictures is None else frame.second
            for frame in look
        ]
        pictures = (
            frames_of(video, at)
            if watched.look_pictures is None and at
            else (watched.look_pictures or [])[: len(at)]
        )
        return [
            (second, label, data)
            for second, (_, label, _), data in zip(at, wanted, pictures, strict=True)
        ]

    wanted.extend(
        (
            (moment.start + min(moment.end, seconds)) / 2,
            _moment_label(moment, answer.colour),
            moment,
        )
        for moment in moments
        if moment.start < min(moment.end, seconds)
    )
    if watched.look_pictures is None:
        windows = [
            _window(second, seconds, SHARPEST_WITHIN_SECONDS, moment)
            for second, _, moment in wanted
        ]
        available = sharpest_frames_of(video, windows)
    else:
        # Use the same stills the watcher saw. Seeking to the same second could return
        # another native frame when the sampling filter rounded to the nearest frame.
        safe_seconds = tuple(watched.safe_pictures)
        safe = [_nearest_safe(safe_seconds, second, moment) for second, _, moment in wanted]
        pairs = [(at, item) for at, item in zip(safe, wanted, strict=True) if at is not None]
        wanted = [item for _, item in pairs]
        available = [(at, watched.safe_pictures[at]) for at, _ in pairs]
    candidates = []
    fingerprints: list[int] = []
    for (second, picture), (_, label, moment) in zip(available, wanted, strict=True):
        if moment is not None and not moment.start <= second < moment.end:
            continue
        fingerprint = photos.fingerprint_of(picture)
        if fingerprint is not None and any(
            photos.alike(fingerprint, seen) for seen in fingerprints
        ):
            continue
        if fingerprint is not None:
            fingerprints.append(fingerprint)
        candidates.append((second, label, picture))
    return candidates


def _nearest_safe(
    accepted: Sequence[float],
    second: float,
    moment: WatchedMoment | None,
) -> float | None:
    return min(
        (
            at
            for at in accepted
            if (
                moment.start <= at < moment.end
                if moment
                else abs(at - second) <= SHARPEST_WITHIN_SECONDS
            )
        ),
        key=lambda at: abs(at - second),
        default=None,
    )


def _moment_at(moments: Sequence[WatchedMoment], second: float) -> WatchedMoment | None:
    return next((moment for moment in moments if moment.start <= second < moment.end), None)


def _moment_label(moment: WatchedMoment, colour: str) -> PictureLabel:
    return PictureLabel(
        kind="in-use",
        side="none",
        alone="no",
        colour=colour,
        label=f"{moment.happens.strip().rstrip('.')}. {moment.on_screen.strip().rstrip('.')}.",
    )


def _window(
    second: float,
    seconds: float,
    reach: float,
    moment: WatchedMoment | None,
) -> FrameWindow:
    return FrameWindow(
        second,
        max(moment.start if moment else 0, second - reach),
        min(moment.end if moment else seconds, seconds, second + reach),
    )


def _nearby(
    video: ProductVideo,
    second: float,
    moments: Sequence[WatchedMoment],
) -> list[tuple[float, bytes]]:
    moment = _moment_at(moments, second)
    if moment is None:
        return []
    seconds = float(video.duration or 0)
    steps = round(frame_words.CANDIDATE_SECONDS / frame_words.CANDIDATE_STEP)
    nearby = [
        second + sign * step * frame_words.CANDIDATE_STEP
        for step in range(1, steps + 1)
        for sign in (-1, 1)
    ]
    at = [
        candidate
        for candidate in nearby
        if moment.start <= candidate < min(seconds, moment.end)
        and candidate == frame_second(video, candidate)
    ]
    return list(zip(at, frames_of(video, at), strict=True)) if at else []


def _chosen(job: Job, pending: Sequence[_PreparedWatch]) -> list[_PreparedWatch]:
    if not any(each.video.source_url and each.frames for each in pending):
        return list(pending)
    earlier = [item for item in library_of(job) if isinstance(item.source, LookFrame)]
    page_positions = set(
        job.product.videos.exclude(source_url="").values_list("position", flat=True)
    )
    room = max(
        0,
        MOST_VIDEO_FRAMES_A_PRODUCT
        - sum(
            1
            for item in earlier
            if isinstance(item.source, LookFrame) and item.source.video in page_positions
        ),
    )
    seen = []
    for item in earlier:
        content = file_store.read_if_kept(item.file)
        if content is None:
            post_notice(
                job,
                notices.FRAME_WORDS,
                f"Library picture {item.number} was unavailable for comparing video stills.",
                Message.Level.INFO,
            )
        elif (fingerprint := photos.fingerprint_of(content)) is not None:
            seen.append(fingerprint)
    candidates = [frame for each in pending if each.video.source_url for frame in each.frames]
    selected = _select_distinct(candidates, seen, room)
    post_notice(
        job,
        notices.FRAME_WORDS,
        f"Kept {len(selected)} page-video stills. Skipped {len(candidates) - len(selected)} "
        "look-alikes or stills past the product's frame limit.",
        Message.Level.INFO,
    )
    return [
        replace(
            each,
            frames=sorted(
                (
                    frame
                    for frame in each.frames
                    if not each.video.source_url or id(frame) in selected
                ),
                key=lambda frame: frame.kept.second,
            ),
        )
        for each in pending
    ]


def _select_distinct(candidates: Sequence[_Frame], seen: list[int], room: int) -> set[int]:
    ranked = sorted(
        candidates,
        key=lambda frame: (
            bool(frame.kept.words.blocks),
            -frame.kept.words.product_width,
            -frame.sharpness,
        ),
    )
    selected: set[int] = set()
    for frame in ranked:
        if len(selected) >= room:
            break
        fingerprint = photos.fingerprint_of(frame.kept.picture)
        if fingerprint is not None:
            if any(photos.alike(fingerprint, other) for other in seen):
                continue
            seen.append(fingerprint)
        selected.add(id(frame))
    return selected


def _store_watch(job: Job, prepared: _PreparedWatch) -> None:
    video, answer, watched = prepared.video, prepared.answer, prepared.watched
    seconds = float(video.duration or 0)
    transcript = watched.transcript
    pulled_at = [frame.kept.second for frame in prepared.frames]
    pulled = []
    look_frames = []
    customer = video.place == ProductVideo.Place.CUSTOMER
    for number, frame in enumerate(prepared.frames, 1):
        second, picture, words = frame.kept.second, frame.kept.picture, frame.kept.words
        key = file_store.save(f"jobs/{job.pk}/videos/{video.position}-look-{number}.jpg", picture)
        pixel_note = photo_quality.pixel_note(job, key, picture)
        source = LookFrame(video=video.position, second=second, customer=customer)
        look_frames.append((key, frame.label, source, pixel_note, words))
        pulled.append(
            {"key": key, "second": second, "shows": frame.label.label, "pixel_note": pixel_note}
        )
    # Face notes may call a provider. Prepare them before locking photo and library positions.
    photos = prepare_video_pictures(job, video, pulled, pulled)
    with transaction.atomic():
        for key, label, source, pixel_note, words in look_frames:
            add_to_library(job, key, label, source, pixel_note=pixel_note, words=words)
        for photo in photos:
            save_prepared_photo(photo)
        video.transcript = transcript.text.strip() if transcript is not None else ""
        video.save(update_fields=["transcript"])
        # Last: a video is watched once all it gave is kept.
        keep_watch(
            video,
            VideoWatch(
                moments=number_moments(
                    [
                        moment.model_copy(update={"end": min(moment.end, seconds)})
                        for moment in answer.moments
                    ]
                ),
                look_frames=pulled_at,
                colour=answer.colour,
                transcript=video.transcript,
                transcript_words=list(transcript.words) if transcript is not None else [],
                refused=watched.refused,
            ),
        )


def _owner_attachment(video: ProductVideo) -> Attachment | None:
    """The owner attachment this kept video came from, when it came from the chat."""
    return _attachment_in(video.product.session_id, video.file)


def owner_video_attachment(job: Job, file: str) -> Attachment | None:
    """The owner's original attachment for a stored video, before or after probing it."""
    return _attachment_in(job.session_id, file)


def _attachment_in(session_id: UUID | None, file: str) -> Attachment | None:
    if session_id is None:
        return None
    return (
        Attachment.objects.filter(
            message__session_id=session_id,
            message__role=Message.Role.USER,
            kind=Attachment.Kind.VIDEO,
            file=file,
        )
        .select_related("message")
        .first()
    )


def owner_video_name(attachment: Attachment, *, with_scene: bool = True) -> str:
    """Name the original upload, independently of the page's video positions."""
    if with_scene and attachment.note_scene is not None:
        return f"The video you sent with your scene {attachment.note_scene} note"
    number = messages.owner_video_number(attachment)
    ordinal = {1: "first", 2: "second", 3: "third"}.get(number)
    return f"Your {ordinal} video" if ordinal else f"Your video {number}"


def _too_long(job: Job, video: ProductVideo) -> str:
    """Tell the owner and the producer, once, that `video` is too long to be watched."""
    most = most_seconds(video)
    length = f"{_seconds(video.duration or 0)} long, over the {_seconds(most)}"
    video.thrown_out = f"It is {length} the app watches."
    video.save(update_fields=["thrown_out"])
    attachment = _owner_attachment(video)
    text = (
        f"{owner_video_name(attachment)} is {length} the app watches, so it wasn't watched. "
        "I'm carrying on without it."
        if attachment is not None
        else f"Your page's video {video.position} ({video.source_url}) is {length} the app "
        "watches, so it is left out of the ad."
    )
    post_notice(
        job,
        notices.REPLY if attachment is not None else notices.PAGE_VIDEO,
        text,
        Message.Level.INFO,
    )
    if attachment is not None:
        return f"Owner notice: {text} {as_filmed(attachment, watched=False)}"
    return f"The product's video {video.position} is {length} the app watches, so it is left out."


def as_filmed(attachment: Attachment, *, watched: bool, moments: bool = True) -> str:
    """The Producer's fact, told when an owner video arrives (spec #1608): a stretch of it can
    play in the ad as it was filmed when the owner asks, which a movement reference can't."""
    tool = f"use_owner_footage with owner video {messages.owner_video_number(attachment)}"
    if not watched or not moments:
        return (
            "A stretch of it can still play in the ad as it was filmed, cut to the tall frame, "
            f"when the owner asks for it and names the seconds: {tool}. It has no moments to "
            "pick seconds from, so without the owner's seconds, ask them which."
        )
    return (
        "When the owner asks for their footage in the ad, a stretch of it can play as it was "
        f"filmed, cut to the tall frame: {tool}, at the seconds the owner names, or ones you "
        "pick from its moments and tell them. The video model isn't involved, so the frames "
        "are the owner's own. A moment sent to the video model is different: only a movement "
        "reference, because the model films a new clip that moves alike."
    )


def _seconds(seconds: float) -> str:
    """A length as the owner reads it, in whole seconds: "24 s"."""
    return f"{round(seconds)} s"
