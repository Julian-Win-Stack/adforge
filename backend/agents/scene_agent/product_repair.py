"""Prototype (#1587, never merged): when the picture check flags the product, code redraws
only a square around the product, enlarged, once, and the check runs again."""

import io
import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

import numpy
import PIL.Image
import PIL.ImageOps

from adforge import file_store
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from chat.models import Message
from gateway.gateway import call_model, edit_picture
from gateway.types import BlockedBySafetyFilter, Handoff, Image
from jobs import as_the_product, notices, product_look
from jobs.models import Job

from . import zoomed_guide

logger = logging.getLogger(__name__)

PURPOSE = "redraw_product_patch"
PATCH_SIDE = 1024
SMALLEST_CUT = 200
CUT_TIMES = 4
WIDER = 2.4
FADE = 0.12
SIZE_SLACK = 0.20
MOST_PHOTOS = 3

BOX_INSTRUCTIONS = """Find the product shown in the reference photos inside the drawn picture.
Give a tight box around the product's main part only: the part that carries its shape (such as
a pendant, a charm or the head of a tool), leaving out any chain, cord or strap that leads to
it. Give it in the drawn picture (left, top, right, bottom as
shares of the picture's width and height, 0 to 1). If it is not there, give a box of zero
size."""


class _BoxHandoff(Handoff):
    picture: str
    asked: str


def is_product_flag(ruling: dict[str, Any] | None) -> bool:
    answers = (ruling or {}).get("answers") or {}
    same = answers.get("product_same") if isinstance(answers, dict) else None
    return (
        (ruling or {}).get("status") == "failed"
        and isinstance(same, dict)
        and same.get("passes") is False
    )


