"""Choose the shop photo to send to a new one-photo product drawing."""

import io
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from hashlib import sha256

from PIL import Image as PILImage
from PIL import ImageDraw, ImageOps
from pydantic import BaseModel, Field, StrictBool, StrictInt, ValidationError, field_validator

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model, charged_to
from gateway.models import ModelCall
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    Handoff,
    Image,
    ModelRequestFailed,
    NotSetUp,
    UnusableReply,
)
from jobs import (
    joined_pages,
    library_items,
    notices,
    photo_quality,
    product_card,
    product_edges,
    product_look,
    real_pictures,
)
from jobs.job_locks import SHOT_PHOTO_QUESTION_LOCK, one_at_a_time
from jobs.library import CustomerPhoto, LibraryEntry
from jobs.models import Scene

from .photos import SelectedPhoto

COUNT_PURPOSE = "count_shot_source_product"
LOOK_PURPOSE = "look_for_bigger_shot_photo"
COUNT_QUESTION = (
    "Give a tight box around the thing this shot shows from this photo: the product itself as it "
    "appears in the photo (not a printed picture of it, not its packaging, unless the shot is "
    "about the packaging). Give it in the picture (left, top, right, bottom as shares of the "
    "picture's width and height, 0 to 1). If it is not there, give a box of zero size."
)
WORN_DESCRIPTION = (
    "true when the thing is worn on a person's body in this photo (on a finger, wrist, neck, ear "
    "or head, or as clothing); false when it is held in a hand, lies or stands somewhere, or no "
    "person is in the photo"
)
LOOK_QUESTION = (
    "The first picture is a shop photo with a red box around what a video ad shot will show. The "
    "other pictures are numbered photos from the same shop.\n"
    "Which of these photos show the same thing from the same side, and in which is it largest "
    "and sharpest? List numbers best first, none if none."
)
COUNT_PHOTO_LABEL = "The shop photo"
MARKED_PHOTO_LABEL = "The named shop photo with the shot's subject boxed in red"
CANDIDATE_PHOTO_LABEL = "Library photo {number}"
SWAP_LINE = (
    "Scene {scene}: in library photo {first} what this shot shows is only {pixels} pixels "
    "across, too few for its print and small parts to be copied. Library photo {photo} shows it "
    "from the same side at {more} pixels, so the shot was drawn from photo {photo}; that is now "
    "this shot's photo. To draw it from photo {first} after all, name {first} in a redo."
)
CUSTOMER_SWAP_LINE = (
    "Scene {scene}: in library photo {first} what this shot shows is only {pixels} pixels "
    "across, too few for its print and small parts to be copied. Library photo {photo} is a "
    "customer's photo showing it from the same side at {more} pixels, so the shot was drawn "
    "from photo {photo}; that is now this shot's photo. To draw it from photo {first} after "
    "all, name {first} in a redo."
)
CUT_LINE = (
    "Scene {scene}: in library photo {photo} what this shot shows is only {pixels} pixels across "
    "and no shop photo shows it larger from that side, so the shot was drawn from photo {photo} "
    "cut in close on it."
)
GUESSED_LINE = "Its print and small parts in this picture are guessed, not copied."

SOURCE_PIXELS_TO_KEEP_WHOLE = 500
MIN_PRINT_PIXELS = 250
SWAP_FACTOR = 1.5
MOST_CANDIDATES = 12
LOOK_SIDE = 768
CUT_MARGIN = 0.15
CUT_SIDE = 1024

type Edges = tuple[int, int, int, int]


class _Shot(Handoff):
    product: str
    shot: str


class _PhotoNumbers(Handoff):
    photos: list[int]


class _Found(product_look.Found):
    worn: StrictBool = Field(description=WORN_DESCRIPTION)

    @field_validator("box")
    @classmethod
    def _inside_picture(cls, box: product_look.Box) -> product_look.Box:
        if not (0 <= box.left <= box.right <= 1 and 0 <= box.top <= box.bottom <= 1):
            raise ValueError("the box must be inside the photo")
        return box


