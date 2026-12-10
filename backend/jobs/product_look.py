"""The look line (prototype #1519): what the product really looks like, written once from the
shop's real photos, kept on the Product beside the Product card, and added by code to every
drawing of the product. The owner sees it with the first plan and can correct it."""

import io
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from typing import Any

import PIL.Image
import PIL.ImageOps
from django.db import connection, transaction
from django.utils import timezone
from pydantic import BaseModel

from adforge import file_store
from chat.models import Message
from gateway.gateway import call_model, charged_to, edit_picture, text_step
from gateway.types import Handoff, Image

from . import job_locks, library, library_items, notices
from .library import LibraryEntry, OwnerPhoto, PagePhoto, TrueCrop
from .models import Job, Product

logger = logging.getLogger(__name__)

PURPOSE = "write_product_look"
PENDING = "pending"
READY = "ready"
FAILED = "failed"
LOOK_LOCK = 17
MOST_PHOTOS = 8
DRAWING_LINE = "What the product looks like in the shop's real photos: {look}"
OWNER_LINE = (
    "How I read your product from its photos (I add this to every picture I draw of it; "
    "tell me if anything is wrong and I'll fix it):\n{look}"
)

MEASURE_PURPOSE = "pick_measuring_photo"
TEST_PURPOSE = "draw_look_test"
BOX_PURPOSE = "find_drawn_product"
COMPARE_PURPOSE = "compare_product_look"
# A measure read on a test picture may be this far from the real one, relative (Julian, Dec 10
# 2026: a starting number, to tune after the test).
TOLERANCE = 0.15
# One first writing and at most two rewrites.
MOST_ROUNDS = 3
# The step saves its best version so far and stops after this long.
TIME_LIMIT_SECONDS = 8 * 60
# The real and drawn cuts the comparer sees are scaled to this product height.
CUT_HEIGHT = 768
# The measuring cut is enlarged so its longest side is this long.
MEASURING_SIDE = 1536
CUT_MARGIN = 0.06
IN_HAND = "in_hand"
IN_USE = "in_use"
TEST_PICTURES = (IN_HAND, IN_USE)

MEASURE_INSTRUCTIONS = """These are the shop's real photos of one product. Pick the measuring
photo: the one that shows the product largest and sharpest, front on, in its true colour. Give
its library number and a tight box around the whole product in it (left, top, right, bottom as
shares of the photo's width and height, 0 to 1)."""

WRITER_INSTRUCTIONS = """Write what this product really looks like, so a picture model that never
saw it draws it exactly. You see the shop's real photos and the measuring cut: the product cut
out of the measuring photo and enlarged.

Answer each part from the photos and the page:
- what_it_is: what it is, in one line.
- parts: each visible part, named.
- size: the real size of the main part, and that size compared with something every picture
  model knows that fits this product (a coin, a fingertip, a hand, where it sits on the body,
  a piece of furniture). Use a size from the page only for the part a measure shows it belongs
  to (a page size that matches a measured share of the main part belongs to that part). A page
  size that fits no measure is quoted exactly as the page wrote it, without adding "wide",
  "tall" or "thick".
- proportions: the measured proportions, each as a share in words a person would use ("each
  arm is about a quarter of the height").
- depth: a flat sheet, thin, or a solid block; how much of the side shows when it turns. When
  no real photo shows a side, say that no photo shows it and write only what the photos allow.
- edges_and_surface: the shape of ends and corners, finish, texture.
- joins: how the parts join, every joint said exactly.
- missing: what most products of this kind have that this one doesn't, said plainly.
- colour_and_material: the true colour and material; when one photo's light tints the
  product, which library photo shows the true colour, and the colour it is not.
- printed_words: printed words exactly as written, or that there are none; printed artwork
  is not described, it is taken from the photo.
- sides: each side the photos show, named; for a side no photo shows, say so.
- use_line: one line on how this product is normally used or worn by an adult (not part of
  the description).
- measures (first writing only): three to six proportions that matter for this product's
  shape, read off the measuring cut, each a share of the main part's longest side or of
  another named part, with a plain name that can be measured again on another picture
  ("arm width / cross height"), and its value as a number (0.24).

Word rules: no soft or sales words (dainty, delicate, elegant, sleek and the like). For every
shape fact say what it is and what it is not ("short and chunky, not slim"). Only what the
photos and the page give; never a guess written as a fact. Short sentences, no headings.

When the page sells a set of different-looking pieces, describe the set once and each
different-looking piece in its own sentence naming its library photo number. When the page
sells colours or sizes of one product, describe the shape once; the colour comes from the
chosen option's photo.

When earlier parts and differences are given, test pictures drawn from the earlier parts did
not match the real product. Rewrite only the parts the differences show were off, so the next
drawing matches; keep the other parts as they were."""

