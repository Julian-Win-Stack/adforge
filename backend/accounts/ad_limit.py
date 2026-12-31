"""The free ad limit (spec #1535): the one place that knows its numbers and arithmetic.

Every account that is not staff has its own number of free ads in total, in any of its chats
(AdAllowance, ticket #1988): a new account starts with NEW_ACCOUNT_FREE_ADS, and staff change
the number 1 at a time on People. An ad is counted once, by stamping
`Job.counted_at`, and stays counted when dropped. The limit is off unless AD_LIMIT_FROM is set;
then only ads counted and model calls made at or after it count.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import AdAllowance, MoneyStopMail, MoreAdsAsk

if TYPE_CHECKING:
    from chat.models import Session
    from jobs.models import Job

    from . import founding_offer

logger = logging.getLogger(__name__)

# How many free ads an account made after ticket #1988 starts with (Julian, Dec 21 2026).
# Accounts present when it shipped were given 3 plus any staff had added (migration 0012).
NEW_ACCOUNT_FREE_ADS = 1
# What an account may cost in paid model calls per ad it is allowed before it is paused.
DOLLARS_PER_AD = Decimal(20)
# How many of a limited account's chats may work at the same time (ticket #1561), so one shop
# can't take most of the box.
CHATS_AT_ONCE = 2

# Before any limit: what People counts from while the limit is off (nothing is counted then).
_EVER = datetime(2000, 1, 1, tzinfo=UTC)


def _ads(count: int, *, free: bool = False) -> str:
    return f"{count} {'free ' if free else ''}ad{'' if count == 1 else 's'}"


def parsed(raw: str) -> datetime | None:
    """`raw` as AD_LIMIT_FROM gives it: None when empty, else the time (UTC when it names no
    zone). A value that isn't an ISO-8601 time is refused; settings.py checks it at start-up,
    so a typo stops the app from starting rather than failing every chat page."""
    if not raw.strip():
        return None
    try:
        at = parse_datetime(raw.strip())
    except ValueError:
        at = None
    if at is None:
        raise ImproperlyConfigured(f"AD_LIMIT_FROM isn't an ISO-8601 time: {raw!r}")
    return at if timezone.is_aware(at) else at.replace(tzinfo=UTC)


def limit_from() -> datetime | None:
    """When the limit was turned on, or None while it is off."""
    return parsed(settings.AD_LIMIT_FROM)


def limited(user: User | None) -> bool:
    """Whether `user` is held to the limit: it is on, and they are an account that is not
    staff. The machine-key user is staff (accounts/auth.py:machine_user)."""
    return user is not None and not user.is_staff and limit_from() is not None


@dataclass(frozen=True)
class ChatLimit:
    """What a limited account may still start, in any of its chats."""

    left: int
    free_left: int
    # Whether the account has an open ask for more ads.
    asked: bool
    # Whether the account has cost its ceiling (spent >= ceiling).
    paused: bool
    # How many free ads the account has in total, in any chat.
    free_ads: int = NEW_ACCOUNT_FREE_ADS
    # Whether the account may download its videos (founding_offer.download_open).
    download_open: bool = True
    # What is left of the account's month of the founding offer (spec #1544).
    month_left: int = 0
    # The month and the offer as the page reads them; sent only while the offer is on.
    month: dict[str, Any] | None = None
    offer: dict[str, Any] | None = None
    offer_on: bool = False

    def as_json(self) -> dict[str, Any]:
        shown = asdict(self)
        for kept_here in ("month_left", "month", "offer", "offer_on"):
            del shown[kept_here]
        if self.offer_on:
            shown |= {"month": self.month, "offer": self.offer}
        return shown

    def sentence(self) -> str:
        """What the shop owner is told when no ad can start here."""
        if self.paused:
            return "You've reached the limit for your free ads. Want to keep going?"
        if self.month is not None or self.free_ads == 0:
            return "You've used all your ads. Want to make more?"
        if self.free_ads == 1:
            return "You've used your free ad. Want to make more?"
        return f"You've used your {self.free_ads} free ads. Want to make more?"

    def too_many(self, wanted: int) -> str:
        """What the shop owner is told when they asked for `wanted` ads and fewer are left."""
        if self.left == 0:
            return self.sentence()
        if self.left == 1:
            return f"You have {_ads(1, free=self.free_left == 1)} left, so pick one, not {wanted}."
        return (
            f"You have {_ads(self.left, free=self.left == self.free_left)} left, "
            f"so pick up to {self.left}, not {wanted}."
        )


class AccountPaused(Exception):
    """The chat's owner has cost their ceiling: nothing new that costs money starts for them."""

    def __init__(self, state: ChatLimit) -> None:
        super().__init__(state.sentence())
        self.state = state

    def response_body(self) -> dict[str, Any]:
        return {
            "detail": self.state.sentence(),
            "code": "account_paused",
            "ad_limit": self.state.as_json(),
        }