def _open(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return PIL.ImageOps.exif_transpose(opened).convert("RGB")


def _save(picture: PIL.Image.Image, name: str) -> str:
    data = io.BytesIO()
    picture.save(data, format="PNG")
    return file_store.save(name, data.getvalue())


def find(job: Job, key: str, references: list[str], asked: str) -> product_look.Box | None:
    box = call_model(
        job=job,
        purpose=product_look.BOX_PURPOSE,
        instructions=BOX_INSTRUCTIONS,
        handoff=_BoxHandoff(picture=key, asked=asked),
        output=product_look.Found,
        images=[
            *(Image(f"Reference photo {n + 1}", ref) for n, ref in enumerate(references)),
            Image("Drawn picture", key),
        ],
    ).box
    left, right = sorted((max(0.0, box.left), min(1.0, box.right)))
    top, bottom = sorted((max(0.0, box.top), min(1.0, box.bottom)))
    if right - left < 0.002 or bottom - top < 0.002:
        return None
    return product_look.Box(left=left, top=top, right=right, bottom=bottom)


def _square(size: tuple[int, int], box: product_look.Box, times: float) -> tuple[int, int, int]:
    """(left, top, side) of a square around the box, kept inside the picture."""
    width, height = size
    box_w = (box.right - box.left) * width
    box_h = (box.bottom - box.top) * height
    side = round(max(CUT_TIMES * max(box_w, box_h), SMALLEST_CUT) * times)
    side = min(side, width, height)
    centre_x = (box.left + box.right) / 2 * width
    centre_y = (box.top + box.bottom) / 2 * height
    left = min(max(round(centre_x - side / 2), 0), width - side)
    top = min(max(round(centre_y - side / 2), 0), height - side)
    return left, top, side


def _mask(side: int) -> PIL.Image.Image:
    """Opaque in the middle, fading to clear over the outer FADE of each edge."""
    ramp = max(1.0, side * FADE)
    steps = numpy.arange(side, dtype=numpy.float32)
    edge = numpy.minimum(steps + 0.5, side - steps - 0.5) / ramp
    line = numpy.clip(edge, 0.0, 1.0)
    alpha = numpy.minimum.outer(line, line)
    return PIL.Image.fromarray((alpha * 255).astype(numpy.uint8), mode="L")


GUIDE_LINE = (
    "Pictures 2{more} are enlarged real photos of the product, at about the same scale as "
    "picture 1. Copy the product's outline and proportions from them part for part: every part "
    "as wide and as thick as there, and no part that they do not show."
)
WORDS_LINE = "What must change in the product: {words}"
WRONG_LINE = (
    "A check of picture 1 against the real photos found this wrong: {says} Fix exactly that: "
    "make those parts as wide and as thick as in pictures 2{more}."
)
# Prototype (#1587, Julian Dec 11 2026): a tiny product is redrawn again while the check still
# fails it, up to this many redraws in all (hand test: 3 failed pictures of chat 60521465 passed
# after 3, 1 and 1 more redraws).
TINY_MOST_REDRAWS = 4


def _prompt(
    count: int,
    share: float,
    *,
    size_first: bool,
    look: str,
    guided: bool = False,
    words: str = "",
    wrong: str = "",
) -> str:
    size = (
        "Keep the product exactly the same size as in picture 1: its height is "
        f"{share:.0%} of the picture's height there, and it stays {share:.0%}."
    )
    lines = [
        "Picture 1 is an enlarged part of a photo. Redraw the product in it so it is exactly "
        f"the real product shown in pictures 2 to {count + 1}"
        if count > 1
        else "Picture 1 is an enlarged part of a photo. Redraw the product in it so it is "
        "exactly the real product shown in picture 2.",
        *([size] if size_first else []),
        *([GUIDE_LINE.format(more=f" to {count + 1}" if count > 1 else "")] if guided else []),
        *([WORDS_LINE.format(words=words)] if words else []),
        look,
        *(
            [WRONG_LINE.format(says=wrong, more=f" to {count + 1}" if count > 1 else "")]
            if wrong
            else []
        ),
        "The product stays at the same place and the same angle as in picture 1.",
        *([] if size_first else [size]),
        "Skin, cloth, hands, light and everything else stay exactly as they are in picture 1.",
        PRODUCT_DESIGN_LINE,
    ]
    return "\n".join(line for line in lines if line)


def repair(
    job: Job,
    key: str,
    ruling: dict[str, Any],
    *,
    recheck: Callable[[str], dict[str, Any]],
    colour: str = "",
    asked: str | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """`_repair_once`; for a tiny product, again from the redrawn picture with the check's own
    words while the check still fails the product, up to TINY_MOST_REDRAWS redraws in all."""
    key, ruling, record = _repair_once(
        job, key, ruling, recheck=recheck, colour=colour, asked=asked
    )
    if record is None or record.get("skipped") or not zoomed_guide.is_tiny(job):
        return key, ruling, record
    chain = [record]
    while is_product_flag(ruling) and len(chain) < TINY_MOST_REDRAWS:
        says = str(ruling["answers"]["product_same"]["says"])
        again_key, again_ruling, again = _repair_once(
            job, key, ruling, recheck=recheck, colour=colour, asked=asked, wrong=says
        )
        if again is None or again.get("skipped") or again_key == key:
            break
        chain.append(again)
        key, ruling = again_key, again_ruling
    if len(chain) > 1:
        last = (ruling.get("answers") or {}).get("product_same") or {}
        record = {
            **chain[-1],
            "first_file": chain[0]["first_file"],
            "first_ruling": chain[0]["first_ruling"],
            "chain": [{k: each.get(k) for k in ("patch", "file", "ruling")} for each in chain],
            "redraws": len(chain),
            "line": (
                f"Code redrew only the product's square {len(chain)} times, each time from the "
                "last picture with the check's own words, "
                + ("until the check passed it" if not is_product_flag(ruling) else "and stopped")
                + f"; last check on the product: {last.get('says', '')}"
            ),
        }
    return key, ruling, record


def _repair_once(
    job: Job,
    key: str,
    ruling: dict[str, Any],
    *,
    recheck: Callable[[str], dict[str, Any]],
    colour: str = "",
    asked: str | None = None,
    wrong: str = "",
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """The kept picture key, its kept ruling, and the repair's record (None when nothing was
    flagged on the product). Never raises: a failed repair keeps the first picture. `asked`
    (the agent's words, round 3) redraws without a flag."""
    if asked is None and not wrong and not is_product_flag(ruling):
        return key, ruling, None
    started = time.monotonic()
    name = f"product-repair/{job.pk}/{uuid.uuid4().hex[:12]}"
    record: dict[str, Any] = {"first_file": key, "first_ruling": ruling, "tries": 0}
    try:
        chosen = as_the_product.chosen(job, job.product_photos, colour=colour)
        photos = [as_the_product.sent_as(job, item) for item in chosen.photos[:MOST_PHOTOS]]
        if not photos:
            photos = [
                as_the_product.sent_as(job, item)
                for item in as_the_product.real_photos(job)[:MOST_PHOTOS]
            ]
        if not photos:
            raise _Skip("no real photo of the product")
        references = [photo.file for photo in photos]
        record["photos"] = [photo.number for photo in photos]
        guided = zoomed_guide.safe_guides(job)
        if guided:
            # Round 3: the enlarged real main part in place of the small true crop.
            references = [guide.file for guide in guided]
            record["guides"] = references
        box = find(job, key, references, "first")
        if box is None:
            raise _Skip("the product was not found in the picture")
        record["box"] = box.model_dump()
        picture = _open(key)
        look = product_look.drawing_line(job)
        made = None
        for times in (1.0, WIDER):
            left, top, side = _square(picture.size, box, times)
            patch = picture.crop((left, top, left + side, top + side)).resize(
                (PATCH_SIDE, PATCH_SIDE), PIL.Image.Resampling.LANCZOS
            )
            patch_key = _save(patch, f"{name}-patch-{times:g}.png")
            share = (box.bottom - box.top) * picture.size[1] / side
            width_share = (box.right - box.left) * picture.size[0] / side
            record.update(cut={"left": left, "top": top, "side": side}, patch=patch_key)
            record["share_before"] = round(share, 4)
            try:
                record["tries"] += 1
                made = edit_picture(
                    job=job,
                    purpose=PURPOSE,
                    prompt=_prompt(
                        len(references),
                        share,
                        size_first=False,
                        look=look,
                        guided=bool(guided),
                        words=asked or "",
                        wrong=wrong,
                    ),
                    pictures=[patch_key, *references],
                    size=f"{PATCH_SIDE}x{PATCH_SIDE}",
                    details={"cut": record["cut"], "times": times},
                )
                break
            except BlockedBySafetyFilter:
                record.setdefault("refused", []).append(times)
        if made is None:
            raise _Skip("the safety filter refused the patch twice")
        tries = [made]

        def off(found: product_look.Box | None) -> float | None:
            """How far the redrawn main part's height or width is from the cut's (round 3:
            width too, as a thin redraw passed a height-only guard)."""
            if found is None:
                return None
            return max(
                abs((found.bottom - found.top) / share - 1),
                abs((found.right - found.left) / width_share - 1),
            )

        after = find(job, made, references, "after")
        shares = [((after.bottom - after.top) if after else None)]
        offs = [off(after)]
        if offs[0] is not None and offs[0] > SIZE_SLACK:
            record["tries"] += 1
            again = edit_picture(
                job=job,
                purpose=PURPOSE,
                prompt=_prompt(
                    len(references),
                    share,
                    size_first=True,
                    look=look,
                    guided=bool(guided),
                    words=asked or "",
                    wrong=wrong,
                ),
                pictures=[patch_key, *references],
                size=f"{PATCH_SIDE}x{PATCH_SIDE}",
                details={"cut": record["cut"], "size_retry": True},
            )
            again_box = find(job, again, references, "after size retry")
            tries.append(again)
            shares.append((again_box.bottom - again_box.top) if again_box else None)
            offs.append(off(again_box))
        ranks = [10.0 if o is None else o for o in offs]
        best = min(range(len(tries)), key=lambda i: ranks[i])
        record["size_off"] = [round(o, 3) if o is not None else None for o in offs]
        record.update(
            redrawn=tries,
            shares_after=[round(s, 4) if s is not None else None for s in shares],
            kept_try=best,
        )
        redrawn = _open(tries[best]).resize((side, side), PIL.Image.Resampling.LANCZOS)
        pasted = picture.copy()
        pasted.paste(redrawn, (left, top), _mask(side))
        new_key = _save(pasted, f"{name}-repaired.png")
        new_ruling = recheck(new_key)
        record.update(
            file=new_key,
            ruling=new_ruling,
            seconds=round(time.monotonic() - started, 1),
            line=(
                "Code redrew only the product's square, enlarged, as asked; the check above is "
                "on the redrawn picture."
                if asked is not None
                else "Code redrew the product once, enlarged, after the picture check flagged it "
                f"(first check: {ruling['answers']['product_same']['says']}); the check above "
                "is on the redrawn picture."
            ),
        )
        return new_key, new_ruling, record
    except Exception as error:
        why = str(error) or type(error).__name__
        logger.warning("Job %s: product repair skipped: %s", job.pk, why)
        record.update(skipped=why, seconds=round(time.monotonic() - started, 1))
        notices.post_notice(
            job,
            notices.PRODUCT_REPAIR_SKIPPED,
            f"A picture flagged on the product was kept as drawn: the product redraw was "
            f"skipped ({why}).",
            Message.Level.PROBLEM,
        )
        return key, ruling, record


class _Skip(Exception):
    pass