BOX_INSTRUCTIONS = """Find the product shown in the reference photo inside the drawn picture.
Give a tight box around the whole product in the drawn picture (left, top, right, bottom as
shares of the picture's width and height, 0 to 1). If it is not there, give a box of zero
size."""

COMPARE_INSTRUCTIONS = """Two cuts of one product at the same product height: the real product
from the shop's photo, and the product a picture model drew from a description. Compare the
drawn product with the real one, part by part, as a careful inspector would.
For each part listed, say whether the drawn product is the same as the real one, and in one
line what differs. Same means: a part is there or not there in both, parts join the same way,
block or flat the same, the same colour, the same printed words. A difference you can't be
sure of because the drawn product is too small or hidden: say same and note it.
Then measure each named measure on the drawn product, the same way it was measured on the
real one, and give the share you read."""

PART_NAMES = (
    "parts",
    "depth",
    "edges_and_surface",
    "joins",
    "missing",
    "colour_and_material",
    "printed_words",
)
PART_LABELS = {
    "parts": "Parts",
    "size": "Size",
    "proportions": "Proportions",
    "depth": "Depth",
    "edges_and_surface": "Edges and surface",
    "joins": "How the parts join",
    "missing": "What most products of this kind have that this one doesn't",
    "colour_and_material": "Colour and material",
    "printed_words": "Printed words",
    "sides": "Sides the photos show",
}

IN_HAND_SHOT = (
    "Draw one sharp vertical phone photo: the product held close in a person's hand or "
    "lying on an open palm, close up, filling much of the frame, plain soft background, "
    "daylight."
)
IN_USE_SHOT = (
    "Draw one sharp vertical phone photo, medium-close, of an adult using or wearing the "
    "product at its real size: {use}"
)


class _MeasureHandoff(Handoff):
    product_url: str
    photos: list[str]


class _LookHandoff(Handoff):
    product_url: str
    page_text: str
    real_size: str
    photos: list[str]
    round: int
    measuring_cut: str
    earlier: str
    differences: list[str]


class _BoxHandoff(Handoff):
    round: int
    picture: str
    test_picture: str


class _CompareHandoff(Handoff):
    round: int
    picture: str
    look: str
    test_picture: str
    real_cut: str
    drawn_cut: str
    parts: list[str]
    measures: list[str]


class Box(BaseModel):
    left: float
    top: float
    right: float
    bottom: float


class Measured(BaseModel):
    photo: int
    box: Box


class Measure(BaseModel):
    name: str
    share: float


class LookParts(BaseModel):
    what_it_is: str
    parts: str
    size: str
    proportions: str
    depth: str
    edges_and_surface: str
    joins: str
    missing: str
    colour_and_material: str
    printed_words: str
    sides: str
    use_line: str


class FirstLook(LookParts):
    measures: list[Measure]


class Found(BaseModel):
    box: Box


class PartCheck(BaseModel):
    part: str
    same: bool
    what_differs: str


