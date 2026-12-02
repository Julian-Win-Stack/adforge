"""Time-labelled sheets of video frames."""

import io
import math
import uuid
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from itertools import batched
from pathlib import Path

import PIL.Image
import PIL.ImageOps

from adforge import file_store
from gateway.types import Image

from . import clip_judge

FRAMES_PER_SHEET = 4


@dataclass(frozen=True)
class FrameSheet:
    key: str
    times: tuple[float, ...]
    columns: int | None = None

    def image(
        self, label: str = "", *, starts_at: float | None = None, precise_times: bool = False
    ) -> Image:
        times = [time if starts_at is None else round(time - starts_at, 2) for time in self.times]
        if precise_times:
            seconds = [f"{time:.6f}".rstrip("0").rstrip(".") + " s" for time in times]
            named = (
                f"Frame at {seconds[0]}"
                if len(seconds) == 1
                else f"Frames at {', '.join(seconds)}, left to right"
            )
        else:
            named = clip_judge.frame_label(times)
        if self.columns is not None and len(times) > self.columns:
            named += " across each row, then top to bottom"
        return Image(label=f"{label}{named}", key=self.key)


def four_to_a_picture(
    frames: Sequence[tuple[str | Path, Sequence[float]]], *, cache_scope: str = ""
) -> list[FrameSheet]:
    """Join frames in fours. A local frame uses its stable name within `cache_scope`."""
    return _sheets(frames, cache_scope=cache_scope, per_sheet=FRAMES_PER_SHEET, columns=None)


def compact_sheets(
    frames: Sequence[tuple[str | Path, Sequence[float]]], *, most_sheets: int, cache_scope: str
) -> list[FrameSheet]:
    """Keep every frame within the sheet budget, using multiple rows when needed."""
    per_sheet = max(FRAMES_PER_SHEET, math.ceil(len(frames) / most_sheets))
    columns = math.ceil(math.sqrt(per_sheet)) if per_sheet > FRAMES_PER_SHEET else None
    return _sheets(frames, cache_scope=cache_scope, per_sheet=per_sheet, columns=columns)


def _sheets(
    frames: Sequence[tuple[str | Path, Sequence[float]]],
    *,
    cache_scope: str,
    per_sheet: int,
    columns: int | None,
) -> list[FrameSheet]:
    shown = []
    for group in batched(frames, per_sheet, strict=False):
        sources = [source for source, _ in group]
        names = [source.name if isinstance(source, Path) else source for source in sources]
        if columns is not None:
            names.insert(0, f"grid-{columns}")
        identity = "|".join([cache_scope, *names] if cache_scope else names)
        fingerprint = uuid.uuid5(uuid.NAMESPACE_URL, identity).hex
        key = file_store.save_once(
            f"fixer_frames_{fingerprint}.jpg",
            partial(_joined, sources, columns),
            whole=file_store.whole_picture,
        )
        shown.append(
            FrameSheet(
                key=key, times=tuple(time for _, times in group for time in times), columns=columns
            )
        )
    return shown


def _joined(sources: Sequence[str | Path], columns: int | None) -> bytes:
    with ExitStack() as opened:
        pictures: list[PIL.Image.Image] = [
            opened.enter_context(
                PIL.Image.open(
                    source if isinstance(source, Path) else io.BytesIO(file_store.read(source))
                )
            )
            for source in sources
        ]
        return clip_judge.joined(pictures) if columns is None else _grid(pictures, columns)


GRID_TILE_SIDE = 400


def _grid(pictures: list[PIL.Image.Image], columns: int) -> bytes:
    tiles = [
        PIL.ImageOps.contain(picture, (GRID_TILE_SIDE, GRID_TILE_SIDE)) for picture in pictures
    ]
    width = max(tile.width for tile in tiles)
    height = max(tile.height for tile in tiles)
    rows = math.ceil(len(tiles) / columns)
    joined = PIL.Image.new("RGB", (min(columns, len(tiles)) * width, rows * height), "white")
    for index, tile in enumerate(tiles):
        row, column = divmod(index, columns)
        joined.paste(tile, (column * width, row * height))
    saved = io.BytesIO()
    joined.save(saved, format="JPEG", quality=92)
    return saved.getvalue()
