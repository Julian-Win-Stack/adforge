"""The shop's photos the Producer reads with the owner's Ideas-card answer."""

import logging
from collections.abc import Sequence

from django.db.models import QuerySet

from chat.models import Message, Session

from . import library_items, photo_pieces, plan_form
from .library import LibraryEntry
from .models import Job, PlanCard

logger = logging.getLogger(__name__)

SPLIT_WAIT_SECONDS = 120
_NO_PHOTOS = "-"
_INTRO = (
    "Every shop photo below can hold the shop's real product in a shot "
    "(use_shop_photo with real_product_in_scene; code cuts the product out of it when the "
    "picture is made). Before writing the shots: a shot that shows the product holds the "
    "shop's real product when it sees the product the way one of these photos shows it. "
    f"{plan_form.SHOTS_FROM_PHOTOS} "
    "A photo of several separate things of the product lists them as its pieces, by "
    "letter: use_shop_photo pastes every piece together as photographed, or only those "
    "named in photo_pieces; the photo's props never come along."
)
_NOT_READ = "Its pieces are not read yet: use_shop_photo's answer names them."


def pending_cards(session: Session) -> QuerySet[PlanCard]:
    """Answered cards whose photo lists still need building before gathering the chat."""
    answers = session.messages.filter(
        role=Message.Role.USER, answers_plan_card__isnull=False
    ).values("answers_plan_card_id")
    return session.plan_cards.filter(pk__in=answers, answer__isnull=False, photo_list="")


def for_card(card: PlanCard) -> str:
    """Freeze the first kept list, including an empty one, for every later turn."""
    if not card.photo_list:
        first_ad = Job.objects.filter(session_id=card.session_id).order_by("number").first()
        text = _table(first_ad) if first_ad is not None else ""
        kept = text or _NO_PHOTOS
        if PlanCard.objects.filter(pk=card.pk, photo_list="").update(photo_list=kept):
            card.photo_list = kept
        else:
            card.refresh_from_db(fields=["photo_list"])
    return "" if card.photo_list == _NO_PHOTOS else card.photo_list


def _table(job: Job) -> str:
    photos = [
        item for item in library_items.originals(job) if library_items.is_original_shop_photo(item)
    ]
    if not photos:
        return ""
    _split_the_rest(job, photos)
    return "\n".join([_INTRO, *(_line(item) for item in photos)])


def _split_the_rest(
    job: Job, photos: Sequence[LibraryEntry], *, wait_seconds: float = SPLIT_WAIT_SECONDS
) -> None:
    try:
        if photo_pieces.can_split():
            photo_pieces.split_each(job, photos, wait_seconds=wait_seconds)
    except Exception:
        logger.warning("Job %s: photos not split before the photo list", job.pk, exc_info=True)


def _line(photo: LibraryEntry) -> str:
    line = f"Library photo {photo.number}: usable; shows {photo.label.rstrip('.')}."
    try:
        pieces = photo_pieces.kept(photo.file)
    except Exception:
        logger.warning(
            "Library photo %s: could not read the kept split", photo.number, exc_info=True
        )
        pieces = None
    if pieces is None:
        return f"{line} {_NOT_READ}"
    return " ".join(filter(None, (line, photo_pieces.words(pieces), photo_pieces.covered(pieces))))