class Compared(BaseModel):
    parts: list[PartCheck]
    measures: list[Measure]


def joined(parts: LookParts) -> str:
    """The look line: the parts in order, each labelled."""
    lines = [parts.what_it_is.strip().rstrip(".") + "."]
    for name, label in PART_LABELS.items():
        text = " ".join(str(getattr(parts, name)).split())
        if text:
            lines.append(f"{label}: {text.rstrip('.')}.")
    return " ".join(lines)


def real_photos(job: Job) -> list[LibraryEntry]:
    """The ad's real photos of the product, as they came: page photos and owner photos (never
    a video frame, face-swapped copy or drawn picture), close-ups (product alone) first."""
    items = [
        item
        for item in library_items.originals(job)
        if library_items.is_original_shop_photo(item) and item.kind != "how-to"
    ]
    return sorted(items, key=lambda item: (item.alone != "yes", item.kind != "side", item.number))


def has_face(job: Job, item: LibraryEntry) -> bool:
    photos = job.product.photos
    if isinstance(item.source, PagePhoto):
        photo = photos.filter(position=item.source.photo).first()
    elif isinstance(item.source, OwnerPhoto):
        photo = photos.filter(file=item.source.original).first()
    else:
        return False
    return bool(photo is not None and photo.has_face)


def for_drawing(job: Job, numbers: list[int]) -> tuple[list[LibraryEntry], str]:
    """The originals sent as the product: only real photos among `numbers` (the planned
    product photos), faceless ones when any exist, else every real photo when none of
    `numbers` is real. Gives them, close-ups first, and a note for the report when photos with
    a face had to go (each is cut to its true crop where the library has one: `as_sent`)."""
    real = {item.number: item for item in real_photos(job)}
    chosen = [real[number] for number in dict.fromkeys(numbers) if number in real]
    if not chosen:
        chosen = list(real.values())[:3]
    faceless = [item for item in chosen if not has_face(job, item)]
    if faceless:
        return _ordered(faceless), ""
    if not chosen:
        return [], ""
    note = (
        "Every real photo of the product shows a face, so photos "
        f"{', '.join(str(item.number) for item in chosen)} went as the product, cropped to "
        "the product where the library had a crop."
    )
    return _ordered(chosen), note


def as_sent(job: Job, item: LibraryEntry) -> LibraryEntry:
    """A real photo as it goes as the product: itself, or its true crop when it shows a face
    and the library holds the crop. Never face-swapped or redrawn."""
    if not has_face(job, item):
        return item
    if isinstance(item.source, PagePhoto):
        from . import side_photos

        answer = side_photos.answer_of(job)
        if answer is not None:
            made = side_photos.true_crop(job, item, side_photos.box_of(answer, item.number))
            if isinstance(made, LibraryEntry):
                return made
    return next(
        (
            each
            for each in library.library_of(job)
            if isinstance(each.source, TrueCrop) and each.source.of == item.number
        ),
        item,
    )


def _ordered(items: list[LibraryEntry]) -> list[LibraryEntry]:
    return sorted(items, key=lambda item: (item.alone != "yes", item.kind != "side"))


def look_of(product: Product) -> str:
    return product.product_look.strip()


def drawing_line(job: Job) -> str:
    # Read again: a drawing that waited for `ensure` holds a Product loaded before it was saved.
    look = look_of(Product.objects.get(pk=job.product_id))
    return DRAWING_LINE.format(look=look) if look else ""


def start(job: Job) -> None:
    """Write the look line in the background once the page's photos are in the library."""
    product = job.product
    if product.product_look_status:
        return
    Product.objects.filter(pk=product.pk, product_look_status="").update(
        product_look_status=PENDING
    )

    def work() -> None:
        from .threads import closing_its_connection

        try:
            closing_its_connection(ensure, job)
        except Exception:
            logger.exception("Job %s: the look line write stopped", job.pk)

    threading.Thread(target=work, daemon=True, name="product-look").start()


