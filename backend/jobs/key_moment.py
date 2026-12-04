"""Protect the marked part of the ad's key-moment clip."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal

from . import assembly

_replaying_archived_clip: ContextVar[bool] = ContextVar("replaying_archived_clip", default=False)


@contextmanager
def replay_archived_clip() -> Iterator[None]:
    """The owner-notes replay reconstructs the clips that an old ad already kept."""
    token = _replaying_archived_clip.set(True)
    try:
        yield
    finally:
        _replaying_archived_clip.reset(token)


def replaying_archived_clip() -> bool:
    return _replaying_archived_clip.get()


class InvalidMark(ValueError):
    pass


def checked_mark(
    seconds: Sequence[float],
    clip_length: float | None,
    *,
    clean_seconds: Sequence[float] | None = None,
) -> tuple[float, float]:
    start, end = seconds
    if clip_length is None or not 0 <= start < end <= clip_length:
        raise InvalidMark("Give key_moment_seconds within the clip's actual length.")
    if Decimal(str(end)) - Decimal(str(start)) < Decimal("0.5"):
        raise InvalidMark("Mark at least 0.5 seconds for the key moment.")
    if clean_seconds is not None and not clean_seconds[0] <= start < end <= clean_seconds[1]:
        raise InvalidMark("Mark the key moment within the clean seconds.")
    return start, end


def kept_seconds(moment: tuple[float, float]) -> float:
    duration = Decimal(str(moment[1])) - Decimal(str(moment[0]))
    return float(min(Decimal("1"), duration))


def window_problem(
    scene: int,
    moment: tuple[float, float],
    cut: tuple[float, float],
    *,
    ad_range: tuple[float, float] | None = None,
    text_on_timeline: bool = False,
) -> str:
    first, last = moment
    start, end = cut
    need = kept_seconds(moment)
    overlap_start, overlap_end = max(first, start), min(last, end)
    frame_problem = ""
    if overlap_end - overlap_start >= need - 1e-9:
        if ad_range is None or need < 1:
            return ""
        ad_start, ad_end = ad_range
        frames = assembly.output_frames(
            ad_start if overlap_start == start else round(ad_start + overlap_start - start, 6),
            ad_end if overlap_end == end else round(ad_start + overlap_end - start, 6),
            text_on_timeline=text_on_timeline,
        )
        if frames >= assembly.FRAME_RATE:
            return ""
        frame_problem = (
            f" The marked moment plays for {frames} frames of the {assembly.FRAME_RATE} needed."
        )
    return (
        f"Scene {scene}'s key moment is at clip seconds {first:g} to {last:g}, and the cut "
        f"uses {start:g} to {end:g}. Keep {'all' if need < 1 else 'at least 1 second'} "
        f"of the marked moment with set_cut_windows.{frame_problem}"
    )
