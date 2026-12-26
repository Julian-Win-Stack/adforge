"""Building a job's library (spec #210 point 1): what puts items into it, and its text list.

Items enter at the next library number (jobs.library.add_to_library) and keep it for the life
of the job:
- `add_kept_photos(job)`: every product photo the job keeps, in the order they were kept,
  that isn't in the library yet. Run after the page is read and whenever photos are added,
  so a photo added later joins at the next number. A page photo (off the page at its link, or
  a photo of the page pasted in the page panel) enters as the page's photo, with the picker's
  fields, or, when the picker gave it none, the labelling call's, said in a notice. A page
  photo flagged ProductPhoto.seen_small (since #1689 every page photo the picker keeps) is
  labelled again by the labelling call from its own file, its picker fields standing only
  when that fails. A photo
  the shop owner sent (use_photos) enters as theirs, labelled by the labelling call.
- `add_owner_photo(job, original, file, shows)`: one photo the shop owner sent, as `file`
  (the clean picture drawn from it, or the photo itself), labelled by the labelling call.
  None when the call fails, which is said in the chat: the caller goes on without an item.
- `add_joined_photo(job, file, shows, name=..., product_text=...)`: a photo of a second page
  joined to the product (jobs.joined_pages), as a real photo of the product with no colour
  or option.
- `add_customer_photo(job, file, source_url)`: a buyer's photo from the page, labelled from
  the file and stored with its own source. Its saved verdict forbids it on screen.
- `label_photo(job, key, source, shows, named=...)`: the labelling call alone, for a photo
  the picker never saw.
- `needs_product_only(item)`: whether a photo gets a product-only version (spec #210 point
  6), made when it is first sent (jobs.product_only, #273 point 5).
- `originals(job)` and `version_of(job, item)`: a sender chooses among the originals only
  (never a ProductOnly or Recoloured item on its own), then sends, for each, its product-only
  version when it has one, else the item itself.
Adding photos can be retried after a worker stopped. Shop and owner uploads hold the
library lock while checking, labelling and adding. Customer photos are prepared before
locking the product to check and add them.

The video pictures cut from page videos are not library items: the watcher's look frames
take their place (#221) and count as real pictures. An owner part's picture enters as an
OwnerPart item (#234), not here."""

import logging
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from typing import assert_never

from django.conf import settings
from django.db import transaction
from pydantic import ValidationError

from adforge.retry import OutsideServiceDown
from chat.models import Attachment, Message
from gateway.gateway import UnreadableImage, call_model
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    Image,
    ModelRequestFailed,
    UnusableReply,
)

from . import frame_words, notices, on_screen_check, photo_quality, photos, product_options
from .job_locks import LIBRARY_LOCK, one_at_a_time
from .library import (
    CustomerPhoto,
    FaceSwapped,
    GraphicCut,
    LibraryEntry,
    LookFrame,
    Made,
    OwnerPart,
    OwnerPhoto,
    PagePhoto,
    PictureLabel,
    ProductOnly,
    Recoloured,
    Source,
    TrueCrop,
    Version,
    add_to_library,
    entry,
    library_of,
    lock_picture_positions,
)
from .models import Job, ProductPhoto
from .notices import post_notice
from .threads import page_photo_answers

logger = logging.getLogger(__name__)

# What a product photo is kept to show, as the labelling call is told it.
THE_PRODUCT = "the product the advert is for"
# A joined page's photo names its piece, as the product is two pieces.
JOINED_LABEL = "The {name}: {label}"
CUSTOMER_PHOTO_ORIGIN = "a customer's photo on the shop's page"
CUSTOMER_PHOTO_RECEIPT = "customer_photo:{file}"
# The labelling call is given at most this much of the product's own text off its page.
MOST_PRODUCT_TEXT = 4_000