def ensure(job: Job) -> str:
    """The look line, written now when it isn't yet (a drawing needs it): written in fixed
    parts from the real photos and measured proportions, then tested on two test pictures and
    rewritten where they differ from the real product (#1551). A failure never blocks:
    drawings go without it, or with the newest version, with a developer notice."""
    with job_locks.one_at_a_time(LOOK_LOCK, str(job.product_id)):
        product = Product.objects.get(pk=job.product_id)
        if product.product_look_status in (READY, FAILED):
            return look_of(product)
        photos = real_photos(job)[:MOST_PHOTOS]
        if not photos:
            _failed(product, "no real photo of the product is in the library")
            return ""
        test = _LookTest(job, product, photos)
        try:
            with charged_to(None):
                look = test.run()
        except Exception as error:
            logger.exception("Job %s: the look line couldn't be written", job.pk)
            test.save_record(error=str(error))
            _failed(product, str(error))
            return ""
        with transaction.atomic():
            kept = Product.objects.select_for_update().get(pk=product.pk)
            if kept.product_look_status != READY:
                kept.product_look = look
                kept.product_look_status = READY
                kept.save(update_fields=["product_look", "product_look_status"])
        test.report()
        return look_of(kept)


class _LookTest:
    """One product's look line: measured, written, tested and rewritten, every round kept in
    `record` (saved as a JSON file for the report page)."""

    def __init__(self, job: Job, product: Product, photos: list[LibraryEntry]) -> None:
        self.job = job
        self.product = product
        self.photos = photos
        self.started = time.monotonic()
        self.measuring: LibraryEntry = photos[0]
        self.measuring_cut = ""
        self.real_cut = ""
        self.measures: list[Measure] = []
        self.rounds: list[dict[str, Any]] = []
        self.saved_round = 0
        self.passed = False
        self.error = ""
        self.stopped_by_time = False
        self.record_key = ""
        self.record: dict[str, Any] = {"started_at": timezone.now().isoformat()}

    def run(self) -> str:
        self._measure()
        first = self._write(1, None, [])
        assert isinstance(first, FirstLook)
        self.measures = [each for each in first.measures if each.share > 0][:6]
        parts: LookParts = first
        best: tuple[int, int, str] | None = None
        for number in range(1, MOST_ROUNDS + 1):
            look = joined(parts)
            done = {"round": number, "look": look, "parts": parts.model_dump()}
            self.rounds.append(done)
            if self._left() <= 0:
                self.stopped_by_time = True
                done["error"] = "not tested: the time limit was reached"
                best = best or (10**6, number, look)
                break
            pictures = self._both(number, look, parts.use_line)
            done["pictures"] = pictures
            errors = [
                f"{name}: {each['error']}" for name, each in pictures.items() if "error" in each
            ]
            if errors:
                # The test could not run: the newest written version is saved.
                done["error"] = "; ".join(errors)
                self.error = f"round {number}: {done['error']}"
                best = (0, number, look)
                break
            differences = [line for each in pictures.values() for line in each["differences"]]
            done["differences"] = differences
            done["passed"] = not differences
            if best is None or len(differences) <= best[0]:
                best = (len(differences), number, look)
            if not differences:
                self.passed = True
                break
            if number == MOST_ROUNDS or self._left() <= 0:
                self.stopped_by_time = self._left() <= 0
                break
            try:
                parts = self._write(number + 1, parts, differences)
            except Exception as error:
                self.error = f"rewrite {number + 1} failed: {error}"
                break
        assert best is not None
        self.saved_round = best[1]
        return best[2]

    def _left(self) -> float:
        return TIME_LIMIT_SECONDS - (time.monotonic() - self.started)

    def _measure(self) -> None:
        handoff = _MeasureHandoff(
            product_url=self.product.product_url,
            photos=[library_items.library_line(item) for item in self.photos],
        )
        try:
            answer = call_model(
                job=self.job,
                purpose=MEASURE_PURPOSE,
                instructions=MEASURE_INSTRUCTIONS,
                handoff=handoff,
                output=Measured,
                images=self._photo_images(),
            )
            self.measuring = next(
                (item for item in self.photos if item.number == answer.photo), self.photos[0]
            )
            self.measuring_cut = _cut(
                self.measuring.file,
                answer.box,
                f"{self.product.pk}/measuring",
                longest=MEASURING_SIDE,
            )
        except Exception as error:
            logger.warning("Job %s: the measuring cut failed: %s", self.job.pk, error)
            self.record["measuring_error"] = str(error)
            self.measuring_cut = _cut(
                self.measuring.file,
                WHOLE_BOX,
                f"{self.product.pk}/measuring",
                longest=MEASURING_SIDE,
            )
        self.real_cut = _scaled(self.measuring_cut, f"{self.product.pk}/real", height=CUT_HEIGHT)

    def _photo_images(self) -> list[Image]:
        return [Image(f"Library photo {item.number}", item.file) for item in self.photos]

    def _write(self, number: int, earlier: LookParts | None, differences: list[str]) -> LookParts:
        handoff = _LookHandoff(
            product_url=self.product.product_url,
            page_text=(self.product.page_text_full or self.product.page_text)[:6000],
            real_size=self.product.real_size,
            photos=[library_items.library_line(item) for item in self.photos],
            round=number,
            measuring_cut=self.measuring_cut,
            earlier=earlier.model_dump_json() if earlier is not None else "",
            differences=differences,
        )
        images = [
            *self._photo_images(),
            Image(
                f"Measuring cut (library photo {self.measuring.number}, enlarged)",
                self.measuring_cut,
            ),
        ]
        output: type[LookParts] = FirstLook if earlier is None else LookParts
        return call_model(
            job=self.job,
            purpose=PURPOSE,
            instructions=WRITER_INSTRUCTIONS,
            handoff=handoff,
            output=output,
            images=images,
            pay_once=True,
        )

    def _both(self, number: int, look: str, use: str) -> dict[str, dict[str, Any]]:
        """Both test pictures of a round, drawn and compared at the same time."""
        if connection.in_atomic_block:
            return {name: self._safely(number, look, use, name) for name in TEST_PICTURES}
        from .threads import closing_its_connection

        pool = ThreadPoolExecutor(max_workers=len(TEST_PICTURES))
        asked = {
            name: pool.submit(
                copy_context().run, closing_its_connection, self._safely, number, look, use, name
            )
            for name in TEST_PICTURES
        }
        done, _ = wait(asked.values(), timeout=max(self._left(), 1))
        pool.shutdown(wait=False, cancel_futures=True)
        results: dict[str, dict[str, Any]] = {}
        for name, future in asked.items():
            if future in done:
                results[name] = future.result()
            else:
                self.stopped_by_time = True
                results[name] = {"error": "stopped at the time limit"}
        return results

    def _safely(self, number: int, look: str, use: str, name: str) -> dict[str, Any]:
        found: dict[str, Any] = {}
        try:
            with text_step():
                self._test(number, look, use, name, found)
        except Exception as error:
            logger.warning("Job %s: look test %s %s failed: %s", self.job.pk, number, name, error)
            found["error"] = str(error) or type(error).__name__
        return found

    def _test(self, number: int, look: str, use: str, name: str, found: dict[str, Any]) -> None:
        from agents.scene_prompts import PRODUCT_DESIGN_LINE

        real, _ = for_drawing(self.job, [self.measuring.number])
        sent = [as_sent(self.job, item) for item in real]
        lines = [
            f"Image {index}: The product, a real photo of it (library photo {item.number}). "
            "Match its design, colours and lettering exactly."
            for index, item in enumerate(real, 1)
        ]
        shot = IN_HAND_SHOT if name == IN_HAND else IN_USE_SHOT.format(use=use.strip())
        size = self.product.real_size.strip()
        prompt = "\n".join(
            part
            for part in [
                *lines,
                shot,
                f"Real size of the product: {size}" if size else "",
                DRAWING_LINE.format(look=look),
                PRODUCT_DESIGN_LINE,
            ]
            if part
        )
        picture = edit_picture(
            job=self.job,
            purpose=TEST_PURPOSE,
            prompt=prompt,
            pictures=[item.file for item in sent],
            details={"round": number, "picture": name, "look": look},
        )
        found["test_picture"] = picture
        found["prompt"] = prompt
        box = call_model(
            job=self.job,
            purpose=BOX_PURPOSE,
            instructions=BOX_INSTRUCTIONS,
            handoff=_BoxHandoff(round=number, picture=name, test_picture=picture),
            output=Found,
            images=[Image("Reference photo", self.measuring_cut), Image("Drawn picture", picture)],
        ).box
        drawn = _cut(picture, box, f"{self.product.pk}/round-{number}-{name}", height=CUT_HEIGHT)
        found["real_cut"] = self.real_cut
        found["drawn_cut"] = drawn
        compared = call_model(
            job=self.job,
            purpose=COMPARE_PURPOSE,
            instructions=COMPARE_INSTRUCTIONS,
            handoff=_CompareHandoff(
                round=number,
                picture=name,
                look=look,
                test_picture=picture,
                real_cut=self.real_cut,
                drawn_cut=drawn,
                parts=[f"{part}: {PART_LABELS[part]}" for part in PART_NAMES],
                measures=[each.name for each in self.measures],
            ),
            output=Compared,
            images=[Image("Real product", self.real_cut), Image("Drawn product", drawn)],
        )
        differences: list[str] = []
        found["parts"] = [each.model_dump() for each in compared.parts]
        for each in compared.parts:
            if not each.same:
                differences.append(f"{name}: {each.part}: {each.what_differs}")
        drawn_shares = {_key(each.name): each.share for each in compared.measures}
        measures = []
        for wanted in self.measures:
            read = drawn_shares.get(_key(wanted.name))
            off = abs(read - wanted.share) / wanted.share if read and read > 0 else None
            measures.append({"name": wanted.name, "real": wanted.share, "drawn": read, "off": off})
            if off is not None and off > TOLERANCE:
                differences.append(
                    f"{name}: {wanted.name} reads {read:.2f} on the drawing, {wanted.share:.2f} on "
                    f"the real product ({off:.0%} off)"
                )
        found["measures"] = measures
        found["differences"] = differences

    def save_record(self, error: str = "") -> None:
        self.record.update(
            {
                "finished_at": timezone.now().isoformat(),
                "seconds": round(time.monotonic() - self.started),
                "stopped_by_time": self.stopped_by_time,
                "measuring_photo": self.measuring.number,
                "measuring_cut": self.measuring_cut,
                "real_cut": self.real_cut,
                "measures": [each.model_dump() for each in self.measures],
                "saved_round": self.saved_round,
                "passed": self.passed,
                "error": error or self.error,
                "tolerance": TOLERANCE,
                "rounds": self.rounds,
            }
        )
        try:
            self.record_key = file_store.save(
                f"product-looks/{self.product.pk}/test.json",
                json.dumps(self.record, indent=1, default=str).encode(),
            )
        except Exception:
            logger.exception("Job %s: the look test record couldn't be saved", self.job.pk)

    def report(self) -> None:
        self.save_record()
        saved = next((each for each in self.rounds if each["round"] == self.saved_round), {})
        where = f" Record: {self.record_key}." if self.record_key else ""
        if self.passed:
            notices.post_notice(
                self.product,
                notices.PRODUCT_LOOK_TESTED,
                f"The look line passed its test in round {self.saved_round} of "
                f"{len(self.rounds)}.{where}",
                Message.Level.INFO,
            )
            return
        if self.error and not saved.get("differences"):
            why = f"the test could not run ({self.error}), so the newest version was saved"
        else:
            still = "; ".join(saved.get("differences") or []) or "not tested"
            why = (
                f"no version passed in {len(self.rounds)} rounds"
                + (" (stopped at the time limit)" if self.stopped_by_time else "")
                + f"; round {self.saved_round} had the fewest differences and was saved. "
                f"Still different: {still}" + (f". Also: {self.error}" if self.error else "")
            )
        notices.post_notice(
            self.product,
            notices.PRODUCT_LOOK_TEST_FAILED,
            f"The look line test: {why}.{where}",
            Message.Level.PROBLEM,
        )


