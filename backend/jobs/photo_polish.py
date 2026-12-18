"""Polish a real photo kept as the shot that looks like a phone snap (spec #1806 Piece 20).

A real picture that failed the on-screen check (jobs.on_screen_check) and is kept as the shot
gets ONE picture-model edit before filming, sent with the product's real photos so the model
takes the design from them. A photo whose product is too small to carry its own design is
not kept as the shot: polished, the model would make the product up (Julian's headphones
test, Dec 18 2026: another brand's name at 127 and 63 pixels without the product's photos).
"""

import logging

import PIL.Image
from pydantic import BaseModel, Field

from chat.models import Message
from gateway.types import Handoff, Image

from . import as_the_product, notices, on_screen_check, photo_quality, product_look
from .assembly import FRAME_HEIGHT, FRAME_WIDTH
from .library import LibraryEntry
from .models import Job

logger = logging.getLogger(__name__)

# Julian, Dec 18 2026: a surf frame at about 200 px "is just being too blurry. It cannot be used."
POLISH_MIN_PRODUCT_PIXELS = 250
PURPOSE = "polish_real_photo"
MOST_PRODUCT_PHOTOS = 3
# Piece 21: the polish gets product photos of the shot's own side.
SIDE_PURPOSE = "pick_same_side"
MOST_SIDE_CANDIDATES = 12
MOST_SAME_SIDE = 4
MOST_SENT = 6
SIDE_INSTRUCTIONS = (
    "The first picture is the shot: one shot of a video ad showing the product. The others "
    "are real photos of the same product, each named by its number. Which of these photos "
    "show the same side of the product as the shot shows (the same face of it turned to the "
    "camera, whatever the angle or distance)? List their numbers, best first. List none if "
    "none does."
)
NO_SIDE_TOLD = (
    "No clear photo shows this side of the product, so the polish had only the photo itself "
    "for that side."
)
SAME_SIDE_SENTENCE = (
    "{images} the same side of the product as image 1: take that side's parts and lettering "
    "from {them}.{others}"
)
OTHERS_SENTENCE = (
    " The others show other sides: copy nothing from them onto the side image 1 shows."
)
NO_SIDE_SENTENCE = (
    "None of these photos shows the side of the product that image 1 shows. Keep that side as "
    "image 1 shows it: copy no part and no lettering onto it from the other sides."
)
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


def request(product: str, guides: int, same_side: int | None = None) -> str:
    """The polish request for a picture sent with `guides` real photos of the product, the
    first `same_side` of them showing the shot's side (None: the sides were not looked at)."""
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
        if same_side:
            images = f"Images 2 to {same_side + 1} show" if same_side > 1 else "Image 2 shows"
            prompt += "\n" + SAME_SIDE_SENTENCE.format(
                images=images,
                them="them" if same_side > 1 else "it",
                others=OTHERS_SENTENCE if guides > same_side else "",
            )
        elif same_side == 0:
            prompt += "\n" + NO_SIDE_SENTENCE
    return prompt


class _SideHandoff(Handoff):
    shot: str
    numbers: list[int]


class SameSide(BaseModel):
    numbers: list[int] = Field(description="The photos showing the shot's side, best first.")


def side_candidates(job: Job, item: LibraryEntry) -> list[LibraryEntry]:
    """The clear real pictures of the ad's product and option, clearest first, never the
    shot's own picture: page and owner photos and frames of the shop's videos."""
    from .real_pictures import real_pictures, real_width

    found = [each for each in real_pictures(job) if each.number != item.number]
    widths = {each.number: real_width(job, each) or 0.0 for each in found}
    found.sort(key=lambda each: -widths[each.number])
    return found[:MOST_SIDE_CANDIDATES]


def same_side_numbers(job: Job | None, shot: str, candidates: list[tuple[int, str]]) -> list[int]:
    """One vision call: which candidates (number, file) show the shot's side, best first.
    Raises on a failed call."""
    from gateway.gateway import call_model

    answer = call_model(
        job=job,
        purpose=SIDE_PURPOSE,
        instructions=SIDE_INSTRUCTIONS,
        handoff=_SideHandoff(shot=shot, numbers=[number for number, _ in candidates]),
        output=SameSide,
        pay_once=True,
        images=[
            Image("The shot", shot),
            *(Image(f"Photo {number}", file) for number, file in candidates),
        ],
    )
    known = {number for number, _ in candidates}
    return [number for number in dict.fromkeys(answer.numbers) if number in known]


def guides_for(
    job: Job, fitted: str, item: LibraryEntry, scene: int
) -> tuple[list[str], int | None]:
    """The product photos sent with the polish, and how many of them come first as the shot's
    side (None when the sides could not be looked at: Piece 20's choice is sent)."""
    from agents.pause import StoppedByPause

    candidates = side_candidates(job, item)
    if candidates:
        files = {each.number: as_the_product.sent_as(job, each).file for each in candidates}
        try:
            same = same_side_numbers(job, fitted, list(files.items()))
        except StoppedByPause:
            raise
        except Exception as error:
            logger.warning("Sides not looked at for library picture %s: %s", item.number, error)
            notices.post_notice(
                job,
                notices.POLISH_SIDE_NOT_LOOKED,
                f"Scene {scene}: the sides of the product photos weren't looked at for the "
                f"polish of library picture {item.number} ({error}), so the usual product "
                "photos went.",
                Message.Level.PROBLEM,
                scene=scene,
            )
        else:
            first = same[:MOST_SAME_SIDE]
            rest = [n for n in files if n not in first]
            order = (first + rest)[:MOST_SENT]
            return [files[n] for n in order], len(first)
    return [as_the_product.sent_as(job, each).file for each in product_photos(job, item)], None


def polish(job: Job, fitted: str, item: LibraryEntry, scene: int) -> tuple[str, str]:
    """ONE picture-model edit of the fitted picture `fitted`. Returns the picture to use and
    the line the Producer reads. Never raises but on a pause: a refusal or an error keeps
    the fitted picture and says so."""
    from agents.pause import StoppedByPause
    from gateway.gateway import edit_picture

    from .real_photo import PixelsNotPasted, opened_or_raise, save_picture

    guides, same_side = guides_for(job, fitted, item, scene)
    prompt = request(job.product.product_name or "the product", len(guides), same_side)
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
    told = POLISHED.format(number=item.number, reason=reason(item))
    if same_side == 0:
        told += " " + NO_SIDE_TOLD
    return file, told
