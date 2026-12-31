"""Try one whole-product zoom after a shot is drawn from its real photo."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from django.conf import settings
from django.db import transaction

from chat.models import Message
from gateway import catalog
from gateway.gateway import before_paying, edit_picture, running_tool, unfinished_on_azure
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import joined_pages, notices, product_guides, product_look
from jobs.models import Job

from . import part_fix, part_fix_zoom, product_redraw

logger = logging.getLogger(__name__)

ZOOM_PURPOSE = "zoom_small_product"
PUT_BACK_PURPOSE = "zoom_small_put_back"
PICTURE_PURPOSES = (ZOOM_PURPOSE, PUT_BACK_PURPOSE)
CHECKPOINT = "small_zoom"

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


def redraw(
    job: Job, key: str, photo: str, *, scene: int, alone: joined_pages.Alone | None = None
) -> ZoomResult:
    """Return the original unless a zoom result has a product the same size. `alone` is the
    one piece of a joined product to redraw, which `photo` shows."""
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
    piece = alone.name if alone is not None else ""
    prompts = (SMALL_WORDS, part_fix_zoom.PUT_BACK_WORDS)
    edit: Callable[..., str] = edit_picture
    if alone is not None:
        record["piece"] = piece
        prompts = (alone.edit(prompts[0]), alone.said(prompts[1]))
        # Each piece's receipts carry its name, so a restart finds its own.
        edit = partial(edit_picture, details={"piece": piece})
    if not settings.ZOOM_SMALL_AFTER_DRAW:
        return ZoomResult(key, record)

    receipts = _zoom_receipts(piece)
    last = receipts[-1] if receipts else _finder_receipt(key, piece)
    if last is not None and (saved := _saved_result(last)) is not None:
        return saved

    try:
        before_paying(product_look.BOX_PURPOSE)
        before = product_redraw.find(
            job, key, [photo], product_redraw.DRAWN, whole=True, piece=piece
        )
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
        while receipts and unfinished_on_azure(receipts[-1]):
            receipts.pop()
        if receipts:
            crop, made, reason = _resume(receipts, record)
            if reason:
                return _dropped(job, key, scene, record, reason)
            if not made:
                made = part_fix_zoom.put_back(
                    job,
                    part_fix_zoom.outlined_picture(picture, cut),
                    crop,
                    purpose=PUT_BACK_PURPOSE,
                    prompt=prompts[1],
                    size=requested_size,
                    scene=scene,
                    steps=record["steps"],
                    edit=edit,
                )
        else:
            sources = part_fix_zoom.prepare(picture, cut)
            made = part_fix_zoom.draw_pair(
                job,
                sources,
                photo=photo,
                prompts=prompts,
                purposes=PICTURE_PURPOSES,
                picture_size=requested_size,
                scene=scene,
                record=record,
                edit=edit,
            )
        record["made"] = made
        before_paying(product_look.BOX_PURPOSE)
        after = product_redraw.find(
            job, made, [photo], product_redraw.REDRAWN, whole=True, piece=piece
        )
        off = product_redraw._off(after, before.bottom - before.top, before.right - before.left)
        record["size_off"] = off
        if off is None:
            return _dropped(job, key, scene, record, "size_unmeasured")
        if part_fix._outside_slack(off):
            return _dropped(job, key, scene, record, "size", f"{off:.0%} size change")
        kept, output_size = part_fix._own_size(made, picture.size)
        original_size = f"{picture.width}x{picture.height}"
        record.update(kept=True, reason="", file=kept, output_size=output_size)
        return _finish(job, scene, ZoomResult(kept, record), original_size=original_size)
    except StoppedByPause:
        raise
    except BlockedBySafetyFilter as error:
        return _dropped(job, key, scene, record, "refused", str(error))
    except Exception as error:
        logger.warning("Job %s: small-product zoom failed: %s", job.pk, error)
        return _dropped(job, key, scene, record, "failed", f"{type(error).__name__}: {error}")


def _zoom_receipts(piece: str) -> list[ModelCall]:
    call = running_tool()
    if call is None:
        return []
    receipts = call.model_calls.filter(purpose__in=PICTURE_PURPOSES)
    if piece:
        receipts = receipts.filter(handoff__details__piece=piece)
    return list(receipts.order_by("pk"))


def _finder_receipt(key: str, piece: str) -> ModelCall | None:
    call = running_tool()
    if call is None:
        return None
    return (
        call.model_calls.filter(
            purpose=product_look.BOX_PURPOSE,
            handoff__picture=key,
            handoff__whole=True,
            handoff__searching=product_redraw.DRAWN,
            **({"handoff__product_to_find": piece} if piece else {}),
        )
        .order_by("-pk")
        .first()
    )


def _resume(receipts: list[ModelCall], record: dict[str, Any]) -> tuple[str, str, str]:
    """Recover the paid crop or result, or retain the reason an existing send stopped."""
    steps: dict[str, Any] = {}
    record["steps"] = steps
    crop = ""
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
                else:
                    crop = file
        elif receipt.error.startswith("BlockedBySafetyFilter:"):
            step["refused"].append({"route": route})
    last = receipts[-1]
    if final or (crop and last.purpose == ZOOM_PURPOSE):
        return crop, final, ""
    reason = "interrupted"
    if last.outcome == ModelCall.Outcome.FAILED:
        reason = "refused" if last.error.startswith("BlockedBySafetyFilter:") else "failed"
        record["detail"] = last.error
    return crop, final, reason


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
    return _finish(job, scene, ZoomResult(key, record))


def _saved_result(receipt: ModelCall) -> ZoomResult | None:
    output = receipt.output
    if isinstance(output, dict) and isinstance(saved := output.get(CHECKPOINT), dict):
        return ZoomResult(saved["file"], saved["record"])
    return None


def _finish(
    job: Job, scene: int, result: ZoomResult, *, original_size: str | None = None
) -> ZoomResult:
    """Commit the final file and its notice together before a downstream paid check can run."""
    record = result.record
    piece = record.get("piece", "")
    receipts = _zoom_receipts(piece)
    last = receipts[-1] if receipts else _finder_receipt(record["first_file"], piece)
    with transaction.atomic():
        receipt = None
        if last is not None:
            receipt = ModelCall.objects.select_for_update().get(pk=last.pk)
            if saved := _saved_result(receipt):
                return saved
        if record["kept"]:
            output_size = record["output_size"]
            if output_size != original_size:
                notices.post_notice(
                    job,
                    notices.PART_FIX_IMAGE_RESCALED,
                    f"Small-product zoom resized the {output_size} edit to {original_size}.",
                    Message.Level.INFO,
                    scene=scene,
                )
            kind = notices.SMALL_PRODUCT_ZOOMED
            text = (
                f"Redrew the small {piece or 'product'} ({record['product_width_px']} px wide) "
                "before its check."
            )
        else:
            kind = notices.SMALL_PRODUCT_ZOOM_DROPPED
            why = record.get("detail") or record["reason"]
            of = f" of the {piece}" if piece else ""
            text = f"Small-product zoom{of} kept the original drawing ({why})."
        notices.post_notice(job, kind, text, Message.Level.INFO, scene=scene)
        if receipt is not None:
            output = receipt.output if isinstance(receipt.output, dict) else {}
            receipt.output = {**output, CHECKPOINT: {"file": result.file, "record": record}}
            receipt.save(update_fields=["output"])
    return result
