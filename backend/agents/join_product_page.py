"""Join a second product page, or the owner's photos of a second item, to the chat's product,
so the ad shows the two together as one product with two pieces (ADR 0059)."""

import hashlib
from collections.abc import Callable, Mapping
from functools import partial

from django.conf import settings
from pydantic import BaseModel, Field

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat import messages
from jobs import (
    cast,
    firecrawl,
    joined_pages,
    library_items,
    page,
    page_source,
    picker_grids,
    product_card,
    product_look,
    step_lines,
)
from jobs.library import LibraryEntry
from jobs.models import Job, Product
from jobs.work import keep_attached_photo, note_face

from . import other_products, producer_comparison
from .loop import Failed, Refused, Tool, ToolResult
from .models import JOIN_PRODUCT_PAGE, ToolCall
from .producer_common import _owner_photos, _with_product_page, listed_numbers

# The joined page is the only one its call reads, so its sheet's tiles are 1.1, 1.2, ...
ONLY_PAGE = 1
KEEP_FROM_SHEET = (
    "Nothing is kept yet. To join it, call join_product_page again with the photos to keep, by "
    "their numbers on this sheet."
)
SHEET_FIRST = "Its photos hadn't been shown in this chat yet, so none was kept: pick from this one."


class JoinedPhoto(BaseModel):
    photo: int = Field(
        description="With a link, the photo's number on that page's sheet: the 3 of a tile "
        "labelled 2.3. Without one, the shop owner's photo by its number in the chat: 3 for "
        '"owner photo 3".'
    )
    shows: str = Field(description="What it shows of the item, in a few words.")