# Why a model call about a photo failed, in plain words, by what went wrong: the labelling
# call, and the helper ask of a cut-out (jobs.product_only).
WHY_IT_FAILED: dict[type[Exception], str] = {
    UnusableReply: "the AI model's answer couldn't be used",
    OutsideServiceDown: "the AI service didn't answer",
    UnreadableImage: "the photo couldn't be read",
    BlockedBySafetyFilter: "the AI model's safety filter refused the photo",
    AnswerTookTooLong: "the AI model took too long to answer",
    ModelRequestFailed: "the AI model couldn't process the photo",
}


@dataclass(frozen=True)
class _KeptPhoto:
    photo: ProductPhoto
    source: PagePhoto | OwnerPhoto
    picker_label: PictureLabel | None

    @property
    def needs_label(self) -> bool:
        return self.picker_label is None or (
            isinstance(self.source, PagePhoto) and self.photo.seen_small
        )


def add_kept_photos(
    job: Job, *, product_text: str | None = None, check_on_screen: bool = True
) -> list[LibraryEntry]:
    """Put every product photo `job` keeps that isn't in its library yet into it, in the
    order they were kept, and give back the items added. A photo the labelling call can't
    label is left out, with a notice, and tried again the next time. The page's photos the
    picker gave no fields are labelled by the labelling call, and a notice says how many.
    The call is given `product_text`, for a page being read that isn't kept yet; such a read
    passes `check_on_screen` False, because keeping the page queues the on-screen checks. No
    product-only version is made here: one is made when its photo is first sent
    (jobs.product_only, #273 point 5)."""
    added: list[LibraryEntry] = []
    labelled_for_the_page = 0
    relabelled: list[int] = []
    with one_at_a_time(LIBRARY_LOCK, str(job.product_id)):
        waiting = []
        for photo in job.product.photos.filter(from_video=None, from_customer=False).order_by(
            "position"
        ):
            on_the_page = _on_the_page(photo)
            source = (
                PagePhoto(photo=photo.position) if on_the_page else OwnerPhoto(original=photo.file)
            )
            if in_the_library(job, source, None if on_the_page else photo.file) is not None:
                continue
            waiting.append(_KeptPhoto(photo, source, _picked_as(photo)))
        label_photo_for_library = partial(_label_kept_photo, job, product_text)
        to_label = [kept for kept in waiting if kept.needs_label]
        answers = (
            page_photo_answers(label_photo_for_library, to_label)
            if any(isinstance(kept.source, PagePhoto) for kept in to_label)
            else nullcontext(map(label_photo_for_library, to_label))
        )
        with answers as labels:
            for kept in waiting:
                photo, label = kept.photo, kept.picker_label
                if kept.needs_label:
                    if (from_file := next(labels)) is not None:
                        if isinstance(kept.source, PagePhoto):
                            if label is None:
                                labelled_for_the_page += 1
                            else:
                                relabelled.append(photo.position)
                        label = from_file
                if label is not None:
                    if photo.states_measurement != label.states_measurement:
                        photo.states_measurement = label.states_measurement
                        photo.save(update_fields=["states_measurement"])
                    added.append(
                        add_to_library(
                            job,
                            photo.file,
                            label,
                            kept.source,
                            pixel_note=photo.pixel_note,
                            check_on_screen=check_on_screen,
                        )
                    )
    if relabelled:
        post_notice(
            job,
            notices.LABELLED_FROM_FILE,
            _labelled_from_file(relabelled),
            Message.Level.INFO,
        )
    if labelled_for_the_page:
        post_notice(
            job,
            notices.LABELLED_FOR_THE_PICKER,
            _labelled_for_the_picker(labelled_for_the_page),
            Message.Level.INFO,
        )
    from .graphic_cuts import cut_graphics

    added.extend(cut_graphics(job, product_text=product_text, check_on_screen=check_on_screen))
    return added


def _label_kept_photo(job: Job, product_text: str | None, kept: _KeptPhoto) -> PictureLabel | None:
    photo = kept.photo
    if kept.picker_label is not None:
        return _relabelled(job, photo, product_text)
    on_the_page = isinstance(kept.source, PagePhoto)
    return label_photo(
        job,
        photo.file,
        photo.source_url or photo.file,
        THE_PRODUCT,
        named=_named(photo, on_the_page),
        product_text=product_text,
        owners=not on_the_page,
    )


