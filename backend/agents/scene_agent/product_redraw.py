"""The product redraw (ADR 0032): when the picture check flags a tiny product in a drawn
picture, code redraws only a square around the product (the patch), enlarged beside the real
photos (or the product's enlarged guides), pastes it back and checks the picture again, and
again from the last picture, with the check's own words, while the check still flags it, up to
MOST_TINY_REDRAWS. A product that is not tiny, or of unknown size, keeps its picture as drawn
with its first ruling (#1643). The redraw the Producer asks for itself (`check_product_look`,
fix only the product) calls `redraw_product` for any product. Never blocks: any skip or error
keeps the last kept picture and its ruling."""

import io
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy
import PIL.Image
import PIL.ImageOps
from pydantic import Field

from adforge import file_store
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from chat.models import Message
from gateway.gateway import call_model, edit_picture
from gateway.types import BlockedBySafetyFilter, Handoff, Image
from jobs import as_the_product, joined_pages, notices, product_guides, product_look, tiny_product
from jobs.library import LibraryEntry
from jobs.models import Job, ProducedItem

from .photos import SelectedPhoto

logger = logging.getLogger(__name__)

PURPOSE = "redraw_product_patch"
# The numbers below come from a stills test of one 9 mm product (spec #1623): a square of 4
# times the main part's longer side, enlarged to 1024x1024 beside the real photos, fixed 4 of 4
# pictures with a product fault.
PATCH_SIDE = 1024
CUT_TIMES = 4
SMALLEST_CUT = 200
# The safety filter refused a tight enlarged cut of bare skin twice; a cut 2.4 times wider
# went through.
WIDER = 2.4
# The pasted patch fades out over this share of each side, so its edge doesn't show.
FADE = 0.12
# A redrawn main part more than this far off the first one's height or width is drawn again:
# a "same size" request came back bigger in 2 of 4 redraws, and a height-only guard let a
# thinner product through.
SIZE_SLACK = 0.20
MOST_PHOTOS = 3
# A tiny product is redrawn again while the check still flags it, up to this many redraws in
# all, the first included (spec #1623: in one test ad, 3 pictures still flagged after one
# redraw passed after 3, 1 and 1 more, each from the last picture with the check's words).
MOST_TINY_REDRAWS = 4

# Why a redraw was skipped when the product isn't in the picture.
NOT_FOUND = "the product was not found in the picture"

# What the box finder is searching: kept on its call's handoff.
DRAWN = "drawn picture"
REDRAWN = "redrawn patch"
# The picture check of a tiny product measures it and cuts it enlarged (#1626).
CHECKED = "picture to check"

FIND_INSTRUCTIONS = """Find the product shown in the reference photos inside the picture.
Give a tight box around the product's main part only: the part that carries its shape (such as
a pendant, a charm or the head of a tool), leaving out any chain, cord or strap that leads to
it. Give it in the picture (left, top, right, bottom as shares of the picture's width and
height, 0 to 1). If it is not there, give a box of zero size."""
FIND_WHOLE = """Find the product shown in the reference photo inside the picture.
Give a tight box around the WHOLE product: every part of it that shows, including any chain,
cord, strap or arm. Give it in the picture (left, top, right, bottom as shares of the picture's
width and height, 0 to 1). If it is not there, give a box of zero size."""

FIRST_LINE = (
    "Picture 1 is an enlarged part of a photo. Redraw the product in it so it is exactly the "
    "real product shown in {shown}."
)
SIZE_LINE = (
    "Keep the product exactly the same size as in picture 1: its height is {share:.0%} of the "
    "picture's height there, and it stays {share:.0%}."
)
WORDS_LINE = "What must change in the product: {words}"
GUIDE_LINE = (
    "{guides}{scale}. Copy the product's outline and "
    "proportions from {them} part for part: every part as wide and as thick as there, and no "
    "part that {they} not show."
)
# Quotes the check and names no kind of fault: a line that said "make those parts as wide and
# as thick as..." made no sense on a picture whose fault was a second copy of the product.
CHECK_LINE = (
    'A check of picture 1 against the real product found this wrong: "{says}" Fix exactly '
    "that, from the real product in {shown}."
)
FLAGGED_LINE = (
    "Code redrew the product once, enlarged, after the picture check flagged it (first check: "
    "{says}); the check shown is on the redrawn picture."
)
ASKED_LINE = (
    "Code redrew only the product, enlarged, as asked; the check shown is on the redrawn picture."
)
REPEATED_LINE = (
    "Code redrew only the product's square {times} times after the picture check flagged it, "
    "each time from the last picture with the check's own words, and {ended}; the check shown "
    "is on the last redrawn picture (last check on the product: {says})."
)
PASSED = "it ended because the check passed the product"
AT_LIMIT = "it stopped at the limit of {most} redraws"
STOPPED = "it stopped because the next redraw could not be made"