class JoinProductPage(Tool):
    """Join a second item the shop owner sells to this chat's product, when the owner wants the
    two shown together as one. With its product page's
    link: call it with the link alone to see the page and its numbered photos, then again with
    the photos to keep. Without a link: give the owner's photos of the item, its name and their
    words about it. More photos of the chat's own product go to use_photos; a prop, a place or
    a person goes to add_to_library."""

    name = JOIN_PRODUCT_PAGE

    link: str = Field(
        default="",
        description="The second item's product-page link, as the owner gave it. Blank when they "
        "sent only photos of it.",
    )
    photos: list[JoinedPhoto] = Field(
        description="The photos to keep; empty to see the linked page first. The fewest that "
        "show the item whole, usually its front, its back and one of it worn. Photos without a "
        "face first. No size chart."
    )
    item_name: str = Field(
        default="",
        description="Without a link, the item's name, as the owner calls it. With one, blank "
        "takes the page's; to add a link for an item already joined from photos, its name there.",
    )
    owner_words: str = Field(
        default="",
        description="Without a link, everything the owner said about the item, in their own "
        "words: they stand in for its page.",
    )

    def run(self, call: ToolCall) -> ToolResult:
        job = _with_product_page(call, "a second item is joined to its product")
        if not self.link.strip():
            return self._from_owner_photos(call, job)
        other_products.settled_here(call.session, [self.link])
        product = job.product
        own = (product.product_url, product.page_final_url, product.page_canonical_url)
        try:
            if any(page.same_product(self.link, each) for each in own if each):
                raise Refused("this link is the chat's own product page, which is already read.")
            read, seen = self._read(call)
        except (
            firecrawl.FirecrawlFailed,
            OutsideServiceDown,
            page.PageUnreadable,
            ValueError,
            producer_comparison.ReadInterrupted,
        ) as error:
            raise Failed(
                f"{self.link} could not be read, so nothing was joined: {error}"
            ) from error
        if not self.photos or not seen:
            shown = producer_comparison.told(call, ONLY_PAGE, self.link, read)
            why = f"{SHEET_FIRST} " if self.photos else ""
            return ToolResult(f"{shown.text}\n\n{why}{KEEP_FROM_SHEET}", shown.pictures)
        if name := self.item_name.strip():
            read = read.model_copy(update={"name": name})
        photos = {
            number: partial(_page_photo, job, url) for number, url in enumerate(read.photo_urls, 1)
        }
        with step_lines.showing(call.session, step_lines.FETCHING_PAGE):
            return ToolResult(self._join(job, read, photos, "Photo {} of its sheet"), [])

    def _from_owner_photos(self, call: ToolCall, job: Job) -> ToolResult:
        """Join the item the owner's attached photos show, their words in place of a page's."""
        if not self.photos or not self.item_name.strip():
            raise Refused(
                "give the item's link, or the shop owner's photos of it with its item_name."
            )
        attached = messages.owner_photos(call.session, through=call.read_up_to)
        if missing := {each.photo for each in self.photos} - attached.keys():
            raise Refused(
                f"the chat has {_owner_photos(attached)}, not {listed_numbers(sorted(missing))}: "
                "name the item's photos by number."
            )
        read = producer_comparison.PageRead(
            name=self.item_name.strip(), text=self.owner_words.strip()
        )
        photos = {number: partial(_as_sent, file.file) for number, file in attached.items()}
        with step_lines.showing(call.session, step_lines.FETCHING_PAGE):
            return ToolResult(self._join(job, read, photos, "Owner photo {}"), [])

    def _read(self, call: ToolCall) -> tuple[producer_comparison.PageRead, bool]:
        """The page's words, and whether its sheet was shown in this chat before this call."""
        if kept := producer_comparison.kept_read(call.session, self.link, before=call):
            return kept, True
        if not settings.FIRECRAWL_API_KEY and page_source.current_source() is None:
            raise Refused("the page reader is unavailable, so that page can't be read.")
        with step_lines.showing(call.session, step_lines.FETCHING_PAGE):
            return producer_comparison.read_words(call, ONLY_PAGE, self.link), False

    def _join(
        self,
        job: Job,
        read: producer_comparison.PageRead,
        photos: Mapping[int, Callable[[], tuple[str, str]]],
        named_as: str,
    ) -> str:
        """Keep the chosen of `photos`, each giving its file and where it came from, as the
        second piece, and describe the product again as both."""
        # The first piece's name is the card's, which the join then writes again for both.
        product_card.ensure(job)
        product = Product.objects.get(pk=job.product_id)
        name = joined_pages.free_name(product, self.link, read.name or "second product")
        kept: list[tuple[int, LibraryEntry]] = []
        left_out: list[str] = []
        for number, shows in {each.photo: each.shows for each in self.photos}.items():
            if number not in photos:
                left_out.append(f"photo {number} is not on its sheet")
                continue
            try:
                item = _keep_photo(job, *photos[number](), shows, name, read.text)
            except (OutsideServiceDown, page.PageUnreadable, ValueError) as error:
                left_out.append(f"photo {number}: {error}")
                continue
            if item is None:
                left_out.append(f"photo {number}: what it shows couldn't be labelled")
            else:
                kept.append((number, item))
        if not kept:
            raise Failed(
                f"no photo of {name} could be kept, so nothing was joined: {'; '.join(left_out)}."
            )
        numbers = [item.number for _, item in kept]

        def with_these(had: joined_pages.JoinedPage | None) -> joined_pages.JoinedPage:
            first = joined_pages.pieces_of(Product.objects.get(pk=job.product_id))
            words, stock, rating, reviews = read.text, read.stock, read.rating, read.reviews
            if had is not None and had.link and not self.link:
                # The owner's photos and words add to the item's page, never replace it.
                stock, rating, reviews = had.stock, had.rating, had.reviews
                words = had.page_text
                if read.text and read.text not in words:
                    words = f"{words}\n\n{read.text}"
            return joined_pages.JoinedPage(
                link=self.link or (had.link if had else ""),
                name=name,
                joined_to=first[0].name if first else job.product.product_name,
                page_text=words or (had.page_text if had else ""),
                stock=stock,
                rating=rating,
                reviews=reviews,
                photos=list(dict.fromkeys([*(had.photos if had else []), *numbers])),
                look_photos=had.look_photos if had else [],
            )

        joined_pages.keep(job.product, self.link, name, with_these)
        card = product_card.write_for_every_piece(job)
        look = product_look.write_for_every_piece(job)
        return self._told(job, name, kept, left_out, named_as, card=card, look=look)

    def _told(
        self,
        job: Job,
        name: str,
        kept: list[tuple[int, LibraryEntry]],
        left_out: list[str],
        named_as: str,
        *,
        card: bool,
        look: bool,
    ) -> str:
        product = Product.objects.get(pk=job.product_id)
        described = {
            (True, True): "the look line and Product card now describe both",
            (True, False): "the Product card now describes both. The look line couldn't be "
            "written again, so it still describes only what it did",
            (False, True): "the look line now describes both. The Product card couldn't be "
            "written again, so only its name changed",
            (False, False): "neither the look line nor the Product card could be written again, "
            "so they still describe only what they did",
        }[card, look]
        one = len(kept) == 1
        lines = [
            f"The product is now both pieces: {product.product_name}. Library "
            f"picture{'' if one else 's'} {listed_numbers([item.number for _, item in kept])} "
            f"{'is a real photo' if one else 'are real photos'} of the {name}, and {described}. "
            "Plan and make the ad as for any product. Name real photos of both pieces in the "
            "plan's product photos, so the person who wears them is drawn from both. A close shot "
            "of one piece names it in product_photo.",
            *(f"{named_as.format(n)}: {library_items.library_line(item)}" for n, item in kept),
        ]
        if left_out:
            lines.append(f"Left out: {'; '.join(left_out)}.")
        if look and _look_was_corrected(job):
            lines.append(
                "The look line was written anew, so the owner's earlier correction of it may be "
                "gone: read it and correct that part again if it is."
            )
        for member in cast.members(job):
            if member.wears_product and cast.portrait(job, member.name) is not None:
                lines.append(
                    f"{member.name}'s saved picture was drawn before this join: remake_person "
                    "draws them wearing both."
                )
        lines.append(product_card.for_producer(product))
        if job.session is not None and (
            older := product_look.drawn_with_an_older_look(job.session)
        ):
            lines.append(product_look.older_look_line(older))
        return "\n".join(lines)


