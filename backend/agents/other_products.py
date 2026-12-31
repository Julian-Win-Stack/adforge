"""Another product asked about in a chat that is already about one. The app looks at every new
link the shop owner sends (`look_at_new_links`), without waiting for the Producer to ask, and
tells the Producer what each leads to. The Producer reads the owner's words and says whether the
product belongs in this ad; unless it does, the app opens a chat of its own for it once the
Producer's turn is over (own_chats.py). The owner is never told to start one."""

import logging
from collections.abc import Sequence
from typing import Literal
from urllib.parse import unquote, urlsplit

from django.db import transaction
from pydantic import Field, field_validator

from adforge.retry import OutsideServiceDown
from chat import messages, waiting_messages
from chat.models import Message, OtherProduct, Session
from jobs import joined_pages, page, step_lines, work
from jobs.models import Product
from jobs.product_page_finder import FoundProduct, LookedAt, NotOpened, find_product_page, look_at

from . import page_reads
from .loop import Refused, Tool
from .models import AUTOMATIC_PAGE_CALL, OPEN_PRODUCT_CHAT, ToolCall
from .owner_links import every_link

logger = logging.getLogger(__name__)

State = OtherProduct.State

# The most links looked at in one go.
MOST_LINKS = 5
# What a chat says of a product whose page gave no name.
NAMELESS = "other product"
FOUND_ON_YOUR_SITE = "I found this on your site."


def look_at_new_links(session: Session) -> ToolCall | None:
    """The app's call that looks at the new links in the owner's unread messages, with the
    session row locked. None while the chat has no page yet: a link is then its own."""
    product = Product.objects.filter(session=session).first()
    if product is None or not (
        product.page_html_key or product.page_text or page_reads.owed(session) is not None
    ):
        return None
    known = [*_addresses_of(product), *(each.link for each in joined_pages.pages_of(product))]
    said = [
        message
        for message in session.messages.filter(
            role=Message.Role.USER, seq__gt=session.producer_read_up_to, pasted_page=False
        ).order_by("seq")
        if message.answers_plan_card_id is None
    ]
    new: list[str] = []
    from_messages = []
    for message in said:
        found = [
            link
            for link in every_link(message.text)
            if _is_a_link(link) and not _among(link, known) and link not in new
        ]
        if found:
            new += found
            from_messages.append(message)
    if not new:
        return None
    last = from_messages[-1].seq
    call, made = ToolCall.objects.get_or_create(
        session=session,
        call_id=f"{AUTOMATIC_PAGE_CALL}others_{last}",
        defaults={
            "agent": "producer",
            "tool": LookAtLinks.name,
            "arguments": {"links": new[:MOST_LINKS], "use": "look"},
            "why": "I’m looking at the links the owner sent.",
            "read_up_to": last,
        },
    )
    if not made:
        return None
    waiting_messages.mark_taken(session, from_messages)
    return call


def wanted_after_a_stop(session: Session, said: Sequence[Message]) -> bool:
    """Look at the links in messages sent after a safety filter stopped this chat's ad, and
    whether one is another product's: the owner was asked for one, so its chat opens."""
    product = Product.objects.filter(session=session).first()
    if product is None or not (product.product_url or product.page_html_key or product.page_text):
        return False  # The chat has no product yet, so the link is its own.
    own = _own_addresses(product)
    wanted = False
    for message in said:
        for link in every_link(message.text)[:MOST_LINKS]:
            if not _is_a_link(link) or _among(link, own):
                continue
            try:
                seen = look_at(link)
            except NotOpened:
                continue
            if seen.product is None or any(same_one(each, own) for each in seen.addresses):
                continue
            OtherProduct.objects.update_or_create(
                session=session,
                link=link,
                defaults={
                    "name": _name_of(seen, link)[:300],
                    "photo": seen.product.photo,
                    "state": State.OPENS,
                    "message_seq": message.seq,
                },
            )
            wanted = True
    return wanted


def settled_here(session: Session, links: Sequence[str]) -> None:
    """The owner's words about these links are for this chat's ad, so no chat opens for them."""
    for row in session.other_products.exclude(state=State.OPENED).exclude(link=""):
        if _among(row.link, links):
            row.state = State.STAYS
            row.save(update_fields=["state", "updated_at"])


def _links(links: list[str]) -> list[str]:
    checked = list(dict.fromkeys(page.product_link(link) for link in links))
    if not 1 <= len(checked) <= MOST_LINKS:
        raise ValueError(f"give 1 to {MOST_LINKS} links")
    return checked