class _FindHandoff(Handoff):
    picture: str
    searching: str
    # Preserve the handoff for saved main-part searches.
    whole: bool = Field(default=False, exclude_if=lambda value: not value)
    # The one piece of a joined product (jobs.joined_pages) searched for.
    product_to_find: str = Field(default="", exclude_if=lambda value: not value)


@dataclass(frozen=True)
class Redrawn:
    """The kept picture, its kept ruling, and the redraw's record (None when nothing was
    redrawn or tried). `line` is what the Producer is told, blank when nothing was redrawn."""

    file: str
    ruling: dict[str, Any]
    record: dict[str, Any] | None = None

    @property
    def line(self) -> str:
        return str((self.record or {}).get("line", ""))


def line_of(made: ProducedItem) -> str:
    """What the Producer is told of the picture `made`'s product redraw; blank for none."""
    return str(((made.sent or {}).get("product_redraw") or {}).get("line", ""))


def is_product_flag(ruling: dict[str, Any] | None) -> bool:
    """Whether the picture check failed the picture on its product (`product_same`)."""
    answers = (ruling or {}).get("answers")
    same = answers.get("product_same") if isinstance(answers, dict) else None
    return (
        (ruling or {}).get("status") == "failed"
        and isinstance(same, dict)
        and same.get("passes") is False
    )


def on_product_flag(
    job: Job,
    key: str,
    ruling: dict[str, Any],
    *,
    recheck: Callable[[str], dict[str, Any]],
    colour: str = "",
    scene: int | None = None,
    source: SelectedPhoto | None = None,
    alone: joined_pages.Alone | None = None,
) -> Redrawn:
    """The picture `key` with its product redrawn when `ruling` is a product flag on a tiny
    product; else as it is, with its ruling, at no cost (#1643: on a product that is not tiny
    the redraw rarely passed the second check and left a see-through second copy, so the
    Producer decides what to do with the flag)."""
    if not _flagged(ruling, alone) or not tiny_product.job_is_tiny(job):
        return Redrawn(key, ruling)
    first = redraw_product(
        job, key, ruling, recheck=recheck, colour=colour, scene=scene, source=source, alone=alone
    )
    if not _flagged(first.ruling, alone) or "skipped" in (first.record or {}):
        return first
    return _repeat(
        job, first, recheck=recheck, colour=colour, scene=scene, source=source, alone=alone
    )


def _repeat(
    job: Job,
    first: Redrawn,
    *,
    recheck: Callable[[str], dict[str, Any]],
    colour: str,
    scene: int | None,
    source: SelectedPhoto | None,
    alone: joined_pages.Alone | None,
) -> Redrawn:
    """A tiny product still flagged after `first`: redrawn again from the picture just kept,
    with the kept check's own words, while the check flags it, up to MOST_TINY_REDRAWS."""
    kept, chain, stopped = first, [first.record or {}], False
    while _flagged(kept.ruling, alone) and len(chain) < MOST_TINY_REDRAWS:
        again = redraw_product(
            job,
            kept.file,
            kept.ruling,
            recheck=recheck,
            colour=colour,
            wrong=_says(kept.ruling, alone),
            scene=scene,
            after=len(chain),
            source=source,
            alone=alone,
        )
        if "skipped" in (again.record or {}):
            # The reason is in the skip's developer notice.
            stopped = True
            break
        kept = again
        chain.append(again.record or {})
    if len(chain) == 1:
        return first
    if not _flagged(kept.ruling, alone):
        ended = PASSED
    elif stopped:
        ended = STOPPED
    else:
        ended = AT_LIMIT.format(most=MOST_TINY_REDRAWS)
    record = {
        **chain[-1],
        "first_file": chain[0]["first_file"],
        "first_ruling": chain[0]["first_ruling"],
        "redraws": [
            {"patch": each.get("patch"), "file": each.get("file"), "ruling": each.get("ruling")}
            for each in chain
        ],
        "line": REPEATED_LINE.format(
            times=len(chain), ended=ended, says=_says(kept.ruling, alone) or "no fault"
        ),
    }
    return Redrawn(kept.file, kept.ruling, record)


