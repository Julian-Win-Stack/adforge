"""What the Producer sees when the clip judge finds that the product turned to a side the video
model was never shown (jobs/clip_judge.py:TURN_CHECK): one picture with that second whole, then
the product enlarged at that second, just before and after it, and in the pictures the clip was
filmed from. The judge only flags the turn. The Producer decides, because a new clip's frames
(one a second, four to a picture) are too small to see whether a product's detail is still right."""

import io
import logging
import tempfile
from pathlib import Path

import PIL.Image
import PIL.ImageDraw
import PIL.ImageFont
import PIL.ImageOps

from adforge import file_store
from gateway.types import Image
from jobs import assembly, clip_judge
from jobs.library import SentList
from jobs.models import Job, ProducedItem
from jobs.product_look import Box

from . import product_redraw

logger = logging.getLogger(__name__)

SEARCHING = "turned clip"
# How far before and after the flagged second the two other frames are, in seconds.
BESIDE_SECONDS = 0.3
# The whole frame fills the sheet's height; the enlarged pictures fill rows of three beside it.
ZOOM_SIDE = 480
ZOOMS_A_ROW = 3
TITLE_HEIGHT = 34
GAP = 12
TITLE_FONT = "Inter Bold"
# An enlarged square is at most this share of the picture's width, so a product that fills the
# frame is still enlarged, and a smaller one gets a little room around it.
MOST_OF_WIDTH = 0.6
ROOM = 1.15
MOST_REFERENCES = 3

TURN_FACT = (
    "At {second:g} s the clip shows a side that the pictures it was filmed from don't show: "
    "{what} The video model made that side up, so the product may be wrong there."
)
COMPARE = (
    "The last picture shows that second whole, then the product enlarged (the middle of a large "
    "one) around it and in the pictures the clip was filmed from. Where a title says 'shown "
    "whole', the product wasn't found there, so that picture is not enlarged."
)
DECIDE = (
    "You decide. Where the product is still right, keep the clip. Where it is not, keep only the "
    "seconds before the turn, or film again with a changed action: the same request mostly turns "
    "the same way again."
)
# For a clip that failed a check: a right product doesn't undo that.
DECIDE_AFTER_A_FAIL = (
    "The clip failed for the reason above either way. When you film again, change the action "
    "that led to the turn too."
)


def keep(job: Job, clip: ProducedItem, sent: SentList) -> None:
    """Make the picture for a flagged clip once and keep its key on the ruling. A failure leaves
    the words alone to tell the Producer: the clip is paid for either way."""
    ruling = clip.ruling or {}
    turned = ruling.get(clip_judge.TURNED)
    if turned is None or "sheet" in turned:
        return
    try:
        key = _sheet(job, clip, sent, float(turned["second"]))
    except Exception:
        logger.exception("Clip %s's turned product could not be shown enlarged", clip.pk)
        return
    clip.ruling = {**ruling, clip_judge.TURNED: {**turned, "sheet": key}}
    clip.save(update_fields=["ruling"])


def told(clip: ProducedItem, label: str) -> tuple[list[str], list[Image]]:
    """The words and the picture for a flagged clip, or nothing."""
    ruling = clip.ruling or {}
    turned = ruling.get(clip_judge.TURNED)
    if turned is None:
        return [], []
    what = turned["what"].strip().rstrip(".") + "."
    words = TURN_FACT.format(second=turned["second"], what=what)
    decide = DECIDE_AFTER_A_FAIL if ruling.get("verdict") == "fail" else DECIDE
    if "sheet" not in turned:
        return [f"{words} {decide}"], []
    return [f"{words} {COMPARE} {decide}"], [
        Image(
            label=f"{label}, the product at {turned['second']:g} s beside the pictures it was "
            "filmed from",
            key=turned["sheet"],
        )
    ]


