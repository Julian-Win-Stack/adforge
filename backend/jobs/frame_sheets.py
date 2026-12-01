"""Time-labelled four-frame sheets shared by the watcher and scene agent."""

import io
import uuid
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from itertools import batched
from pathlib import Path

import PIL.Image

from adforge import file_store
from gateway.types import Image

from . import clip_judge

FRAMES_PER_SHEET = 4


@dataclass(frozen=True)
class FrameSheet:
    key: str
    times: tuple[float, ...]

    def image(self, label: str = "", *, starts_at: float | None = None) -> Image:
        times = [time if starts_at is None else round(time - starts_at, 2) for time in self.times]
        return Image(label=f"{label}{clip_judge.frame_label(times)}", key=self.key)


def four_to_a_picture(
    frames: Sequence[tuple[str | Path, Sequence[float]]], *, cache_scope: str = ""
) -> list[FrameSheet]:
    """Join frames in fours. A local frame uses its stable name within `cache_scope`."""
    shown = []
    for group in batched(frames, FRAMES_PER_SHEET, strict=False):
        sources = [source for source, _ in group]
        names = [source.name if isinstance(source, Path) else source for source in sources]
        identity = "|".join([cache_scope, *names] if cache_scope else names)
        fingerprint = uuid.uuid5(uuid.NAMESPACE_URL, identity).hex
        key = file_store.save_once(
            f"fixer_frames_{fingerprint}.jpg",
            partial(_joined, sources),
            whole=file_store.whole_picture,
        )
        shown.append(FrameSheet(key=key, times=tuple(time for _, times in group for time in times)))
    return shown


def _joined(sources: Sequence[str | Path]) -> bytes:
    with ExitStack() as opened:
        return clip_judge.joined(
            [
                opened.enter_context(
                    PIL.Image.open(
                        source if isinstance(source, Path) else io.BytesIO(file_store.read(source))
                    )
                )
                for source in sources
            ]
        )