WHOLE_BOX = Box(left=0, top=0, right=1, bottom=1)


def _key(name: str) -> str:
    return " ".join(name.lower().replace("/", " / ").split())


def _cut(key: str, box: Box, name: str, *, longest: int = 0, height: int = 0) -> str:
    """The picture at `key` cut at `box` with a small margin, scaled so its longest side is
    `longest` or its height is `height`."""
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        picture = PIL.ImageOps.exif_transpose(opened).convert("RGB")
    width, tall = picture.size
    left, right = sorted(min(max(edge, 0.0), 1.0) for edge in (box.left, box.right))
    top, bottom = sorted(min(max(edge, 0.0), 1.0) for edge in (box.top, box.bottom))
    if right - left < 0.005 or bottom - top < 0.005:
        raise ValueError("the product's box is empty")
    margin_x = (right - left) * CUT_MARGIN
    margin_y = (bottom - top) * CUT_MARGIN
    piece = picture.crop(
        (
            round(max(0.0, left - margin_x) * width),
            round(max(0.0, top - margin_y) * tall),
            round(min(1.0, right + margin_x) * width),
            round(min(1.0, bottom + margin_y) * tall),
        )
    )
    return _saved(_resized(piece, longest=longest, height=height), name)


def _scaled(key: str, name: str, *, height: int) -> str:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        picture = opened.convert("RGB")
    return _saved(_resized(picture, height=height), name)