def add_owner_photo(job: Job, original: str, file: str, shows: str) -> LibraryEntry | None:
    """Put the shop owner's photo `original` into `job`'s library as `file`, labelled as a
    photo kept to show `shows`, and give back its item: the one already there for the same
    photo and file, if any. None when the labelling call can't label it, which is said."""
    source = OwnerPhoto(original=original)
    with one_at_a_time(LIBRARY_LOCK, str(job.product_id)):
        if (had := in_the_library(job, source, file)) is not None:
            return had
        label = label_photo(
            job,
            file,
            original if file == original else f"{original} as {file}",
            shows,
            named="a photo the shop owner sent",
            owners=True,
        )
        if label is None:
            return None
        return add_to_library(
            job, file, label, source, pixel_note=photo_quality.pixel_note(job, file)
        )


def add_joined_photo(
    job: Job, file: str, shows: str, *, name: str, product_text: str
) -> LibraryEntry | None:
    """Put a joined page's photo `file` into `job`'s library as a real photo of the product
    (its piece `name`), and give back its item: the one already there, as when the owner's photo
    was first added as the product's own, is taken over. It carries no
    colour and no option: those lists are the chat's own page's, so by them no step may drop,
    hide or repaint this photo. None when the labelling call can't label it, which is said."""
    source = OwnerPhoto(original=file)
    with one_at_a_time(LIBRARY_LOCK, str(job.product_id)):
        if (had := in_the_library(job, source, file)) is not None:
            taken = had.model_copy(update=_of_piece(had.label, name))
            job.product.library.filter(number=had.number).update(
                **{field: getattr(taken, field) for field in PictureLabel.model_fields}
            )
            return taken
        label = label_photo(
            job,
            file,
            file,
            shows,
            named=f"a photo of the {name}",
            product_text=product_text,
            then="Joining its page again tries it again.",
        )
        if label is None:
            return None
        return add_to_library(
            job,
            file,
            label.model_copy(update=_of_piece(label.label, name)),
            source,
            pixel_note=photo_quality.pixel_note(job, file),
        )


def _of_piece(label: str, name: str) -> dict[str, object]:
    """The label fields of a photo that shows the joined piece `name`."""
    start = JOINED_LABEL.format(name=name, label="")
    return {
        "colour": "none",
        "option": "",
        # The listing's size is read from the chat's own page alone.
        "states_measurement": False,
        "label": label if label.startswith(start) else f"{start}{label}",
    }


def add_customer_photo(job: Job, file: str, source_url: str) -> LibraryEntry | None:
    """Keep a customer photo at its stored key, once per link on the current page."""
    from .work import note_face, save_prepared_photo

    def existing() -> LibraryEntry | None:
        photo = job.product.photos.filter(from_customer=True, source_url=source_url).first()
        return in_the_library(job, CustomerPhoto(photo=photo.position)) if photo else None

    page = (job.product.product_url, job.product.page_html_key)
    if (item := existing()) is not None:
        return item
    # The download's storage key identifies its pixels. A page can replace the bytes at a
    # link, and the same link can also appear in the shop gallery.
    receipt = CUSTOMER_PHOTO_RECEIPT.format(file=file)
    label = label_photo(
        job, file, receipt, THE_PRODUCT, named=f"{CUSTOMER_PHOTO_ORIGIN} at {source_url}"
    )
    if label is None:
        return None
    photo = ProductPhoto(
        product_id=job.product_id,
        file=file,
        source_url=source_url,
        from_customer=True,
        has_face=note_face(job, receipt, file),
        pixel_note=photo_quality.pixel_note(job, file),
        **label.model_dump(),
    )
    with transaction.atomic():
        product = lock_picture_positions(job.product_id)
        if (product.product_url, product.page_html_key) == page:
            if (item := existing()) is not None:
                return item
            save_prepared_photo(photo)
            return add_to_library(
                job, file, label, CustomerPhoto(photo=photo.position), pixel_note=photo.pixel_note
            )
    post_notice(
        job,
        notices.CUSTOMER_PHOTO_PAGE_REPLACED,
        f"The customer's photo at {source_url} was left out because the product's page changed.",
        Message.Level.INFO,
    )
    return None


