"""The shop's own link (`/start/<token>`, ticket #2016, ADR 0055): making one, what its page
shows, and starting the shop's account and first session from it."""

from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from accounts import founding_offer
from accounts.models import PendingSignUp
from chat.models import Session
from jobs.product_page_finder import FoundProduct, NotOpened, find_product_page

from .models import OutreachThread, ShopLink

# The product search takes 4 to 30 seconds. One still "looking" after this has died or was
# never started, so the page asks the shop for its product instead of making it wait.
LOOKS_FOR = timedelta(minutes=2)

NAME_LENGTH = 300
LINK_LENGTH = 2000


class NotOpen(Exception):
    """The link is unknown or switched off, or the account it made may not be opened by it."""


class EmailTaken(Exception):
    """The email has an account this link did not make."""


class TakenOver(Exception):
    """The account's email was typed on the page, and its owner has set a password since."""


class ProductChanged(Exception):
    """The link's product is no longer the one the page showed when Make my ad was pressed."""


class NoProduct(Exception):
    """Make my ad was pressed with no product on the link."""


class AlreadyStarted(Exception):
    """The link's ad was already started, so its product can't change."""


def for_thread(thread: OutreachThread, *, sent: bool = True) -> ShopLink:
    """The thread's shop link, made now if it has none. Its product search is not started
    here. With `sent` off it only counts as sent once an email with it goes (went_out)."""
    link, made = ShopLink.objects.get_or_create(
        thread=thread,
        defaults={
            "shop_name": thread.shop_name or thread.website or thread.shop_email.partition("@")[2],
            "email": thread.shop_email,
            "product_name": thread.product_name,
            "sent_at": timezone.now() if sent else None,
        },
    )
    if sent and not made and link.sent_at is None:
        link.sent_at = timezone.now()
        link.save(update_fields=["sent_at"])
    return link


def went_out(thread: OutreachThread, text: str) -> None:
    """An email with this text went to the shop: its link counts as sent if it was in it."""
    link = ShopLink.objects.filter(thread=thread, sent_at=None).first()
    if link is not None and link.token in text:
        link.sent_at = timezone.now()
        link.save(update_fields=["sent_at"])


def address(base: str, link: ShopLink) -> str:
    """The link itself, at the site's address `base`."""
    return f"{base.rstrip('/')}/start/{link.token}"


def emails_of(link: ShopLink) -> set[str]:
    """The emails that are this link's shop's, in small letters."""
    known = {link.email, link.other_email, link.thread.shop_email if link.thread else ""}
    return {email.strip().lower() for email in known} - {""}


def way_back(account: User) -> str | None:
    """The address of the shop's own link when an email to `account` may carry it, or None.
    Not for a typed email, which may be a stranger's (ADR 0055): the link would sign them in."""
    link = ShopLink.objects.filter(account=account, switched_off_at=None, email_typed=False).first()
    if link is None or account.email.lower() != link.email.lower():
        return None
    return address(settings.PUBLIC_APP_URL, link)


def opened(token: str, *, lock: bool = False) -> ShopLink:
    """The link with this token, or NotOpen. An account since switched off or made staff is
    not opened by it."""
    # The lock takes the link alone. Joined, the account would be the one from before the wait
    # for the lock, so a second press at the same moment would find none and make another.
    links = (
        ShopLink.objects.select_for_update() if lock else ShopLink.objects.select_related("account")
    )
    link = links.filter(token=token, switched_off_at=None).first()
    if link is None:
        raise NotOpen
    if link.account is not None and (link.account.is_staff or not link.account.is_active):
        raise NotOpen
    return link


def search_state(link: ShopLink) -> ShopLink.Search:
    """What the page says of the product: found once there is one, looking for LOOKS_FOR."""
    if link.product_page:
        return ShopLink.Search.FOUND
    looking = link.product_search == ShopLink.Search.LOOKING
    if looking and timezone.now() < link.made_at + LOOKS_FOR:
        return ShopLink.Search.LOOKING
    return ShopLink.Search.NOT_FOUND


