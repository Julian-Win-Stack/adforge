"""Try one whole-product zoom after a shot is drawn from its real photo."""

import logging
from dataclasses import dataclass
from typing import Any

from django.conf import settings

from chat.models import Message
from gateway import catalog
from gateway.gateway import running_tool
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import notices, product_guides
from jobs.models import Job

from . import part_fix, part_fix_zoom, product_redraw

logger = logging.getLogger(__name__)

ZOOM_PURPOSE = "zoom_small_product"
PUT_BACK_PURPOSE = "zoom_small_put_back"
PICTURE_PURPOSES = (ZOOM_PURPOSE, PUT_BACK_PURPOSE)

SMALL_WORDS = (
    "Picture 1 is a close-up cut from a larger photo. Picture 2 is a real photo of "
    "the product, seen from the same side.\n"
    "Redraw the product in picture 1 so it is exactly the product of picture 2: every part, "
    "mark, zip, strip and piece of lettering, each at its own place on the product, with the "
    "same shape and proportions. Draw no part, mark or word that picture 2 does not show.\n"
    "Keep the product where it is in picture 1, at the same size, worn or held or standing "
    "the same way, in the same pose. Copy only the product from picture 2, not the people, "
    "loose items or room around it.\n"
    "Everything else in picture 1 stays exactly as it is."
)


@dataclass(frozen=True)
class ZoomResult:
    file: str
    record: dict[str, Any]


def redraw(job: Job, key: str, photo: str, *, scene: int) -> ZoomResult:
    """Return the original unless a zoom result has a product the same size."""
    from agents.pause import StoppedByPause

    record: dict[str, Any] = {
        "ran": False,
        "kept": False,
        "first_file": key,
        "photo": photo,
        "product_width_px": None,
        "size_off": None,
        "reason": "disabled",
    }
    if not settings.ZOOM_SMALL_AFTER_DRAW:
        return ZoomResult(key, record)

    try:
        before = product_redraw.find(job, key, [photo], product_redraw.DRAWN, whole=True)
        if before is None:
            record["reason"] = "not_found"
            return ZoomResult(key, record)
        picture = product_guides.open_picture(key)
        cut, reason = part_fix_zoom.cut_for(picture.size, before)
        record.update(product_width_px=round((before.right - before.left) * picture.width))
        if cut is None:
            if reason == "no_square":
                return _dropped(job, key, scene, record, reason)
            record["reason"] = reason
            return ZoomResult(key, record)

        requested_size = catalog.nearest_standard_edit_size(*picture.size)
        record.update(ran=True, requested_size=requested_size)
        receipts = _zoom_receipts()
        if receipts:
            made = _resume(receipts, record)
            if not made:
                return _dropped(job, key, scene, record, "interrupted")
        else:
            sources = part_fix_zoom.prepare(picture, cut)
            made = part_fix_zoom.draw_pair(
                job,
                sources,
                photo=photo,
                prompts=(SMALL_WORDS, part_fix_zoom.PUT_BACK_WORDS),
                purposes=PICTURE_PURPOSES,
                picture_size=requested_size,
                scene=scene,
                record=record,
            )
        record["made"] = made
        after = product_redraw.find(job, made, [photo], product_redraw.REDRAWN, whole=True)
        off = product_redraw._off(after, before.bottom - before.top, before.right - before.left)
        record["size_off"] = off
        if off is None:
            return _dropped(job, key, scene, record, "size_unmeasured")
        if part_fix._outside_slack(off):
            return _dropped(job, key, scene, record, "size", f"{off:.0%} size change")
        kept, output_size = part_fix._own_size(made, picture.size)
        original_size = f"{picture.width}x{picture.height}"
        if output_size != original_size:
            notices.post_notice(
                job,
                notices.PART_FIX_IMAGE_RESCALED,
                f"Small-product zoom resized the {output_size} edit to {original_size}.",
                Message.Level.INFO,
                scene=scene,
            )
        notices.post_notice(
            job,
            notices.SMALL_PRODUCT_ZOOMED,
            f"Redrew the small product ({record['product_width_px']} px wide) before its check.",
            Message.Level.INFO,
            scene=scene,
        )
        record.update(kept=True, reason="", file=kept, output_size=output_size)
        return ZoomResult(kept, record)
    except StoppedByPause:
        raise
    except BlockedBySafetyFilter as error:
        return _dropped(job, key, scene, record, "refused", str(error))
    except Exception as error:
        logger.warning("Job %s: small-product zoom failed: %s", job.pk, error)
        return _dropped(job, key, scene, record, "failed", f"{type(error).__name__}: {error}")


def _zoom_receipts() -> list[ModelCall]:
    call = running_tool()
    if call is None:
        return []
    return list(call.model_calls.filter(purpose__in=PICTURE_PURPOSES).order_by("pk"))


def _resume(receipts: list[ModelCall], record: dict[str, Any]) -> str:
    """Recover a completed put-back, or retain the first edit after an uncertain paid call."""
    steps: dict[str, Any] = {}
    record["steps"] = steps
    final = ""
    for receipt in receipts:
        step = steps.setdefault(receipt.purpose, {"drawn_on": None, "refused": []})
        route = "azure" if receipt.provider == "azure" else "openai"
        if receipt.outcome == ModelCall.Outcome.SUCCEEDED and isinstance(receipt.output, dict):
            file = receipt.output.get("file")
            if isinstance(file, str) and file:
                step.update(drawn_on=route, file=file)
                if receipt.purpose == PUT_BACK_PURPOSE:
                    final = file
        elif receipt.error.startswith("BlockedBySafetyFilter:"):
            step["refused"].append({"route": route})
    return final


def _dropped(
    job: Job,
    key: str,
    scene: int,
    record: dict[str, Any],
    reason: str,
    detail: str = "",
) -> ZoomResult:
    record["reason"] = reason
    if detail:
        record["detail"] = detail
    notices.post_notice(
        job,
        notices.SMALL_PRODUCT_ZOOM_DROPPED,
        f"Small-product zoom kept the original drawing ({detail or reason}).",
        Message.Level.INFO,
        scene=scene,
    )
    return ZoomResult(key, record)