def label_photo(
    job: Job,
    key: str,
    source: str,
    shows: str,
    *,
    named: str,
    product_text: str | None = None,
    then: str = "It is tried again when photos are next added.",
    owners: bool = False,
) -> PictureLabel | None:
    """The picker's fixed fields for the photo at `key` in the file store, which the picker
    never saw, from the labelling call: its answer's schema holds the label's rules, so an
    answer that breaks one is a failed call, never kept. `source` names the photo by where it
    came from, so a photo stored again under a new key pays for nothing twice. When the call
    fails, a red notice naming the photo as `named` says why, and None is given back. It is
    given the product's own text off its page: `product_text`, else the job's. The notice
    ends with `then`: when it is tried again. It is only recorded, unless the photo is the
    shop `owners`' own, sent in the chat: then they are asked, in plain words, to send it
    again."""
    try:
        label = _labelling_call(job, key, source, shows, product_text)
    except tuple(WHY_IT_FAILED) as error:
        why = _why(error)
        post_notice(
            job,
            notices.PHOTO_NOT_LABELLED,
            f"Saying what {named} shows failed ({why}), so it isn't in the ad's picture "
            f"library and can't be sent to the video model. {then}",
            Message.Level.PROBLEM,
        )
        if owners:
            post_notice(
                job,
                notices.OWNER_FILE_UNUSABLE,
                "I couldn't use a photo you sent, so I'm going on without it. Could you send "
                "it again?",
                Message.Level.INFO,
            )
        return None
    return label


def _labelling_call(
    job: Job, key: str, source: str, shows: str, product_text: str | None
) -> PictureLabel:
    """The labelling call's fields for the photo at `key`; raises one of WHY_IT_FAILED's
    errors when it fails. See label_photo."""
    return call_model(
        job=job,
        purpose="label_photo",
        instructions=photos.label_instructions(job),
        handoff=photos.LabelPhotoHandoff(
            photo=source,
            shows=shows,
            product_text=(job.product.page_text if product_text is None else product_text)[
                :MOST_PRODUCT_TEXT
            ],
        ),
        output=photos.photo_label_for(job),
        images=[Image("Photo", key)],
        pay_once=True,
        images_may_move=True,
    ).label_of(job.product.product_options)


def _why(error: Exception) -> str:
    """Why a model call about a photo failed, in plain words."""
    return next(text for kind, text in WHY_IT_FAILED.items() if isinstance(error, kind))


def _relabelled(job: Job, photo: ProductPhoto, product_text: str | None) -> PictureLabel | None:
    """The labelling call's fields for a page photo the picker saw only small, from its own
    file, to take the place of the picker's guess. None when the call fails: the picker's
    fields then stand, which a red notice for the developer says."""
    try:
        return _labelling_call(job, photo.file, photo.source_url, THE_PRODUCT, product_text)
    except tuple(WHY_IT_FAILED) as error:
        post_notice(
            job,
            notices.PICKER_LABEL_KEPT,
            f"The photo picker saw the page's photo at {photo.source_url} only small, but "
            f"labelling it again from its own file failed ({_why(error)}), so the picker's "
            "guess at what it shows is kept in the ad's picture library.",
            Message.Level.PROBLEM,
        )
        return None


# The kinds of look photo whose product-only version is made when the product isn't alone in
# it (spec #210 point 6). A line-up always gets one, keeping only its target. Every other
# kind (content, in-use, result, chart, how-to) is sent whole.
LOOK_KINDS = ("side", "state")
PICTURE_SIDE = "Side {side}."