class LimitReached(Exception):
    """The chat's owner can't start that many ads here."""

    def __init__(self, state: ChatLimit, detail: str) -> None:
        super().__init__(detail)
        self.state = state
        self.detail = detail

    def response_body(self) -> dict[str, Any]:
        return {"detail": self.detail, "code": "ad_limit", "ad_limit": self.state.as_json()}


@dataclass(frozen=True)
class _Account:
    since: datetime
    # How many counted ads used free ads (not a month's).
    counted: int
    free_ads: int
    # When the account's open ask for more ads was made, or None when it has none.
    asked_at: datetime | None
    # The account's month of the founding offer now, and its ads left.
    month: Any = None
    month_left: int = 0
    # Ads counted against months, which the free and added arithmetic leaves out.
    month_ads: int = 0


def free_ads(user: User) -> int:
    """How many free ads the account has in total: NEW_ACCOUNT_FREE_ADS until staff change it."""
    found = AdAllowance.objects.filter(user=user).values_list("free_ads", flat=True).first()
    return NEW_ACCOUNT_FREE_ADS if found is None else found


def _account(user: User, since: datetime) -> _Account:
    from jobs.models import Job

    from . import founding_offer

    counted = Job.with_dropped.filter(session__owner=user, counted_at__gte=since)
    asked_at = (
        MoreAdsAsk.objects.filter(user=user, answered_at=None)
        .values_list("asked_at", flat=True)
        .first()
    )
    month = founding_offer.month(user)
    month_left = 0
    if month is not None:
        used = counted.filter(
            month_ad=True, counted_at__gte=month.starts_at, counted_at__lt=month.ends_at
        ).count()
        month_left = max(0, month.of - used)
    return _Account(
        since=since,
        counted=counted.filter(month_ad=False).count(),
        free_ads=free_ads(user),
        asked_at=asked_at,
        month=month,
        month_left=month_left,
        month_ads=counted.filter(month_ad=True).count(),
    )


def _left(account: _Account) -> int:
    """The account's free ads left: a lowered number never goes below none."""
    return max(0, account.free_ads - account.counted)


def spent(user: User) -> Decimal:
    """What the account's paid model calls have cost since the limit was turned on. A copied
    chat's calls keep their old times, before the copy was made, so they aren't counted
    twice."""
    from gateway.models import ModelCall

    since = limit_from()
    if since is None:
        return Decimal(0)
    total: Decimal | None = (
        ModelCall.objects.filter(session__owner=user, created_at__gte=since)
        .filter(created_at__gte=F("session__created_at"))
        .aggregate(cost=Sum("cost_usd"))["cost"]
    )
    return total or Decimal(0)


def allowed(user: User) -> int:
    """How many ads the account is allowed for the money stop: its free ads and the ads of
    every month of the founding offer it has begun."""
    from . import founding_offer

    return free_ads(user) + founding_offer.ads_begun(user)


def ceiling(user: User) -> Decimal:
    """What the account may cost before it is paused: DOLLARS_PER_AD per ad it is allowed."""
    return DOLLARS_PER_AD * allowed(user)


def paused(user: User) -> bool:
    """Whether a limited account has cost its ceiling. An account staff lowered to no ads
    has no ceiling to reach: it is out of ads, not paused."""
    return limited(user) and _past(spent(user), user)


def _past(cost: Decimal, user: User) -> bool:
    return allowed(user) > 0 and cost >= ceiling(user)


def _state(user: User, since: datetime, memo: dict[Any, Any] | None) -> ChatLimit:
    from . import founding_offer

    key = (user.pk, since)
    if memo is not None and key in memo:
        account, is_paused, offer = memo[key]
    else:
        account, is_paused = _account(user, since), _past(spent(user), user)
        offer = founding_offer.offer_for(user)
        if memo is not None:
            memo[key] = (account, is_paused, offer)
    free_left = _left(account)
    month = account.month
    return ChatLimit(
        left=account.month_left + free_left,
        free_left=free_left,
        asked=account.asked_at is not None,
        paused=is_paused,
        free_ads=account.free_ads,
        download_open=founding_offer.download_open(offer),
        month_left=account.month_left,
        month=None
        if month is None
        else {
            "kind": month.kind,
            "left": account.month_left,
            "of": month.of,
            "ends_at": month.ends_at.isoformat().replace("+00:00", "Z"),
        },
        offer=offer,
        offer_on=founding_offer.is_on(),
    )