def _resized(picture: PIL.Image.Image, *, longest: int = 0, height: int = 0) -> PIL.Image.Image:
    width, tall = picture.size
    scale = longest / max(width, tall) if longest else height / tall
    size = (max(1, round(width * scale)), max(1, round(tall * scale)))
    return picture.resize(size, PIL.Image.Resampling.LANCZOS)


def _saved(picture: PIL.Image.Image, name: str) -> str:
    data = io.BytesIO()
    picture.save(data, format="PNG")
    return file_store.save(f"product-looks/{name}.png", data.getvalue())


def _failed(product: Product, why: str) -> None:
    Product.objects.filter(pk=product.pk).update(product_look_status=FAILED)
    notices.post_notice(
        product,
        notices.PRODUCT_LOOK_FAILED,
        f"The look line couldn't be written, so drawings go without it: {why}",
        Message.Level.PROBLEM,
    )


def correct(product: Product, look: str) -> None:
    """The owner's correction, as the Producer wrote it: kept as is (no check yet, #1519)."""
    Product.objects.filter(pk=product.pk).update(
        product_look=" ".join(look.split()), product_look_status=READY
    )


def show_owner(job: Job) -> None:
    """Post the look line in the chat once, with the first plan."""
    product = Product.objects.get(pk=job.product_id)
    if product.product_look_status not in (READY, FAILED):
        ensure(job)
        product.refresh_from_db()
    look = look_of(product)
    session = job.session
    if not look or session is None:
        return
    if session.messages.filter(text__startswith=OWNER_LINE.split("\n", 1)[0]).exists():
        return
    notices.post_notice(
        product, notices.PRODUCT_LOOK_SHOWN, OWNER_LINE.format(look=look), Message.Level.INFO
    )