class LookAtLinks(Tool):
    """See what links the shop owner sent lead to, once this chat has its product: this product's
    own page, another product's, or something else. The app calls it by itself for every new
    link. Call it with use "keep_here" when the owner's words mean another product's link for
    this ad, such as to show both together, to compare, or as an example, so the app doesn't
    open a chat of its own for it."""

    name = "look_at_links"
    runs_on_hold = True

    links: list[str] = Field(description="The links, whole, as the shop owner gave them.")
    use: Literal["look", "keep_here"] = Field(
        description='"look" to see what they lead to; "keep_here" when the owner means them '
        "for this chat's ad."
    )

    @field_validator("links")
    @classmethod
    def _links_to_pages(cls, links: list[str]) -> list[str]:
        return _links(links)

    def run(self, call: ToolCall) -> str:
        if self.use == "keep_here":
            for link in self.links:
                _keep(call, link, name="", state=State.STAYS)
            return "Kept for this chat's ad: the app opens no chat of its own for it."
        with step_lines.showing(call.session, step_lines.FETCHING_PAGE):
            return "\n".join(_told(call, link) for link in self.links)


class OpenProductChat(Tool):
    """Open a chat of its own for another product the shop owner wants an ad for, by its page's
    link. The app starts it with the owner's own message and moves them there, telling them so
    in one line. So never tell them to do any of it themselves, and say nothing more in this
    turn: it ends here. A product shown together with this chat's in one ad is joined instead
    (join_product_page). When only the product's name is known, use find_product."""

    name = OPEN_PRODUCT_CHAT
    ends_the_turn = True
    runs_on_hold = True

    links: list[str] = Field(description="The page's link of each product to open a chat for.")

    @field_validator("links")
    @classmethod
    def _links_to_pages(cls, links: list[str]) -> list[str]:
        return _links(links)

    def run(self, call: ToolCall) -> str:
        opening, not_opening = [], []
        for link in self.links:
            row = call.session.other_products.filter(link=link).first()
            if row is not None and row.state != State.NEEDS_LINK:
                _keep(call, link, name=row.name, photo=row.photo, state=State.OPENS)
                opening.append(row.name or link)
                continue
            told = _told(call, link, wanted=True)
            row = call.session.other_products.filter(link=link).first()
            if row is not None and row.state == State.OPENS:
                opening.append(row.name or link)
            else:
                not_opening.append(told)
        if not opening:
            raise Refused(" ".join(not_opening))
        return " ".join(
            [f"The app opens a chat for {', '.join(opening)} as this turn ends.", *not_opening]
        )


class FindProduct(Tool):
    """Find another product the shop owner named, without its link, on their shop's own site. When
    it is there, the app shows them its photo and name with a button that starts its ad, so say
    nothing more in this turn: it ends here. When it isn't, ask them to paste its link here."""

    name = "find_product"
    ends_the_turn = True
    runs_on_hold = True

    product: str = Field(description="The product, as the shop owner named it.")

    def run(self, call: ToolCall) -> str:
        name = " ".join(self.product.split())[:200]
        product = Product.objects.filter(session=call.session).first()
        site = (product.page_final_url or product.product_url) if product is not None else ""
        if not name or product is None or not site:
            raise Refused("there is no shop site to search yet. Ask the owner for its page's link.")
        with step_lines.showing(call.session, f"Looking for {name} on your site"):
            found = find_product_page(website=site, shop_name=product.brand, product=name)
        if found is None:
            _keep(call, "", name=name, state=State.NEEDS_LINK)
            raise Refused(
                f"{name} wasn't found on {page.site_of(urlsplit(site))}. Tell the owner so in "
                "one line, and ask them to paste its link here and you'll start it."
            )
        if same_one(found.link, _own_addresses(product)):
            raise Refused(
                f"the page found for {name}, {found.link}, is this chat's own product. If the "
                "owner means another one, ask them to paste its link here."
            )
        with transaction.atomic():
            Session.objects.select_for_update().get(pk=call.session_id)
            row = _keep(
                call,
                found.link,
                name=found.name or name,
                photo=found.photo,
                state=State.OFFERED,
            )
            messages.add(
                call.session,
                role=Message.Role.AGENT,
                text=FOUND_ON_YOUR_SITE,
                other_product=row.pk,
            )
            told = (
                f"The owner was shown {row.name} ({row.link}) with its photo and a button that "
                "opens its own chat. If they say to show both in this ad, join it "
                "(join_product_page)."
            )
            call.result, call.answer = told, "made"
            call.save(update_fields=["result", "answer"])
        return told