def _says(ruling: dict[str, Any], alone: joined_pages.Alone | None) -> str:
    """The check's own words about the product in `ruling`."""
    if alone is not None:
        return " ".join(
            str(each["says"]) for each in ruling.get("pieces", []) if each["name"] == alone.name
        )
    answers = ruling.get("answers")
    same = answers.get("product_same") if isinstance(answers, dict) else None
    return str(same.get("says") or "") if isinstance(same, dict) else ""


def _guides_in(job: Job, colour: str) -> list[product_guides.Guide]:
    """The product's guides cut from a photo that shows it in `colour` (or in no one colour):
    a guide of another option would redraw the product in the wrong colour. None leaves the
    redraw to the real photos."""
    guides = product_guides.of_job(job)
    if not colour or not guides:
        return guides
    shows = {
        item.number for item in as_the_product.real_photos(job) if item.colour in (colour, "none")
    }
    return [guide for guide in guides if guide.photo in shows]


def failed_pieces(ruling: dict[str, Any] | None) -> list[str]:
    """The pieces of a joined product the picture check failed, by name."""
    return [each["name"] for each in (ruling or {}).get("pieces", []) if each["passes"] is False]


def _flagged(ruling: dict[str, Any], alone: joined_pages.Alone | None) -> bool:
    if alone is not None:
        return is_product_flag(ruling) and alone.name in failed_pieces(ruling)
    return is_product_flag(ruling)


def redraw_product(
    job: Job,
    key: str,
    ruling: dict[str, Any],
    *,
    recheck: Callable[[str], dict[str, Any]],
    colour: str = "",
    words: str = "",
    wrong: str = "",
    scene: int | None = None,
    after: int = 0,
    source: SelectedPhoto | None = None,
    alone: joined_pages.Alone | None = None,
) -> Redrawn:
    """Redraw the product in the picture `key` once: its patch, enlarged, beside the product's
    guides when it has them (jobs/product_guides.py), else up to MOST_PHOTOS real photos,
    pasted back and checked again by `recheck`. `words` say what must change in the product,
    for a redraw asked for without a flag; `wrong` is the last check's own words about it, for
    a repeat. `after` counts the redraws already kept before this one. `alone` redraws one
    piece of a joined product, from `source`, a photo of it. Never raises."""
    # Imported here: agents.pause imports the drawing modules that call this one.
    from agents.pause import StoppedByPause

    started = time.monotonic()
    name = f"product-redraw/{job.pk}/{uuid.uuid4().hex[:12]}"
    record: dict[str, Any] = {"first_file": key, "first_ruling": ruling}
    piece = alone.name if alone is not None else ""
    if piece:
        record["piece"] = piece
    try:
        if source is None:
            guides = _guides_in(job, colour)
        elif source.original_file == source.file:
            guide = next(
                (
                    guide
                    for guide in product_guides.of_job(job)
                    if guide.photo == source.library_number
                ),
                None,
            )
            guides = [guide] if guide is not None else []
        else:
            guides = []
        if guides:
            references = [guide.file for guide in guides]
            record["guides"] = references
        elif source is not None:
            references = [source.file]
            record["photos"] = [source.library_number]
        else:
            photos = real_photos(job, colour)
            if not photos:
                raise _Skip("no real photo of the product")
            references = [photo.file for photo in photos]
            record["photos"] = [photo.number for photo in photos]
        # An owner-requested fix keeps their updated look line alongside their change.
        asked = Asked(
            # The look line of a joined product describes every piece, so one piece goes without.
            look=product_look.drawing_line(job) if (source is None or words) and not piece else "",
            words=words,
            wrong=wrong,
            guided=bool(guides),
            alone=alone,
        )
        box = find(job, key, references, DRAWN, piece=piece)
        if box is None:
            raise _Skip(NOT_FOUND)
        record["box"] = box.model_dump()
        picture = _open(key)
        record["refused"] = []
        made = None
        for times in (1.0, WIDER):
            cut = square(picture.size, box, times)
            left, top, side = cut
            patch = picture.crop((left, top, left + side, top + side)).resize(
                (PATCH_SIDE, PATCH_SIDE), PIL.Image.Resampling.LANCZOS
            )
            patch_key = _save(patch, f"{name}-patch.png")
            height = (box.bottom - box.top) * picture.size[1] / side
            width = (box.right - box.left) * picture.size[0] / side
            record.update(
                cut={"left": left, "top": top, "side": side},
                patch=patch_key,
                size_before={"height": round(height, 4), "width": round(width, 4)},
            )
            try:
                made = _redraw(
                    job, patch_key, references, height, asked, size_first=False, wider=times > 1
                )
                break
            except BlockedBySafetyFilter:
                record["refused"].append(side)
        if made is None:
            raise _Skip("the picture model's safety filter refused the patch twice")
        tries = [made]
        found = [find(job, made, references, REDRAWN, piece=piece)]
        offs = [_off(found[0], height, width)]
        if offs[0] is None or offs[0] > SIZE_SLACK:
            try:
                again = _redraw(
                    job, patch_key, references, height, asked, size_first=True, wider=times > 1
                )
            except BlockedBySafetyFilter:
                record["refused"].append(side)
            else:
                tries.append(again)
                found.append(find(job, again, references, REDRAWN, piece=piece))
                offs.append(_off(found[-1], height, width))
        # Not found in the redrawn patch counts as the worst.
        ranks = [float("inf") if off is None else off for off in offs]
        kept = ranks.index(min(ranks))
        record.update(
            tries=tries,
            kept_try=kept,
            size_off=[None if off is None else round(off, 4) for off in offs],
            sizes_after=[
                None
                if each is None
                else {
                    "height": round(each.bottom - each.top, 4),
                    "width": round(each.right - each.left, 4),
                }
                for each in found
            ],
        )
        redrawn = _open(tries[kept]).resize((side, side), PIL.Image.Resampling.LANCZOS)
        pasted = picture.copy()
        pasted.paste(redrawn, (left, top), fade(side))
        new_key = _save(pasted, f"{name}-redrawn.png")
        new_ruling = recheck(new_key)
        says = _says(ruling, alone)
        record.update(
            file=new_key,
            ruling=new_ruling,
            seconds=round(time.monotonic() - started, 1),
            line=FLAGGED_LINE.format(says=says) if _flagged(ruling, alone) else ASKED_LINE,
        )
        return Redrawn(new_key, new_ruling, record)
    except StoppedByPause:
        # The owner paused or dropped the ad: the step stops, as before any paid request.
        raise
    except Exception as error:
        why = str(error) if isinstance(error, _Skip) else f"{type(error).__name__}: {error}"
        logger.warning("Job %s: product redraw skipped: %s", job.pk, why)
        record.update(skipped=why, seconds=round(time.monotonic() - started, 1))
        kept_as = (
            f"as it was after {after} product redraw{'s' if after > 1 else ''}, with its last check"
            if after
            else "as drawn, with its first check"
        )
        what = "flagged on the product" if _flagged(ruling, alone) else "whose redraw was asked"
        notices.post_notice(
            job,
            notices.PRODUCT_REDRAW_SKIPPED,
            f"A picture {what} was kept {kept_as}: the product redraw was skipped ({why}).",
            Message.Level.PROBLEM,
            scene=scene,
        )
        return Redrawn(key, ruling, record)