def state(session: Session, *, memo: dict[Any, Any] | None = None) -> ChatLimit | None:
    """What the chat's owner may still start in it, or None when the chat isn't limited (the
    limit is off, the owner is staff, or nobody owns it). The owner's, not the viewer's. A
    list of chats passes one `memo` so each account is read once."""
    owner = session.owner
    return None if owner is None else for_account(owner, memo=memo)


def for_account(user: User, *, memo: dict[Any, Any] | None = None) -> ChatLimit | None:
    """What `user` may still start, in any of their chats, or None when they aren't limited
    (the limit is off, or they are staff or the machine key). The chat list's free-ads meter
    reads it before any chat is open."""
    since = limit_from()
    if since is None or not limited(user):
        return None
    return _state(user, since, memo)


def _lock(user: User) -> None:
    """Locks the account's row until the caller's transaction ends."""
    User.objects.select_for_update().filter(pk=user.pk).first()


def _locked_state(session: Session) -> ChatLimit | None:
    """state(), with the owner's account row locked until the caller's transaction ends, so
    two chats can't both take the last ad."""
    owner = session.owner
    if owner is None or not limited(owner):
        return None
    _lock(owner)
    return state(session)


def check(session: Session, wanted: int) -> None:
    """Refuse, before anything is made, when the chat's owner can't start `wanted` more ads
    in it. Call inside a transaction: the account stays locked until it ends."""
    limit = _locked_state(session)
    if limit is not None and wanted > limit.left:
        raise LimitReached(limit, limit.too_many(wanted))


def count(job: Job) -> None:
    """Count `job` against its chat's owner, or refuse when they have no ad left to start in
    that chat. An ad already counted always passes; nothing is counted while the chat isn't
    limited. Call inside a transaction."""
    if job.counted_at is not None:
        return
    limit = None if job.session is None else _locked_state(job.session)
    if limit is None:
        return
    if limit.left <= 0:
        raise LimitReached(limit, limit.sentence())
    job.counted_at = timezone.now()
    # The account's month is used before its free and added ads.
    job.month_ad = limit.month_left > 0
    type(job).with_dropped.filter(pk=job.pk).update(
        counted_at=job.counted_at, month_ad=job.month_ad
    )


def refuse_if_paused(session: Session, actor: User) -> None:
    """Refuse an owner action that can lead to a new model call while the chat's owner is
    paused (AccountPaused). Staff, who are never limited, may still act in any chat."""
    if actor.is_staff:
        return
    limit = state(session)
    if limit is not None and limit.paused:
        raise AccountPaused(limit)


class TooManyChats(Exception):
    """CHATS_AT_ONCE other chats of the chat's owner are working, so this one can't start."""

    # The words are the app owner's (ticket #1561): change "Two" with CHATS_AT_ONCE.
    detail = (
        "Two of your chats are making ads right now. This one can start when one of them finishes."
    )

    def response_body(self) -> dict[str, Any]:
        return {"detail": self.detail, "code": "chats_at_once"}


def refuse_if_too_many_chats(session: Session, actor: User) -> None:
    """Refuse an owner action that would start `session` while CHATS_AT_ONCE other chats of
    its owner are working (TooManyChats). A chat already working goes on taking its owner's
    actions; staff, and owners who aren't limited, are never refused. Call under
    hold_one_at_a_time_lock, so two chats started at the same moment look one after the other."""
    owner = session.owner
    if actor.is_staff or not limited(owner):
        return
    from agents.tasks import working_chats
    from chat.models import Session as Chat

    working = set(working_chats(Chat.objects.filter(owner=owner)).values_list("pk", flat=True))
    if session.pk not in working and len(working) >= CHATS_AT_ONCE:
        raise TooManyChats


def after_model_call(sender: Any, instance: Any, **_: Any) -> None:
    """Hooked to every saved ModelCall: the first time the chat owner's spending reaches the
    ceiling, staff get one email (emails.py:_staff_addresses), sent by the worker. The
    ceiling it was sent for is kept (MoneyStopMail), so no second email goes until staff raise
    the account's free ads above it and the new ceiling is reached too. The model call is
    already paid for, so a failure here is logged and never fails its save."""
    try:
        _claim_money_stop_mail(instance)
    except Exception:
        logger.exception("Couldn't check the money stop after model call %s", instance.pk)


def _claim_money_stop_mail(call: Any) -> None:
    since = limit_from()
    if not call.cost_usd or call.session_id is None or since is None:
        return
    from chat.models import Session

    chat = Session.objects.select_related("owner").filter(pk=call.session_id).first()
    owner = None if chat is None else chat.owner
    if owner is None or not limited(owner) or not paused(owner):
        return
    number = free_ads(owner)
    with transaction.atomic():
        mail, made = MoneyStopMail.objects.select_for_update().get_or_create(
            user=owner, defaults={"for_free_ads": number}
        )
        # Again only once the ceiling was raised above the one it was sent for, or the limit
        # turned on again later.
        claimed = made or number > mail.for_free_ads or mail.sent_at < since
        if not made and claimed:
            mail.for_free_ads = number
            mail.save(update_fields=["for_free_ads", "sent_at"])
    if claimed:
        from .tasks import mail_money_stop

        transaction.on_commit(partial(mail_money_stop.delay, owner.pk), robust=True)


