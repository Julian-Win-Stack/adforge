"""Polish a real photo kept as the shot that looks like a phone snap (spec #1806 Piece 20).

A real picture that failed the on-screen check (jobs.on_screen_check) and is kept as the shot
gets ONE picture-model edit before filming, sent with the product's real photos so the model
takes the design from them. A photo whose product is too small to carry its own design is
not kept as the shot: polished, the model would make the product up (Julian's headphones
test, Dec 18 2026: another brand's name at 127 and 63 pixels without the product's photos).
"""

import logging

import PIL.Image

from chat.models import Message

from . import as_the_product, notices, on_screen_check, photo_quality, product_look
from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .library import LibraryEntry
from .models import Job

logger = logging.getLogger(__name__)

# Claude's number from the headphones sheet (Dec 18 2026); Julian may move it.
POLISH_MIN_PRODUCT_PIXELS = 60
PURPOSE = "polish_real_photo"
MOST_PRODUCT_PHOTOS = 3
SEARCHING = "the shop's real product in one of the shop's own photos"

KEPT_LINE = "Kept as the shot, code polishes it before filming."
TOO_FEW_LINE = (
    "The product is only {pixels} real pixels across in it, too few to polish: it can start a "
    "drawing, it can't be kept as the shot."
)
TOO_SMALL_LINE = (
    "The product can't be made out in it, too small to polish: it can start a drawing, it "
    "can't be kept as the shot."
)
NOT_MADE = "The polish could not be made, so the photo is as photographed."
POLISHED = (
    "Code polished this picture with the picture model, because library picture {number} "
    "failed the on-screen check ({reason}). The product is now a close copy: compare it with "
    "library picture {number}. use_shop_photo again polishes it again from the photo."
)
SCENE_POLISHED = (
    "Scene {scene}'s picture was polished from library picture {number}: the product is a "
    "close copy, compare it with picture {number}."
)
REFUSED = (
    "Nothing was drawn or charged. Library picture {number} failed the on-screen check "
    "({reason}) and its product is only {pixels} real pixels across, too few for the polish "
    "to keep it exact. It can start a drawing (photo_this_way with draw_product_shots).{other}"
)

REFUSED_TOO_SMALL = (
    "Nothing was drawn or charged. Library picture {number} failed the on-screen check "
    "({reason}) and its product can't be made out in it, too small for the polish to keep it "
    "exact. It can start a drawing (photo_this_way with draw_product_shots).{other}"
)

REQUEST = (
    "Edit image 1, a shop's real photo that is one shot of a video ad. Make it look like a "
    "professionally shot ad photo: soft clean light, natural colour, a tidy uncluttered place, "
    "sharp focus on the product and the people, gentle depth behind them. Keep the product "
    "({product}) exactly as in image 1: the same shape, size, place, angle, colours, lettering "
    "and every part. Keep each person's face, pose, place, size, hair and clothes. Keep the "
    "camera framing. Add no text. One complete, sharp vertical photo."
)
REQUEST_GUIDES = (
    "{images} real {photos} of the same product. Take from {them} only the design: the shape, "
    "the parts and the lettering, wherever image 1 is too small or blurry to show them. Do not "
    "take {their} light, background, water drops or packaging. Invent no part and no lettering "
    "{they} {do} not show."
)


def failed(item: LibraryEntry) -> bool:
    return item.on_screen == on_screen_check.FAILS


def reason(item: LibraryEntry) -> str:
    return item.on_screen_note.strip().rstrip(".")


def product_photos(job: Job, item: LibraryEntry) -> list[LibraryEntry]:
    """The product's real photos a drawing gets, without `item` itself, at most three."""
    chosen = as_the_product.chosen(job, job.product_photos, leave_out={item.number}).photos
    if not chosen:
        chosen = [
            each
            for each in as_the_product.real_photos(job)
            if each.number != item.number and not as_the_product.has_face(job, each)
        ]
    return chosen[:MOST_PRODUCT_PHOTOS]


def product_pixels(job: Job, item: LibraryEntry) -> float | None:
    """Real pixels across the product's main part in `item` (the box's longer side, counted
    in the photo's real detail), or None when it was not measured. Paid once per photo: the
    finder's answer is kept (pay_once). Only for photos that failed the on-screen check."""
    if not failed(item):
        return None
    from agents.pause import StoppedByPause
    from agents.scene_agent import product_redraw

    measured = photo_quality.measure_file(job, item.file)
    if measured is None:
        return None
    references = [as_the_product.sent_as(job, each).file for each in product_photos(job, item)] or [
        item.file
    ]
    try:
        box = product_redraw.find(job, item.file, references, SEARCHING)
    except StoppedByPause:
        raise
    except Exception as error:
        logger.warning("Product not measured in library picture %s: %s", item.number, error)
        return None
    if box is None:
        # The finder answered and the product isn't there: it can't be made out (0 pixels).
        return 0.0
    return pixels_across(box, measured)