def _told(call: ToolCall, link: str, *, wanted: bool = False) -> str:
    """What `link` leads to, for the Producer, kept as the chat's other product when it is one.
    `wanted`: the Producer read in the owner's words that they want its ad."""
    product = Product.objects.filter(session=call.session).first()
    own = _own_addresses(product) if product is not None else []
    if _among(link, own):
        return f"{link} is this chat's own product page, which the app already has."
    try:
        seen = look_at(link)
    except NotOpened as error:
        _keep(call, link, name="", state=State.NEEDS_LINK)
        return (
            f"{link} couldn't be opened ({error}). Tell the shop owner, and ask them for a link "
            "that works."
        )
    if any(same_one(address, own) for address in seen.addresses):
        return f"{link} is this chat's own product page, written another way."
    if seen.product is not None and (wanted or not _was_pasted(call.session)):
        row = _keep(
            call, link, name=seen.product.name or _from_the_address(link), photo=seen.product.photo
        )
        if wanted:
            return f"{row.name} gets a chat of its own."
        return (
            f"{link} is another product's page: {row.name}. A chat is about one product, so as "
            "your turn ends the app opens a chat of its own for it, with the owner's message, "
            "and tells them. When that is what they want, or they didn't say, call "
            "open_product_chat and write nothing. When their words are about this ad instead, "
            "call look_at_links with keep_here, then do what they asked: join_product_page to "
            "show both products together in one ad, compare_product_pages to compare them."
        )
    if seen.product is None and seen.told:
        return (
            f"{link} isn't one product's own page. Use it as the shop owner meant it. If they "
            "want an ad for a product from it, ask them for that product's own page."
        )
    if wanted:
        row = _keep(call, link, name=_name_of(seen, link))
        return f"{row.name} gets a chat of its own."
    _keep(call, link, name=_name_of(seen, link), state=State.UNSURE)
    return (
        f"The app couldn't tell whether {link} is another product's page. When the shop owner's "
        "words ask for an ad of another product, call open_product_chat with it. Otherwise use "
        "it as they meant it."
    )


def _keep(
    call: ToolCall, link: str, *, name: str, photo: str = "", state: State = State.OPENS
) -> OtherProduct:
    """This chat's row for the product at `link`, with what is known of it now."""
    asked = (
        call.session.messages.filter(
            role=Message.Role.USER, pasted_page=False, seq__lte=call.read_up_to or 0
        )
        .order_by("-seq")
        .values_list("seq", "text")
    )
    # The message that sent the link, else the newest one read: it named the product.
    seq = next((seq for seq, text in asked if link and link in every_link(text)), None)
    if seq is None and asked:
        seq = asked[0][0]
    known: dict[str, object] = {"state": state, "message_seq": seq}
    if name:
        known["name"] = name[:300]
    if photo and len(photo) <= 2000:
        known["photo"] = photo
    if not link:
        return OtherProduct.objects.create(session=call.session, **known)
    row, _ = OtherProduct.objects.update_or_create(session=call.session, link=link, defaults=known)
    return row


def _addresses_of(product: Product) -> list[str]:
    own = (product.product_url, product.page_final_url, product.page_canonical_url)
    return [each for each in own if each]


def _own_addresses(product: Product) -> list[str]:
    """Every address of the chat's own page. While it is still being read only its link is
    known, so the page is asked where it answers from; a page the owner pasted has none."""
    own = _addresses_of(product)
    if not product.product_url or product.page_final_url:
        return own
    try:
        return [*own, *work.page_addresses(product.product_url)]
    except (page.PageUnreadable, OutsideServiceDown) as error:
        logger.info("The chat's own page could not be asked for its addresses: %s", error)
        return own


def _was_pasted(session: Session) -> bool:
    """Whether the owner pasted the chat's page: its own link never opened, so another link may
    be the same product's and nothing can tell. A link pasted in the page panel is read."""
    pasted = session.messages.filter(pasted_page=True, pasted_page_result=messages.PASTE_ACCEPTED)
    read = session.tool_calls.filter(tool=page_reads.READ_PAGE, answer="made")
    return pasted.exists() and not read.exists()


def same_one(link: str, known: Sequence[str]) -> bool:
    """Whether `link` is the product at one of `known`, by its address or its handle."""
    return _among(link, known) or _handle_among(link, known)


def _handle_among(link: str, known: Sequence[str]) -> bool:
    """Whether `link` is the same product as one of `known` on a shop that shows it under
    several addresses, as /collections/hats/products/cap is /products/cap."""
    handle = _handle(link)
    return bool(handle) and any(_handle(each) == handle for each in known)


def _handle(link: str) -> tuple[str, str] | None:
    parts = urlsplit(link)
    _, found, rest = parts.path.partition("/products/")
    handle = rest.split("/", 1)[0]
    # Two links that only pick another option (?variant=...) are the same product here.
    return (page.site_of(parts), handle) if found and handle else None


def _name_of(seen: LookedAt, link: str) -> str:
    found: FoundProduct | None = seen.product
    return (found.name if found is not None else "") or _from_the_address(link)


def _from_the_address(link: str) -> str:
    """A name read off the link, as "steel rod" from /products/steel-rod, or "" when its last
    part is a number or a code."""
    last = unquote(urlsplit(link).path).rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    words = last.replace("-", " ").replace("_", " ").split()
    return " ".join(words) if any(len(each) > 2 and each.isalpha() for each in words) else ""


def _is_a_link(link: str) -> bool:
    try:
        page.product_link(link)
    except ValueError:
        return False
    return True


def _among(link: str, known: Sequence[str]) -> bool:
    return any(page.same_product(link, each) for each in known if each)