def ads_started(user: User) -> int:
    """The account's ads counted since the limit was turned on, dropped ones too."""
    since = limit_from()
    if since is None:
        return 0
    account = _account(user, since)
    return account.counted + account.month_ads


def mail_staff(owner: User) -> None:
    """Emails staff that `owner` reached the money limit."""
    from .emails import send_to_staff

    people = f"{settings.PUBLIC_APP_URL.rstrip('/')}/people"
    send_to_staff(
        subject=f"{owner.email} reached the money limit",
        lines=[
            f"{owner.email} has reached the money limit and is paused: nothing new that costs "
            "money starts for them until you add ads.",
            f"Spent: ${spent(owner):.2f}",
            f"Limit: ${ceiling(owner):.2f}",
            f"Ads started: {ads_started(owner)}",
            f"Change its free ads on Free ads and cards: {people}",
        ],
    )


def ask(user: User, session: Session) -> tuple[MoreAdsAsk, bool]:
    """The account's open ask for more ads, made now from `session` when it has none; and
    whether it was made now."""
    with transaction.atomic():
        # Lock the account so two taps at once make one ask.
        _lock(user)
        open_ask = MoreAdsAsk.objects.filter(user=user, answered_at=None).first()
        if open_ask is not None:
            return open_ask, False
        return MoreAdsAsk.objects.create(user=user, session=session), True


class CantLower(Exception):
    """The account's free ads can't go below the free ads it has already started."""

    detail = "This account has already started that many free ads."


def change_free_ads(user: User, by: Literal[1, -1]) -> None:
    """Staff change the account's free ads by `by` (+1 or -1), for any chat. A rise answers its
    open ask. The number never goes below the free ads it has started (CantLower): lower would
    change nothing. Each of its chats tells the Producer the new count on its next turn."""
    from chat.models import Session

    with transaction.atomic():
        _lock(user)
        number = free_ads(user)
        if by < 0:
            started = _account(user, limit_from() or _EVER).counted
            if number + by < started:
                raise CantLower
        AdAllowance.objects.update_or_create(user=user, defaults={"free_ads": number + by})
        if by > 0:
            MoreAdsAsk.objects.filter(user=user, answered_at=None).update(
                answered_at=timezone.now()
            )
        Session.objects.filter(owner=user).update(ads_count_changed=True)


@dataclass(frozen=True)
class Person:
    """One account as staff see it on People."""

    user: User
    ads_started: int
    # What the account can still start, in any chat: its free ads and month ads left.
    ads_left: int
    # Its free ads in total, and how many of them it has started.
    free_ads: int
    free_used: int
    spent: Decimal
    ceiling: Decimal
    paused: bool
    asked_at: datetime | None
    # The account's card for the founding offer (accounts/founding_offer.py:card_state).
    card: dict[str, Any] | None = None
    # The shop its own link was made for; blank for an account with no such link.
    shop: str = ""
    # What the account pays for the founding offer, or None while the offer is off.
    price: founding_offer.Price | None = None


def person(user: User) -> Person:
    account = _account(user, limit_from() or _EVER)
    cost, ceiling_usd = spent(user), ceiling(user)
    from . import founding_offer

    return Person(
        user=user,
        ads_started=account.counted + account.month_ads,
        ads_left=account.month_left + _left(account),
        free_ads=account.free_ads,
        free_used=account.counted,
        spent=cost,
        ceiling=ceiling_usd,
        paused=limited(user) and _past(cost, user),
        asked_at=account.asked_at,
        card=founding_offer.card_state(user),
        shop=link.shop_name if (link := getattr(user, "shop_link", None)) else "",
        price=founding_offer.price_of(user) if founding_offer.is_on() else None,
    )


def people() -> list[Person]:
    """Every account that is not staff: those with an open ask first (newest ask first),
    then the newest accounts."""
    users = User.objects.filter(is_staff=False).select_related("shop_link")
    rows = [person(user) for user in users.order_by("-date_joined")]
    asked = sorted((row for row in rows if row.asked_at), key=lambda row: row.asked_at or _EVER)
    return [*reversed(asked), *(row for row in rows if row.asked_at is None)]


def locked_state(session: Session) -> ChatLimit | None:
    """state(), with the owner's account locked until the caller's transaction ends: for a
    caller that decides how many ads to start before counting them. Call inside a
    transaction."""
    return _locked_state(session)