def set_product(token: str, product: FoundProduct) -> ShopLink:
    """The link with the product the shop pasted, in place of the one it had. Raises NotOpen,
    AlreadyStarted, and NotOpened for a page whose address is too long to keep."""
    if len(product.link) > LINK_LENGTH:
        raise NotOpened
    with transaction.atomic():
        link = opened(token, lock=True)
        if link.account is not None:
            raise AlreadyStarted
        facts = _facts(product)
        for name, value in facts.items():
            setattr(link, name, value)
        link.save(update_fields=list(facts))
    return link


def _facts(product: FoundProduct) -> dict[str, str]:
    # The database takes no NUL.
    name, photo = (words.replace("\x00", "") for words in (product.name, product.photo))
    return {
        "product_page": product.link,
        "product_name": name[:NAME_LENGTH],
        "product_photo": photo if len(photo) <= LINK_LENGTH else "",
        "product_search": ShopLink.Search.FOUND,
    }


def find_product(link: ShopLink) -> None:
    """Search for the page of the product Julian's first email named, and save what it finds or
    that it found nothing. A product the shop pasted meanwhile stays. Call it outside a
    transaction."""
    if link.thread is None or link.product_page:
        return
    found = find_product_page(
        website=link.thread.website, shop_name=link.shop_name, product=link.thread.product_name
    )
    if found and len(found.link) > LINK_LENGTH:
        found = None
    facts = _facts(found) if found else {"product_search": ShopLink.Search.NOT_FOUND}
    ShopLink.objects.filter(pk=link.pk, product_page="", account=None).update(**facts)


def use_product(link: ShopLink, product: FoundProduct) -> None:
    """Put the product the shop named in an email on its link, unless it started already."""
    if len(product.link) <= LINK_LENGTH:
        ShopLink.objects.filter(pk=link.pk, account=None).update(**_facts(product))


@dataclass(frozen=True)
class Started:
    account: User
    session: Session | None


def start(token: str, *, email: str, product_page: str, other_email: str = "") -> Started:
    """Make my ad: the account for `email`, with no password, and its first session, whose
    first message is the product's link. Pressed again, it gives back the account the link
    made. `product_page` is the product the page showed, and `other_email` the other spelling
    of a mistyped email.

    The link only ever opens the account it made: an email that has any other account is
    EmailTaken, whoever typed it, and an account its email's owner took over is TakenOver
    (ADR 0055). Also raises NotOpen, NoProduct, ProductChanged, and chat.api.NotSent when the
    message was refused, with nothing made."""
    from chat.api import start_session  # chat.api loads activity, which loads this app.

    email = email.lower()
    with transaction.atomic():
        link = opened(token, lock=True)
        if link.taken_over:
            raise TakenOver
        if link.account is not None:
            return Started(link.account, newest_session(link.account))
        if not link.product_page:
            raise NoProduct
        if link.product_page != product_page:
            raise ProductChanged
        if User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).exists():
            raise EmailTaken
        account = User(username=email, email=email)
        account.set_unusable_password()
        try:
            with transaction.atomic():
                account.save()
        except IntegrityError:  # Made a moment ago another way.
            raise EmailTaken from None
        # What waits for this email joins the account only when the email is the one the link
        # was sent to: a typed one is anybody's until its owner sets a password.
        link.email_typed = email != link.email.lower()
        if not link.email_typed:
            founding_offer.take_waiting_card(account)
            PendingSignUp.objects.filter(email=email).delete()
        link.account = account
        link.email = email
        link.other_email = other_email
        link.started_at = timezone.now()
        link.save(update_fields=["account", "email", "email_typed", "other_email", "started_at"])
        return Started(account, start_session(account, link.product_page))


def newest_session(account: User) -> Session | None:
    """The session a later open of the link lands in."""
    return (
        Session.objects.filter(owner=account, deleted_at=None).order_by("-created_at", "pk").first()
    )