class _Ranked(BaseModel):
    numbers: list[StrictInt]
    why: str


@dataclass(frozen=True)
class _Count:
    found: _Found
    pixels: float


class Record(BaseModel):
    photo: int
    pixels: float | None = None
    worn: bool | None = None
    look_ran: bool = False
    listed: list[int] = Field(default_factory=list)
    picked: int | None = None
    picked_pixels: float | None = None
    swapped: bool = False
    customer_swap: bool = Field(default=False, exclude_if=lambda value: not value)
    cut: bool = False
    cut_edges: Edges | None = None
    fallback: str = ""

    def lines(self, scene: int) -> tuple[str, ...]:
        if self.pixels is None:
            return ()
        if self.swapped:
            assert self.picked_pixels is not None
            return (
                (CUSTOMER_SWAP_LINE if self.customer_swap else SWAP_LINE).format(
                    scene=scene,
                    first=self.photo,
                    pixels=round(self.pixels),
                    photo=self.picked,
                    more=round(self.picked_pixels),
                ),
            )
        if self.cut:
            line = CUT_LINE.format(scene=scene, photo=self.photo, pixels=round(self.pixels))
            if self.pixels < MIN_PRINT_PIXELS:
                line = f"{line} {GUESSED_LINE}"
            return (line,)
        return ()

    def note(self, scene: Scene) -> None:
        lines = self.lines(scene.number)
        if self.swapped:
            _note(scene, notices.SHOT_SOURCE_SWAPPED, lines[0])
            if self.customer_swap:
                _note(scene, notices.CUSTOMER_PHOTO_BIGGER_SOURCE, lines[0])
        if self.cut:
            _note(scene, notices.SHOT_SOURCE_CUT, lines[0].removesuffix(f" {GUESSED_LINE}"))
            if self.pixels is not None and self.pixels < MIN_PRINT_PIXELS:
                _note(
                    scene,
                    notices.SHOT_SOURCE_PRINT_GUESSED,
                    f"Scene {scene.number}: {GUESSED_LINE}",
                )


def prepare(
    scene: Scene,
    source: SelectedPhoto,
    words: str,
    *,
    look: bool,
    drawing_source: Callable[[int], SelectedPhoto | None],
) -> tuple[SelectedPhoto, str, Record]:
    """Return the whole evidence photo, the draw's actual input and its preparation record."""
    assert source.library_number is not None
    record = Record(photo=source.library_number)
    shot = _Shot(product=product_card.card_of(scene.job).name, shot=words)
    count = _count(scene, source.file, shot)
    if count is None:
        record.fallback = "count unanswered"
        return source, source.file, record
    record.pixels = count.pixels
    record.worn = count.found.worn
    if count.found.worn or count.pixels >= SOURCE_PIXELS_TO_KEEP_WHOLE:
        return source, source.file, record
    if count.pixels == 0:
        record.fallback = "empty box"
        _note(
            scene,
            notices.SHOT_SOURCE_BOX_EMPTY,
            f"Scene {scene.number}: no subject was found in library photo {record.photo}. "
            "The draw uses the whole photo.",
        )
        return source, source.file, record
    if look:
        job = scene.job
        side = source.side
        if not side:
            side = next(
                (
                    item.side
                    for item in library_items.drawing_photos(job)
                    if item.number == record.photo
                ),
                "none",
            )
        shop = _candidates(scene, record.photo, side, real_pictures.real_pictures(job))
        better, no_shop_fit = _pick_larger(scene, source, count, shot, shop, record, drawing_source)
        if no_shop_fit:
            customers = _candidates(scene, record.photo, side, real_pictures.customer_photos(job))
            if customers:
                record.picked = record.picked_pixels = None
                record.fallback = ""
                better, _ = _pick_larger(
                    scene, source, count, shot, customers, record, drawing_source
                )
        if better is not None:
            record.swapped = True
            return better, better.file, record
    try:
        picture = _read_photo(source.file)
        edges = _edges(count.found.box, picture.size, CUT_MARGIN)
        draw_file = _scaled_photo(picture.crop(edges), CUT_SIDE, "cut", enlarge=True)
    except (OSError, ValueError, SyntaxError, PILImage.DecompressionBombError) as error:
        record.fallback = "cut unavailable"
        _unanswered(scene, f"crop for library photo {record.photo}", type(error).__name__)
        return source, source.file, record
    record.cut = True
    record.cut_edges = edges
    return source, draw_file, record


