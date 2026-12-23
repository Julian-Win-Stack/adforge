"""Repair one named part of a drawn product using a single real photo."""

import io
import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from PIL import Image

from adforge import file_store
from chat.models import Message
from gateway import catalog
from gateway.gateway import edit_picture
from gateway.types import BlockedBySafetyFilter
from jobs import joined_pages, notices, product_guides, product_look
from jobs.models import Job

from . import part_fix_zoom, product_redraw

logger = logging.getLogger(__name__)

WHOLE_PURPOSE = "fix_part_whole"
WHOLE = "whole"
SIZE_SENTENCE = "Keep the product at the same place, the same size and the same angle."
OTHER_PARTS = "Keep every other part of the product exactly as it is in picture 1."
WHOLE_WORDS = (
    "Picture 1 is a finished photo. Picture 2 is a real photo of the product, "
    "seen from the same side.\n"
    "Change only this part of the product in picture 1: {part}. Make it match picture 2.\n"
    f"{OTHER_PARTS} {SIZE_SENTENCE}\n"
    "Copy only the product from picture 2, not the people, loose items or room around it. "
    "Write no word or mark that picture 2 does not show.\n"
    "Everything else in picture 1 stays exactly as it is: the people and their faces, "
    "the room, the light, the framing."
)
# Library numbers are for the Producer. The picture model only sees images 1 and 2.
_PHOTO_NUMBER = re.compile(
    r"\s*\(?\b(?:(?:as in|in|from|like|see)\s+)?(?:the\s+)?"
    r"(?:library\s+)?(?:photos?|pictures?|images?|library(?:\s+items?)?)"
    r"\s*(?:#|no\.?\s*|numbers?\s+)?\d+"
    r"(?:\s*(?:,|and|or)\s*#?\d+)*\)?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PartFix:
    """The new file, if any, and the decision record for the caller."""

    key: str
    way: str
    photo: str
    reason: str
    record: dict[str, Any]


def short_part(part: str) -> str:
    """Keep the first clause and at most eight words after removing photo numbers."""
    without_numbers = re.sub(r"^[\s,;:.\-–—]+", "", _PHOTO_NUMBER.sub("", part))
    clause = re.split(r"[,;:.\n]", without_numbers, maxsplit=1)[0].strip()
    return " ".join(clause.split()[:8]) or part


def fix_part(
    job: Job,
    key: str,
    *,
    photo: str,
    part: str,
    what: str,
    photo_number: int | None = None,
    scene: int | None = None,
    edit: Callable[..., str] = edit_picture,
    alone: joined_pages.Alone | None = None,
) -> PartFix:
    """Fix the part from the supplied photo, retaining the closer edit if it runs twice. Of a
    joined product the part is on the `alone` piece, the one the photo shows."""
    from agents.loop import Refused
    from agents.pause import StoppedByPause

    piece = alone.name if alone is not None else ""
    calls: list[dict[str, Any]] = []
    record: dict[str, Any] = {
        "first_file": key,
        "way": WHOLE,
        "photo": {"file": photo, "number": photo_number},
        "part": part,
        "what": what,
        "size_before": None,
        "calls": calls,
        **({"piece": piece} if piece else {}),
    }
    try:
        before = product_redraw.find(
            job, key, [photo], product_redraw.DRAWN, whole=True, piece=piece
        )
        if before is None:
            record["reason"] = "not_found"
            notices.post_notice(
                job,
                notices.PART_FIX_NOT_FOUND,
                "Part fix skipped because the product was not found in the starting picture.",
                Message.Level.PROBLEM,
                scene=scene,
            )
            return PartFix("", WHOLE, photo, "not_found", record)
        picture = product_guides.open_picture(key)
        size = picture.size
        cut, way_reason = part_fix_zoom.cut_for(size, before)
        sources = part_fix_zoom.prepare(picture, cut) if cut is not None else None
    except Refused, StoppedByPause:
        raise
    except Exception as error:
        _failed(job, scene, error)
        record.update(reason="failed", error=str(error))
        return PartFix("", WHOLE, photo, "failed", record)

    height, width = before.bottom - before.top, before.right - before.left
    record["size_before"] = {"height": height, "width": width}
    original_size = f"{size[0]}x{size[1]}"
    requested_size = catalog.nearest_standard_edit_size(*size)
    record["original_size"] = original_size
    record["way_reason"] = way_reason
    if way_reason == "no_square":
        notices.post_notice(
            job,
            notices.PART_FIX_ZOOM_NO_SQUARE,
            "The whole product does not fit in a square inside the frame. Using the whole picture.",
            Message.Level.INFO,
            scene=scene,
        )
    name = short_part(part)
    prompt = WHOLE_WORDS.format(part=name)
    kept = ""
    kept_way = WHOLE
    best_off = None
    reason = ""
    for attempt in range(2):
        way = part_fix_zoom.ZOOM if sources is not None else WHOLE
        call: dict[str, Any] = {"size_first": bool(attempt), "way": way, "way_reason": way_reason}
        call["requested_size"] = requested_size
        calls.append(call)
        if attempt:
            prompt = f"{SIZE_SENTENCE}\n{prompt.replace(f' {SIZE_SENTENCE}', '', 1)}"
            notices.post_notice(
                job,
                notices.PART_FIX_SIZE_REDRAWN,
                "Part fix redrew the picture once more with the size instruction first.",
                Message.Level.INFO,
                scene=scene,
            )
        try:
            made = ""
            if sources is not None:
                try:
                    made = part_fix_zoom.draw(
                        job,
                        sources,
                        photo=photo,
                        part=name,
                        size_first=bool(attempt),
                        picture_size=requested_size,
                        scene=scene,
                        record=call,
                        edit=edit,
                        alone=alone,
                    )
                except part_fix_zoom.ZoomRefused:
                    sources, way, way_reason = None, WHOLE, "zoom_refused_on_both_services"
                    call.update(way=way, way_reason=way_reason)
                    notices.post_notice(
                        job,
                        notices.PART_FIX_ZOOM_TO_WHOLE,
                        "OpenAI and Azure could not make the zoom. Using the whole picture.",
                        Message.Level.INFO,
                        scene=scene,
                    )
            if not made:
                made = edit(
                    job=job,
                    purpose=WHOLE_PURPOSE,
                    prompt=prompt if alone is None else alone.edit(prompt),
                    pictures=[key, photo],
                    size=requested_size,
                    quality="high",
                    moderation="low",
                    retry_on_safety_filter=False,
                )
            made, output_size = _own_size(made, size)
            call["output_size"] = output_size
            if output_size != original_size:
                notices.post_notice(
                    job,
                    notices.PART_FIX_IMAGE_RESCALED,
                    f"Part fix requested {requested_size} and resized the {output_size} edit "
                    f"to the starting picture's {original_size}.",
                    Message.Level.INFO,
                    scene=scene,
                )
        except Refused, StoppedByPause:
            raise
        except BlockedBySafetyFilter as error:
            call["refused"] = "output" if error.of_what_was_made else "input"
            reason = "refused"
            notices.post_notice(
                job,
                notices.PART_FIX_REFUSED,
                f"The picture model's safety filter refused the part fix ({call['refused']}).",
                Message.Level.PROBLEM,
                scene=scene,
            )
            break
        except Exception as error:
            call["error"] = str(error)
            reason = "failed"
            _failed(job, scene, error)
            break

        found = _find_after(job, made, photo, scene, piece)
        off = product_redraw._off(found, height, width)
        call.update(file=made, size=_size_of(found), size_off=off)
        if not kept or (off is not None and best_off is not None and off < best_off):
            kept, best_off = made, off
            kept_way = way
            record["kept_try"] = attempt
            record.update(way=way, way_reason=way_reason)
        if off is None or not _outside_slack(off):
            break

    if best_off is not None and _outside_slack(best_off):
        notices.post_notice(
            job,
            notices.PART_FIX_SIZE_STILL_OFF,
            f"Part fix kept the closest edit. Its product size is still {best_off:.0%} off.",
            Message.Level.PROBLEM,
            scene=scene,
        )
    if kept:
        record["file"] = kept
    else:
        kept_way = way
        record.update(way=way, way_reason=way_reason, reason=reason)
    return PartFix(kept, kept_way, photo, "" if kept else reason, record)


def _outside_slack(off: float) -> bool:
    slack = product_redraw.SIZE_SLACK
    return off > slack and not math.isclose(off, slack)


def _size_of(box: product_look.Box | None) -> dict[str, float] | None:
    if box is None:
        return None
    return {"height": box.bottom - box.top, "width": box.right - box.left}


def _find_after(
    job: Job, key: str, photo: str, scene: int | None, piece: str
) -> product_look.Box | None:
    from agents.loop import Refused
    from agents.pause import StoppedByPause

    try:
        box = product_redraw.find(
            job, key, [photo], product_redraw.REDRAWN, whole=True, piece=piece
        )
        if box is not None:
            return box
        why = "the product was not found in the edited picture"
    except Refused, StoppedByPause:
        raise
    except Exception as error:
        why = f"the size check failed ({error})"
    notices.post_notice(
        job,
        notices.PART_FIX_SIZE_UNMEASURED,
        f"Part fix could not measure the new product size: {why}.",
        Message.Level.PROBLEM,
        scene=scene,
    )
    return None


def _own_size(key: str, size: tuple[int, int]) -> tuple[str, str]:
    picture = product_guides.open_picture(key)
    output_size = f"{picture.width}x{picture.height}"
    if picture.size == size:
        return key, output_size
    data = io.BytesIO()
    picture.resize(size, Image.Resampling.LANCZOS).save(data, format="PNG")
    payload = data.getvalue()
    name = f"part-fix-sized-{sha256(payload).hexdigest()}.png"
    if not file_store.exists(name):
        file_store.keep_as(name, payload)
    return name, output_size


def _failed(job: Job, scene: int | None, error: Exception) -> None:
    logger.warning("Job %s: part fix failed: %s", job.pk, error)
    notices.post_notice(
        job,
        notices.PART_FIX_FAILED,
        f"Part fix failed: {error}.",
        Message.Level.PROBLEM,
        scene=scene,
    )