def photo_side_label(side: str) -> str:
    """Name a known photo side in the Producer's picture lists."""
    side = side.strip()
    return PICTURE_SIDE.format(side=side) if side and side != "none" else ""


def is_original_shop_photo(item: LibraryEntry) -> bool:
    """Whether the item can supply the shop's real pixels for a shot."""
    if frame_words.not_real(item):
        return False
    return isinstance(item.source, PagePhoto | GraphicCut | LookFrame) or (
        isinstance(item.source, OwnerPhoto)
        and not item.source.correction_only
        and item.file == item.source.original
    )


def is_drawing_photo(item: LibraryEntry) -> bool:
    """Whether an item can supply the product for a named one-photo drawing."""
    return isinstance(item.source, CustomerPhoto) or is_original_shop_photo(
        item.model_copy(update={"words": None})
    )


def needs_product_only(item: LibraryEntry) -> bool:
    """Whether `item` gets a product-only version, decided from its fields: a look photo
    (kind side or state) that isn't the product alone, or any line-up. This applies to page
    photos, original owner photos, graphic cuts and video look frames."""
    if not is_original_shop_photo(item):
        return False
    return item.kind == "line-up" or (item.kind in LOOK_KINDS and item.alone == "no")


def originals(job: Job) -> list[LibraryEntry]:
    """Every item of `job`'s library that isn't a version of another (ProductOnly, Recoloured
    or FaceSwapped), by number: what a sender chooses among, before jobs.product_only maps
    each to the item that goes. Only the items usable for the product option the shop owner
    chose (jobs.product_options)."""
    return originals_in(job, library_of(job))


def drawing_photos(
    job: Job, *, option: str | None = None, include_retained: bool = False
) -> list[LibraryEntry]:
    """Originals for a draw. Read retained references when validating previously accepted work."""
    include_customer = include_retained or getattr(settings, "CUSTOMER_PHOTOS", True)
    return [
        item
        for item in product_options.usable(
            job, library_of(job, include_customer_photos=include_customer), option=option
        )
        if not isinstance(item.source, Version)
    ]


def originals_in(
    job: Job, items: Sequence[LibraryEntry], *, option: str | None = None
) -> list[LibraryEntry]:
    return [
        item
        for item in product_options.usable(job, items, option=option)
        if not isinstance(item.source, (CustomerPhoto, Version))
    ]


@dataclass(frozen=True)
class AdLibrary:
    """The part of the shared library one ad may pick from (#1232): its originals usable for
    the ad's product option, and the originals of another option it leaves out, each with the
    option it shows."""

    option: str
    numbers: list[int]
    left_out: dict[int, str]


def ad_library(job: Job) -> AdLibrary:
    items = library_of(job)
    option = product_options.chosen(job)
    left_out = {
        item.number: item.option
        for item in items
        if option and item.option not in ("", option) and not isinstance(item.source, Version)
    }
    numbers = [item.number for item in originals_in(job, items, option=option)]
    return AdLibrary(option, numbers, left_out)


def ad_library_line(job: Job) -> str:
    """This ad's library and what its option leaves out, or "" when nothing is left out."""
    found = ad_library(job)
    if not found.left_out:
        return ""
    left_out = ", ".join(f"{number} (shows {shows})" for number, shows in found.left_out.items())
    return f"This ad's library: {_numbers(found.numbers)}. Left out: {left_out}."


