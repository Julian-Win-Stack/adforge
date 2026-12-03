"""Describe marked moments in the same order their pictures are shown."""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class VideoDescription:
    label: str
    length: float
    finished_ad: bool
    newest_label: str = ""


@dataclass(frozen=True)
class FixDescription:
    number: int
    at: float
    words: str
    scene: int | None
    scene_seconds: float | None
    cut: tuple[float, float] | None
    boxes: tuple[str, ...] = ()
    pictures: tuple[str, ...] = ()
    frames_failed: bool = False
    unreadable_photos: tuple[int, ...] = ()


def box_place(centre_x: float, centre_y: float) -> str:
    """The name of the ninth of the picture where the box's centre falls."""
    column = ("left", "centre", "right")[min(int(centre_x * 3), 2)]
    row = ("upper", "middle", "lower")[min(int(centre_y * 3), 2)]
    return "centre" if (row, column) == ("middle", "centre") else f"{row} {column}"


def _clock(seconds: float) -> str:
    minutes, whole = divmod(int(seconds), 60)
    return f"{minutes}:{whole:02d}"


def _count_fixes(count: int) -> str:
    return f"{count} {'fix' if count == 1 else 'fixes'}"


def write_block(video: VideoDescription, fixes: Sequence[FixDescription]) -> tuple[str, list[int]]:
    """Write the owner message and give the matching order of fixes for its pictures."""
    label = video.label if video.finished_ad else f"the {video.label}"
    finished = "the finished video, " if video.finished_ad else ""
    clock_scope = "video" if video.finished_ad else "clip"
    opening = (
        f"The owner marked {_count_fixes(len(fixes))} on {label} "
        f"({finished}{_clock(video.length)} long). Times are in this {clock_scope}."
    )
    if video.newest_label:
        opening += f" This is an earlier version; the newest is {video.newest_label}."
    if any(fix.boxes for fix in fixes):
        opening += (
            "\nThe owner's mark is the orange box with a white edge. "
            "It is drawn on top for you and is not part of the video."
        )
    parts = [opening]
    order: list[int] = []
    groups: dict[int | None, list[FixDescription]] = {}
    for fix in sorted(fixes, key=lambda fix: fix.number):
        groups.setdefault(fix.scene if video.finished_ad else None, []).append(fix)
    for scene, group in groups.items():
        if video.finished_ad:
            parts.append(f"{_heading(scene, group)}: {_count_fixes(len(group))}")
        for fix in group:
            parts.append(_describe(fix))
            order.append(fix.number)
    return "\n\n".join(parts), order


def _heading(scene: int | None, fixes: list[FixDescription]) -> str:
    if scene is None:
        return "OUTSIDE THE SCENES"
    cuts = dict.fromkeys(fix.cut for fix in fixes if fix.cut is not None)
    spans = ", ".join(f"{_clock(start)} to {_clock(end)}" for start, end in cuts)
    return f"SCENE {scene} ({spans})" if spans else f"SCENE {scene}"


def _describe(fix: FixDescription) -> str:
    when = _clock(fix.at)
    if fix.scene is not None and fix.scene_seconds is not None:
        when += f" ({fix.scene_seconds:.1f} s into scene {fix.scene})"
    pictures = ". ".join(fix.pictures) + "." if fix.pictures else "none"
    if fix.frames_failed:
        pictures = "none (the picture could not be made)"
        if fix.pictures:
            pictures += ". " + ". ".join(fix.pictures) + "."
    if fix.unreadable_photos:
        if not pictures.endswith("."):
            pictures += "."
        pictures += " " + " ".join(
            f"Owner photo {number} could not be opened." for number in fix.unreadable_photos
        )
    return "\n".join(
        (
            f"Fix {fix.number}",
            f"  When:  {when}",
            f"  Where: {'; '.join(fix.boxes) if fix.boxes else 'no box'}",
            f'  Owner\'s words: "{fix.words}"',
            f"  Pictures: {pictures}",
        )
    )