def _page_photo(job: Job, url: str) -> tuple[str, str]:
    """The page's photo at `url` in the file store, and its link."""

    def downloaded() -> bytes:
        photo = page.download(url, max_bytes=page.MAX_PHOTO_BYTES, what="product photo")
        if not picker_grids.picture_opens(photo.content):
            raise page.PageUnreadable("it did not contain a readable photo.")
        return photo.content

    # Named by its link, so a join run again after a worker stopped finds it.
    named = hashlib.sha256(url.encode()).hexdigest()[:24]
    file = file_store.save_once(
        f"sessions/{job.session_id}/joined-pages/{named}.jpg",
        downloaded,
        whole=picker_grids.picture_opens,
    )
    return file, url


def _as_sent(file: str) -> tuple[str, str]:
    return file, file


def _keep_photo(
    job: Job, file: str, source: str, shows: str, name: str, product_text: str
) -> LibraryEntry | None:
    """The photo `file` as a real Product photo and library picture of the piece `name`; the one
    already kept when the join runs again, or when use_photos added it first."""
    # In the library first: a Product photo waiting for its library number would be labelled
    # as one of the chat's own product.
    item = library_items.add_joined_photo(job, file, shows, name=name, product_text=product_text)
    if item is not None and not job.product.photos.filter(file=file).exists():
        keep_attached_photo(job, file, has_face=note_face(job, source, file))
    return item


def _look_was_corrected(job: Job) -> bool:
    return (
        job.session is not None
        and job.session.tool_calls.filter(
            tool="correct_product_card", answer="made", arguments__line="look"
        ).exists()
    )