def outside_ad_library(job: Job, numbers: Sequence[int], *, shop_photos_only: bool = False) -> str:
    """Why library `numbers` can't be picked for `job`, and what it can pick instead: only its
    original shop photos when `shop_photos_only`."""
    found = ad_library(job)
    every = {item.number: item for item in library_of(job)}
    said = []
    if absent := [number for number in numbers if number not in every]:
        said.append(f"The library has no picture {_numbers(absent)}.")
    for number in numbers:
        item = every.get(number)
        if item is None:
            continue
        if found.option and item.option not in ("", found.option):
            said.append(
                f'Library picture {number} shows "{item.option}" and this ad features '
                f'"{found.option}", so it is left out of this ad.'
            )
        elif isinstance(item.source, Version):
            said.append(f"Library item {number} is a version of item {item.source.of}.")
    choices = found.numbers
    if shop_photos_only:
        choices = [number for number in choices if is_original_shop_photo(every[number])]
        said.append(f"This ad's shop photos: {_numbers(choices)}. Choose from them.")
    else:
        said.append(f"This ad's library: {_numbers(choices)}. Choose from it.")
    return " ".join(said)


def _numbers(numbers: Sequence[int]) -> str:
    return ", ".join(map(str, numbers)) or "none"


def worn_shop_photo(number: int, originals: Sequence[LibraryEntry]) -> LibraryEntry | None:
    return next(
        (
            item
            for item in originals
            if item.number == number and item.alone != "yes" and is_original_shop_photo(item)
        ),
        None,
    )


def version_of(job: Job, item: LibraryEntry) -> LibraryEntry:
    """The library item that goes for `item` as the library stands: its product-only version
    when it has one, else `item` itself. Makes nothing: jobs.product_only makes the version
    when the photo is first sent.

    The contract for a sender (cut-and-send): choose among `originals(job)` only, never a
    ProductOnly or Recoloured item on its own (they carry their own fields, so walking the
    whole library would send a cut-out twice, or make one Image 1 ahead of a page photo),
    then map each choice through jobs.product_only, then paint what it gives."""
    version = in_the_library(job, ProductOnly(of=item.number))
    return item if version is None else version


def shown_to_pick(library: list[LibraryEntry]) -> list[LibraryEntry]:
    """The items of `library` (a job's whole library) that the planner and the scene agent
    are shown to pick from: every item but a true crop and any version of one, which code
    sends for its photo (jobs.side_photos)."""
    by_number = {item.number: item for item in library}

    def a_crop(item: LibraryEntry | None) -> bool:
        while item is not None and isinstance(item.source, Version):
            if isinstance(item.source, TrueCrop):
                return True
            item = by_number.get(item.source.of)
        return False

    return [
        item for item in library if not isinstance(item.source, CustomerPhoto) and not a_crop(item)
    ]


def library_text(job: Job) -> str:
    """`job`'s library as a text list, one line per item: its number, what it shows, its
    colour and where it came from. Only the items shown to pick (`shown_to_pick`), and of
    those only the ones usable for the chosen product option (jobs.product_options)."""
    usable = product_options.usable(job, library_of(job))
    return "\n".join(library_line(item) for item in shown_to_pick(usable))


def library_line(item: LibraryEntry, *, show_photo_side: bool = False) -> str:
    """One library item as a line of the text list."""
    target = f" ({item.target})" if item.target else ""
    printed_text = f" Printed text: {item.printed_text}." if item.printed_text else ""
    option = f" Option: {item.option}." if item.option else ""
    words = f" {frame_words.note(item)}." if frame_words.not_real(item) else ""
    label = item.display_label
    side_detail = f", side {item.side}"
    if show_photo_side and is_original_shop_photo(item) and item.kind not in ("chart", "how-to"):
        if side := photo_side_label(item.side):
            label += f" {side}"
        side_detail = ""
    return (
        f"{item.number}. {label} Kind {item.kind}{target}{side_detail}, alone "
        f"{item.alone}. Colour {item.colour}.{option}{printed_text} From "
        f"{came_from(item.source)}."
        f"{not_for_on_screen_use(item.on_screen, item.on_screen_note)}{words}"
    )


def not_for_on_screen_use(on_screen: str, reason: str) -> str:
    """The failed on-screen check's reason as a fact on a picture's library line."""
    reason = " ".join(reason.split())
    if on_screen != on_screen_check.FAILS or not reason:
        return ""
    return f" The on-screen check said: {reason}"