def real_photos(job: Job, colour: str) -> list[LibraryEntry]:
    """Up to MOST_PHOTOS real photos as they go as the product in `colour`; else any of the
    ad's real photos."""
    chosen = as_the_product.chosen(job, job.product_photos, colour=colour).photos
    return [
        as_the_product.sent_as(job, item)
        for item in (chosen or as_the_product.real_photos(job))[:MOST_PHOTOS]
    ]


@dataclass(frozen=True)
class Asked:
    """What the redraw's words carry besides the size: the look line, words about what must
    change, the last check's words about the product, and whether the references are guides."""

    look: str
    words: str = ""
    wrong: str = ""
    guided: bool = False
    alone: joined_pages.Alone | None = None


def _redraw(
    job: Job,
    patch: str,
    references: list[str],
    share: float,
    asked: Asked,
    *,
    size_first: bool,
    wider: bool,
) -> str:
    return edit_picture(
        job=job,
        purpose=PURPOSE,
        prompt=prompt(len(references), share, asked, size_first=size_first, wider=wider),
        pictures=[patch, *references],
        size=f"{PATCH_SIDE}x{PATCH_SIDE}",
        details={"size_first": size_first},
    )


def prompt(count: int, share: float, asked: Asked, *, size_first: bool, wider: bool = False) -> str:
    """The redraw's words for a patch and `count` real photos or guides. The look line is
    always in: a test redraw without it copied the photos' warm light and turned a silver
    product gold. A `wider` patch (after a safety refusal) is not at the guides' scale."""
    shown = f"pictures 2 to {count + 1}" if count > 1 else "picture 2"
    size = SIZE_LINE.format(share=share)
    lines = [
        FIRST_LINE.format(shown=shown),
        size if size_first else "",
        _guide_line(count, wider) if asked.guided else "",
        WORDS_LINE.format(words=asked.words) if asked.words else "",
        asked.look,
        CHECK_LINE.format(says=asked.wrong, shown=shown) if asked.wrong else "",
        "The product stays at the same place and the same angle as in picture 1.",
        "" if size_first else size,
        "Skin, cloth, hands, light and everything else stay exactly as they are in picture 1.",
        PRODUCT_DESIGN_LINE,
    ]
    words = "\n".join(line for line in lines if line)
    return asked.alone.edit(words) if asked.alone is not None else words