def _pick_larger(
    scene: Scene,
    source: SelectedPhoto,
    count: _Count,
    shot: _Shot,
    candidates: list[LibraryEntry],
    record: Record,
    drawing_source: Callable[[int], SelectedPhoto | None],
) -> tuple[SelectedPhoto | None, bool]:
    """Return a replacement and whether the look established there was no suitable photo."""
    if not candidates:
        return None, True
    candidate, no_match = _look(scene, source, count.found.box, candidates, record)
    if candidate is None:
        return None, no_match
    other = _count(scene, candidate.file, shot)
    if other is None:
        record.fallback = "candidate count unanswered"
        return None, False
    record.picked_pixels = other.pixels
    if other.pixels < SWAP_FACTOR * count.pixels:
        record.fallback = "candidate too small to swap"
        return None, True
    better = drawing_source(candidate.number)
    if better is None:
        record.fallback = "candidate unavailable for drawing"
    else:
        record.customer_swap = isinstance(candidate.source, CustomerPhoto)
    return better, False


def _candidates(
    scene: Scene, named: int, side: str, photos: Sequence[LibraryEntry]
) -> list[LibraryEntry]:
    job = scene.job
    eligible = [
        photo
        for photo in photos
        if photo.number != named
        and joined_pages.same_piece(job.product, photo.number, named)
        and (side == "none" or photo.side in (side, "none"))
        and not real_pictures.picture_reference_why(scene, photo)
        and (mark := product_edges.saved_mark(job, photo)) is not None
        and mark.whole
    ]
    eligible.sort(key=lambda photo: (-(real_pictures.real_width(job, photo) or 0), photo.number))
    return eligible[:MOST_CANDIDATES]


def _count(scene: Scene, file: str, shot: _Shot) -> _Count | None:
    found = _ask(
        scene, COUNT_PURPOSE, COUNT_QUESTION, shot, _Found, [Image(COUNT_PHOTO_LABEL, file)]
    )
    if found is None:
        return None
    box = found.box
    wide, high = box.right - box.left, box.bottom - box.top
    if wide == 0 or high == 0:
        return _Count(found, 0)
    size = photo_quality.measure_file(scene.job, file)
    if size is None:
        _unanswered(scene, f"count for photo {file}", "could not measure the photo")
        return None
    pixels = max(wide * size.measured_width, high * size.measured_height) / size.enlargement
    return _Count(found, pixels)


def _look(
    scene: Scene,
    source: SelectedPhoto,
    box: product_look.Box,
    candidates: list[LibraryEntry],
    record: Record,
) -> tuple[LibraryEntry | None, bool]:
    try:
        picture = _read_photo(source.file)
        ImageDraw.Draw(picture).rectangle(_edges(box, picture.size, 0), outline="red", width=5)
        marked = _scaled_photo(picture, LOOK_SIDE, "look-box")
        photos = [Image(MARKED_PHOTO_LABEL, marked)]
        for photo in candidates:
            key = _scaled_photo(_read_photo(photo.file), LOOK_SIDE, "look-photo")
            photos.append(Image(CANDIDATE_PHOTO_LABEL.format(number=photo.number), key))
    except (OSError, ValueError, SyntaxError, PILImage.DecompressionBombError) as error:
        record.fallback = "look photos unavailable"
        _unanswered(scene, f"look from library photo {record.photo}", type(error).__name__)
        return None, False
    record.look_ran = True
    asked = _PhotoNumbers(photos=[photo.number for photo in candidates])
    ranked = _ask(scene, LOOK_PURPOSE, LOOK_QUESTION, asked, _Ranked, photos)
    if ranked is None:
        record.fallback = "look unanswered"
        return None, False
    record.listed = ranked.numbers
    if not ranked.numbers:
        return None, True
    record.picked = ranked.numbers[0]
    chosen = next((photo for photo in candidates if photo.number == record.picked), None)
    if chosen is None:
        record.fallback = "look named a photo it was not shown"
        _unanswered(scene, f"look from library photo {record.photo}", record.fallback)
    return chosen, False