def from_customer(item: LibraryEntry) -> bool:
    """Whether the item is a photo or frame from a customer section of the product's page."""
    return isinstance(item.source, CustomerPhoto) or (
        isinstance(item.source, LookFrame) and item.source.customer
    )


def came_from(source: Source) -> str:
    """Where a library item came from, in words."""
    match source:
        case PagePhoto(photo=photo):
            return f"the page, product photo {photo}"
        case CustomerPhoto():
            return CUSTOMER_PHOTO_ORIGIN
        case GraphicCut(of=number):
            return f"a photo cut out of page picture {number}"
        case OwnerPhoto(original=original):
            return f"the shop owner's photo {original}"
        case LookFrame(video=video, second=second, customer=True):
            return f"a customer's video {video} on the shop's page at {second:g} s"
        case LookFrame(video=video, second=second):
            return f"the shop's page video {video} at {second:g} s"
        case OwnerPart(part=part):
            return f"the owner part {part}"
        case ProductOnly(of=of):
            return f"item {of}, the product alone"
        case TrueCrop(of=of):
            return f"item {of}, cropped to the product"
        case Recoloured(of=of, colour=colour):
            return f"item {of}, recoloured {colour}"
        case FaceSwapped(of=of):
            return f"item {of}, with the presenter's face"
        case Made(references=references, chat_pictures=chat_pictures):
            sources = []
            if references:
                sources.append(f"items {', '.join(map(str, references))}")
            if chat_pictures:
                sources.append(f"chat pictures {', '.join(map(str, chat_pictures))}")
            return f"made by the producer from {' and '.join(sources) or 'its own words'}"
        case _:
            assert_never(source)


def _on_the_page(photo: ProductPhoto) -> bool:
    """Whether a kept product photo is one of the page's: off the page at its link, or a
    photo of the page the shop owner pasted in the page panel. Else the shop owner sent it."""
    return (
        bool(photo.source_url)
        or Attachment.objects.filter(file=photo.file, message__pasted_page=True).exists()
    )


def _named(photo: ProductPhoto, on_the_page: bool) -> str:
    """A kept product photo, named for a notice."""
    if photo.source_url:
        return f"the page's photo at {photo.source_url}"
    return "a photo of the pasted page" if on_the_page else "a photo the shop owner sent"


def _labelled_for_the_picker(count: int) -> str:
    """The notice saying how many of the page's photos the labelling call labelled."""
    many = count != 1
    return (
        f"The photo picker didn't say what {count} of the page's photo{'s' if many else ''} "
        f"show{'' if many else 's'}, so a call of its own looked at "
        f"{'each' if many else 'it'} and labelled {'them' if many else 'it'} for the ad's "
        "picture library, as the picker labels the photos it picks."
    )


def _labelled_from_file(positions: list[int]) -> str:
    """The notice naming the page's photos labelled again from their own files."""
    listed = ", ".join(map(str, positions))
    many = len(positions) > 1
    return (
        f"The photo picker saw product photo{'s' if many else ''} {listed} only small or not "
        f"at all, so {'each' if many else 'it'} was labelled again from its own file for the "
        "ad's picture library, in place of the picker's guess."
    )


def _picked_as(photo: ProductPhoto) -> PictureLabel | None:
    """The picker's fields kept on a page photo; None for one it didn't label, or whose
    fields no longer fit the label's value sets (the photo is then labelled again)."""
    if not photo.kind:
        return None
    try:
        return PictureLabel.model_validate(
            {field: getattr(photo, field) for field in PictureLabel.model_fields}
        )
    except ValidationError as error:
        logger.warning("Product photo %s's picker fields no longer fit: %s", photo.pk, error)
        return None


def in_the_library(job: Job, source: Source, file: str | None = None) -> LibraryEntry | None:
    """The item of `job`'s library that came from `source` (and is `file`, when given)."""
    rows = job.product.library.filter(source=source.model_dump())
    if file is not None:
        rows = rows.filter(file=file)
    row = rows.order_by("number").first()
    return None if row is None else entry(row)
