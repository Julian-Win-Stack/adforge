"""Two or more runs side by side in one picture, and one summary line per run (`bench_sheet`).

Each run is a labelled row, its pictures at the same height: a failed try is an empty cell
with the first words of its error, and a clip is its first, middle and last frame."""

import io
import subprocess
import tempfile
import textwrap
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import PIL.Image
import PIL.ImageDraw
import PIL.ImageFont
from django.conf import settings

from jobs import assembly

from .run_folder import NOT_ASKED, NOT_COMPARED, Item, Run, read

CELL_HEIGHT = 512
# A failed try's empty cell has the shape of an upright picture.
EMPTY_WIDTH = CELL_HEIGHT * 9 // 16
GAP = 8
TITLE_HEIGHT = 44
BACKGROUND = "white"
EMPTY = (225, 225, 225)
INK = "black"
ERROR_WORDS = 24


@dataclass(frozen=True)
class Row:
    """One run's row: its title, and each try's frames (more than one for a clip), or the
    text of its error when it failed."""

    title: str
    cells: list[list[PIL.Image.Image] | str]


def _font(size: int) -> PIL.ImageFont.FreeTypeFont | PIL.ImageFont.ImageFont:
    return PIL.ImageFont.load_default(size=size)


def _scaled(picture: PIL.Image.Image) -> PIL.Image.Image:
    width = max(1, round(picture.width * CELL_HEIGHT / picture.height))
    return picture.convert("RGB").resize((width, CELL_HEIGHT))


def _empty(error: str) -> PIL.Image.Image:
    cell = PIL.Image.new("RGB", (EMPTY_WIDTH, CELL_HEIGHT), EMPTY)
    words = " ".join(error.split()[:ERROR_WORDS])
    PIL.ImageDraw.Draw(cell).multiline_text(
        (12, 12), textwrap.fill(words, width=24), fill=INK, font=_font(18)
    )
    return cell


def _cell(cell: list[PIL.Image.Image] | str) -> PIL.Image.Image:
    if isinstance(cell, str):
        return _empty(cell)
    frames = [_scaled(frame) for frame in cell]
    joined = PIL.Image.new(
        "RGB", (sum(frame.width for frame in frames) + GAP // 2 * (len(frames) - 1), CELL_HEIGHT)
    )
    x = 0
    for frame in frames:
        joined.paste(frame, (x, 0))
        x += frame.width + GAP // 2
    return joined


def compose(rows: list[Row]) -> PIL.Image.Image:
    """One picture: each row's title over its cells, the rows one under the other."""
    drawn = [[_cell(cell) for cell in row.cells] for row in rows]
    widths = [sum(cell.width for cell in cells) + GAP * (len(cells) + 1) for cells in drawn]
    sheet = PIL.Image.new(
        "RGB",
        (max([*widths, 400]), len(rows) * (TITLE_HEIGHT + CELL_HEIGHT + GAP) + GAP),
        BACKGROUND,
    )
    draw = PIL.ImageDraw.Draw(sheet)
    y = GAP
    for row, cells in zip(rows, drawn, strict=True):
        draw.text((GAP, y + 8), row.title, fill=INK, font=_font(24))
        y += TITLE_HEIGHT
        x = GAP
        for cell in cells:
            sheet.paste(cell, (x, y))
            x += cell.width + GAP
        y += CELL_HEIGHT + GAP
    return sheet


def summary(run: Run) -> str:
    """label, tries, the check's count, a joined ad's length and played seconds, cost, seconds,
    and tries that differed from the saved request."""
    checked = [item for item in run.items if item.check.product_same != NOT_ASKED]
    parts = [run.label, f"{run.times} tries"]
    if checked:
        passed = sum(item.check.product_same == "pass" for item in checked)
        parts.append(f"product same: {passed} of {len(checked)}")
    failed = sum(item.error is not None for item in run.items)
    if failed:
        parts.append(f"{failed} failed")
    parts += [_joined(item) for item in run.items if item.seconds is not None]
    cost = f"${run.cost_usd:.2f}"
    if run.cost_split is not None:
        cost += f" (Claude ${run.cost_split.get('claude', 0):.2f})"
    parts += [cost, f"{run.seconds:.0f} s"]
    compared = [item for item in run.items if item.same_as_saved != NOT_COMPARED]
    if compared:
        differed = sum(item.same_as_saved is False for item in compared)
        parts.append(f"{differed} of {len(compared)} differ from the saved request")
    return ", ".join(parts)


def _joined(item: Item) -> str:
    """A joined ad's length and each scene's played seconds, as "length 21.4 s (scene 1
    0.0-3.2 s, scene 2 3.2-7.0 s)"."""
    played = ", ".join(
        f"scene {part['scene']} {part['start']:.1f}-{part['end']:.1f} s" for part in item.played
    )
    return f"length {item.seconds:.1f} s ({played})"


def _frames_of_clip(clip: Path) -> list[PIL.Image.Image]:
    """The clip's first, middle and last frames."""
    seconds = assembly.seconds_of(clip)
    frames = []
    for at in (0.0, seconds / 2, max(0.0, seconds - 0.1)):
        with tempfile.TemporaryDirectory() as folder:
            still = Path(folder) / "frame.png"
            subprocess.run(
                [settings.FFMPEG, "-v", "error", "-ss", f"{at:.3f}", "-i", str(clip)]
                + ["-frames:v", "1", "-y", str(still)],
                check=True,
                capture_output=True,
            )
            with PIL.Image.open(io.BytesIO(still.read_bytes())) as frame:
                frames.append(frame.convert("RGB"))
    return frames


def row_of(folder: Path, run: Run) -> Row:
    cells: list[list[PIL.Image.Image] | str] = []
    for item in run.items:
        if item.file is None:
            cells.append(item.error or "No file")
        elif item.kind == "clip":
            cells.append(_frames_of_clip(folder / item.file))
        else:
            with PIL.Image.open(folder / item.file) as picture:
                cells.append([picture.convert("RGB")])
    return Row(title=summary(run), cells=cells)


def sheets(folders: list[Path], out: Path) -> tuple[list[Path], list[str]]:
    """Lay the runs in `folders` side by side, one sheet per chat they come from, written to
    `out` (or, for more than one chat, beside it with the chat's id in its name). Returns
    the sheets written and each run's summary line."""
    runs = [(folder, read(folder)) for folder in folders]
    by_chat: defaultdict[str, list[tuple[Path, Run]]] = defaultdict(list)
    for folder, run in runs:
        by_chat[run.session].append((folder, run))
    written = []
    for session, chat_runs in by_chat.items():
        path = out if len(by_chat) == 1 else out.with_stem(f"{out.stem}-{session[:8]}")
        path.parent.mkdir(parents=True, exist_ok=True)
        compose([row_of(folder, run) for folder, run in chat_runs]).save(path, "JPEG", quality=88)
        written.append(path)
    return written, [summary(run) for _, run in runs]