def _sheet(job: Job, clip: ProducedItem, sent: SentList, second: float) -> str:
    references = [photo.file for photo in sent.picture_photos or sent.pictures][:MOST_REFERENCES]

    def box_in(key: str) -> Box | None:
        if not references:
            return None
        try:
            return product_redraw.find(job, key, references, SEARCHING, whole=True)
        except Exception as error:
            # Shown whole instead.
            logger.warning("The product was not found in %s: %s", key, error)
            return None

    frames = _frames(clip.file, second)
    at = min(frames, key=lambda time: abs(time - second))
    flagged = file_store.save("clip_frame.jpg", frames[at])
    box = box_in(flagged)
    shown = [("Starting picture", sent.starting_picture), ("End picture", sent.end_picture)]

    def zoomed(title: str, data: bytes, found: Box | None) -> tuple[str, PIL.Image.Image]:
        return title if found else f"{title}, shown whole", _enlarged(_opened(data), found)

    given = [
        zoomed(title, file_store.read(picture.file), box_in(picture.file))
        for title, picture in shown
        if picture is not None
    ]
    around = [zoomed(f"Clip at {time:g} s", data, box) for time, data in frames.items()]
    zooms = [*given[:1], *around, *given[1:]]
    data = joined(f"Whole frame at {at:g} s", _marked(_opened(frames[at]), box), zooms)
    return file_store.save("turned_clip.jpg", data)


def _frames(clip: str, second: float) -> dict[float, bytes]:
    """The clip's frames just before, at and just after `second`, by their times in order."""
    with tempfile.TemporaryDirectory() as folder:
        video = Path(folder) / "clip.mp4"
        video.write_bytes(file_store.read(clip))
        cut = clip_judge.cut_frames(
            video, Path(folder) / "frames", clip_judge.PRODUCT_FRAMES_PER_SECOND
        )
        chosen = {
            min(cut, key=lambda each: abs(each[1] - wanted))
            for wanted in (second - BESIDE_SECONDS, second, second + BESIDE_SECONDS)
        }
        return {time: path.read_bytes() for path, time in sorted(chosen, key=lambda each: each[1])}


def _opened(data: bytes) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(data)) as opened:
        return PIL.ImageOps.exif_transpose(opened).convert("RGB")


def _pixels(picture: PIL.Image.Image, box: Box) -> tuple[int, int, int, int]:
    width, height = picture.size
    return (
        round(box.left * width),
        round(box.top * height),
        round(box.right * width),
        round(box.bottom * height),
    )


def _marked(picture: PIL.Image.Image, box: Box | None) -> PIL.Image.Image:
    if box is None:
        return picture
    marked = picture.copy()
    line = max(3, picture.width // 200)
    PIL.ImageDraw.Draw(marked).rectangle(_pixels(picture, box), outline="red", width=line)
    return marked


def _enlarged(picture: PIL.Image.Image, box: Box | None) -> PIL.Image.Image:
    """A square around the product, or the whole picture when it wasn't found."""
    if box is not None:
        left, top, right, bottom = _pixels(picture, box)
        most = round(MOST_OF_WIDTH * min(picture.size))
        side = max(1, min(round(max(right - left, bottom - top) * ROOM), most))
        x = min(max((left + right - side) // 2, 0), picture.width - side)
        y = min(max((top + bottom - side) // 2, 0), picture.height - side)
        picture = picture.crop((x, y, x + side, y + side))
    return PIL.ImageOps.contain(picture, (ZOOM_SIDE, ZOOM_SIDE), PIL.Image.Resampling.LANCZOS)


def joined(title: str, whole: PIL.Image.Image, zooms: list[tuple[str, PIL.Image.Image]]) -> bytes:
    """The whole frame, then the enlarged pictures in rows beside it, each under its title."""
    rows = (len(zooms) + ZOOMS_A_ROW - 1) // ZOOMS_A_ROW
    cell = ZOOM_SIDE + TITLE_HEIGHT + GAP
    height = rows * cell - GAP
    whole = PIL.ImageOps.contain(whole, (height, height - TITLE_HEIGHT))
    start = max(whole.width, ZOOM_SIDE // 2) + GAP
    columns = min(len(zooms), ZOOMS_A_ROW)
    sheet = PIL.Image.new("RGB", (start + columns * (ZOOM_SIDE + GAP) - GAP, height), "white")
    draw = PIL.ImageDraw.Draw(sheet)
    font = PIL.ImageFont.truetype(assembly.FONTS / assembly.FONT_FILES[TITLE_FONT], 22)
    places = [
        (start + n % ZOOMS_A_ROW * (ZOOM_SIDE + GAP), n // ZOOMS_A_ROW * cell)
        for n in range(len(zooms))
    ]
    for (x, y), (name, picture) in zip([(0, 0), *places], [(title, whole), *zooms], strict=True):
        draw.text((x, y + 4), name, fill="black", font=font)
        sheet.paste(picture, (x, y + TITLE_HEIGHT))
    saved = io.BytesIO()
    sheet.save(saved, format="JPEG", quality=90)
    return saved.getvalue()