def _guide_line(count: int, wider: bool) -> str:
    scale = "" if wider else ", at about the same scale as picture 1"
    if count > 1:
        return GUIDE_LINE.format(
            guides=f"Pictures 2 to {count + 1} are enlarged real photos of the product",
            scale=scale,
            them="them",
            they="they do",
        )
    return GUIDE_LINE.format(
        guides="Picture 2 is an enlarged real photo of the product",
        scale=scale,
        them="it",
        they="it does",
    )


def find(
    job: Job,
    key: str,
    references: list[str],
    searching: str,
    *,
    try_once: bool = False,
    whole: bool = False,
    piece: str = "",
) -> product_look.Box | None:
    """The product's box in the picture as shares of it, or None when it isn't there. Of a
    joined product, the box of the one named `piece`, which `references` show."""
    box = call_model(
        job=job,
        purpose=product_look.BOX_PURPOSE,
        instructions=FIND_WHOLE if whole else FIND_INSTRUCTIONS,
        handoff=_FindHandoff(picture=key, searching=searching, whole=whole, product_to_find=piece),
        output=product_look.Found,
        pay_once=True,
        single_attempt=try_once,
        save_intent=try_once,
        images=[
            *(Image(f"Reference photo {n}", ref) for n, ref in enumerate(references, 1)),
            Image("The picture", key),
        ],
    ).box
    return found_box(box)


def found_box(box: product_look.Box) -> product_look.Box | None:
    """Normalize the finder's bounds. An empty box means the product was absent."""
    left, right = sorted((max(0.0, box.left), min(1.0, box.right)))
    top, bottom = sorted((max(0.0, box.top), min(1.0, box.bottom)))
    if right - left < 0.002 or bottom - top < 0.002:
        return None
    return product_look.Box(left=left, top=top, right=right, bottom=bottom)


def _off(found: product_look.Box | None, height: float, width: float) -> float | None:
    """How far the redrawn main part's height or width is from the first one's, as a share."""
    if found is None:
        return None
    return max(
        abs((found.bottom - found.top) / height - 1), abs((found.right - found.left) / width - 1)
    )


def square(size: tuple[int, int], box: product_look.Box, times: float) -> tuple[int, int, int]:
    """(left, top, side) of the patch around `box` in a picture of `size`: CUT_TIMES the box's
    longer side and at least SMALLEST_CUT, times `times`, never larger than the picture, kept
    inside it."""
    width, height = size
    longer = max((box.right - box.left) * width, (box.bottom - box.top) * height)
    side = min(round(max(CUT_TIMES * longer, SMALLEST_CUT) * times), width, height)
    centre_x = (box.left + box.right) / 2 * width
    centre_y = (box.top + box.bottom) / 2 * height
    left = min(max(round(centre_x - side / 2), 0), width - side)
    top = min(max(round(centre_y - side / 2), 0), height - side)
    return left, top, side


def fade(side: int) -> PIL.Image.Image:
    """The paste mask: opaque in the middle, fading to clear over the outer FADE of each side."""
    ramp = max(1.0, side * FADE)
    steps = numpy.arange(side, dtype=numpy.float32)
    line = numpy.clip(numpy.minimum(steps, side - 1 - steps) / ramp, 0.0, 1.0)
    return PIL.Image.fromarray((numpy.minimum.outer(line, line) * 255).astype(numpy.uint8), "L")


def _open(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return PIL.ImageOps.exif_transpose(opened).convert("RGB")


def _save(picture: PIL.Image.Image, name: str) -> str:
    data = io.BytesIO()
    picture.save(data, format="PNG")
    return file_store.save(name, data.getvalue())


class _Skip(Exception):
    pass