def _ask[Answer: BaseModel](
    scene: Scene,
    purpose: str,
    instructions: str,
    handoff: Handoff,
    output: type[Answer],
    images: Sequence[Image],
) -> Answer | None:
    """Find a durable answer for these words and pixels before asking the provider."""
    job = scene.job
    data = handoff.model_dump(mode="json")
    shown = [{"label": image.label, "key": image.key} for image in images]
    lock_key = json.dumps((str(job.product_id), purpose, data, shown))
    with one_at_a_time(SHOT_PHOTO_QUESTION_LOCK, lock_key), charged_to(None):
        receipt = ModelCall.objects.filter(
            job__product_id=job.product_id, purpose=purpose, handoff=data, images=shown
        ).last()
        try:
            if receipt is None:
                return call_model(
                    job=job,
                    purpose=purpose,
                    instructions=instructions,
                    handoff=handoff,
                    output=output,
                    images=images,
                    single_attempt=True,
                    save_intent=True,
                )
            if receipt.outcome == ModelCall.Outcome.SUCCEEDED:
                return output.model_validate(receipt.output)
            failure = (
                "previous request interrupted"
                if receipt.outcome == ModelCall.Outcome.STARTED
                else receipt.error.partition(":")[0]
            )
        except (
            AnswerTookTooLong,
            BlockedBySafetyFilter,
            ModelRequestFailed,
            NotSetUp,
            OSError,
            OutsideServiceDown,
            UnreadableImage,
            UnusableReply,
            ValidationError,
        ) as error:
            failure = type(error).__name__
    _unanswered(scene, f"{purpose} for {images[0].key}", failure)
    return None


def _read_photo(file: str) -> PILImage.Image:
    with PILImage.open(io.BytesIO(file_store.read(file))) as opened:
        upright = ImageOps.exif_transpose(opened)
        return upright.convert("RGBA" if upright.has_transparency_data else "RGB")


def _edges(box: product_look.Box, size: tuple[int, int], margin: float) -> Edges:
    width, height = size
    room_x = (box.right - box.left) * margin
    room_y = (box.bottom - box.top) * margin
    left = min(width - 1, round(max(0, box.left - room_x) * width))
    top = min(height - 1, round(max(0, box.top - room_y) * height))
    right = max(left + 1, round(min(1, box.right + room_x) * width))
    bottom = max(top + 1, round(min(1, box.bottom + room_y) * height))
    return left, top, right, bottom


def _scaled_photo(picture: PILImage.Image, side: int, use: str, *, enlarge: bool = False) -> str:
    scale = side / max(picture.size)
    if scale < 1 or enlarge:
        size = (max(1, round(picture.width * scale)), max(1, round(picture.height * scale)))
        picture = picture.resize(size, PILImage.Resampling.LANCZOS)
    data = io.BytesIO()
    picture.save(data, format="PNG")
    content = data.getvalue()
    name = f"shot-source-photos/{use}-{sha256(content).hexdigest()}.png"
    if not file_store.used(name):
        file_store.keep_as(name, content)
    return name


def _unanswered(scene: Scene, what: str, failure: str) -> None:
    notices.post_once(
        scene.job,
        notices.SHOT_SOURCE_UNANSWERED,
        f"Scene {scene.number}: {what} was unanswered ({failure}); drawing can proceed.",
        scene=scene.number,
    )


def _note(scene: Scene, kind: notices.Kind, line: str) -> None:
    notices.post_notice(scene.job, kind, line, Message.Level.INFO, scene=scene.number)