def pixels_across(box: product_look.Box, measured: photo_quality.PhotoMeasure) -> float:
    """The box's longer side in the photo's real detail (measured size over enlargement)."""
    across = max(
        (box.right - box.left) * measured.measured_width,
        (box.bottom - box.top) * measured.measured_height,
    )
    return across / measured.enlargement


def too_few(job: Job, item: LibraryEntry) -> float | None:
    """The measured pixels when `item` failed the on-screen check and its product is under
    the polish line; else None (passed, over the line, or not measured)."""
    pixels = product_pixels(job, item)
    if pixels is not None and pixels < POLISH_MIN_PRODUCT_PIXELS:
        return pixels
    return None


def list_line(job: Job, item: LibraryEntry) -> str:
    """The words after the on-screen reason on the photo's list line."""
    if not failed(item):
        return ""
    pixels = too_few(job, item)
    if pixels is not None:
        return TOO_FEW_LINE.format(pixels=round(pixels)) if pixels else TOO_SMALL_LINE
    return KEPT_LINE


def not_kept_why(item: LibraryEntry, pixels: float) -> str:
    """Why a photo under the polish line can't be kept as the shot."""
    if not pixels:
        return (
            f"it failed the on-screen check ({reason(item)}) and its product can't be made out "
            "in it, too small to polish"
        )
    return (
        f"it failed the on-screen check ({reason(item)}) and its product is only "
        f"{round(pixels)} real pixels across, too few to polish"
    )


def refusal(item: LibraryEntry, pixels: float, other: str) -> str:
    words = REFUSED.format if pixels else REFUSED_TOO_SMALL.format
    return words(number=item.number, reason=reason(item), pixels=round(pixels), other=other)


def request(product: str, guides: int) -> str:
    """The polish request for a picture sent with `guides` real photos of the product."""
    prompt = REQUEST.format(product=product)
    if guides:
        several = guides > 1
        prompt += "\n" + REQUEST_GUIDES.format(
            images=f"Images 2 to {guides + 1} are" if several else "Image 2 is a",
            photos="photos" if several else "photo",
            them="them" if several else "it",
            their="their" if several else "its",
            they="they" if several else "it",
            do="do" if several else "does",
        )
    return prompt


def polish(job: Job, fitted: str, item: LibraryEntry, scene: int) -> tuple[str, str]:
    """ONE picture-model edit of the fitted picture `fitted`. Returns the picture to use and
    the line the Producer reads. Never raises but on a pause: a refusal or an error keeps
    the fitted picture and says so."""
    from agents.pause import StoppedByPause
    from gateway.gateway import edit_picture

    from .real_photo import PixelsNotPasted, opened_or_raise, save_picture

    guides = [as_the_product.sent_as(job, each).file for each in product_photos(job, item)]
    prompt = request(job.product.product_name or "the product", len(guides))
    try:
        key = edit_picture(
            job=job,
            purpose=PURPOSE,
            prompt=prompt,
            pictures=[fitted, *guides],
            keep_shape=True,
            details={"polished_from": item.number, "scene": scene},
        )
        drawn = opened_or_raise(key, PixelsNotPasted, "the polished picture").convert("RGB")
        if drawn.size != (FRAME_WIDTH, FRAME_HEIGHT):
            drawn = drawn.resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
        file = save_picture(drawn, "polished.png")
    except StoppedByPause:
        raise
    except Exception:  # a safety-filter refusal or any error: the photo stays as it is
        logger.exception("Polish of library picture %s failed", item.number)
        notices.post_notice(
            job,
            notices.POLISH_NOT_MADE,
            f"Scene {scene}: library picture {item.number} was not polished, so it is as "
            "photographed.",
            Message.Level.PROBLEM,
            scene=scene,
        )
        return fitted, NOT_MADE
    notices.post_notice(
        job,
        notices.PHOTO_POLISHED,
        f"Scene {scene}: library picture {item.number}, which failed the on-screen check "
        f"({reason(item)}), was polished.",
        Message.Level.INFO,
        scene=scene,
    )
    return file, POLISHED.format(number=item.number, reason=reason(item))
