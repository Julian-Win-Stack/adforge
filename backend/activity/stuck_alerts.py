"""Stuck alerts (spec #1830): one plain email to staff for each incident where a shop owner
gets stuck, soon after it starts, so the app owner can help before they leave. Nothing the
shop sees changes.

Every alert goes through `send`: it claims an `activity.models.Mailed` row so it goes once,
holds it back when STUCK_ALERTS is off or 20 already went today (Pacific), and emails staff.
`send_due` runs every minute from Celery beat (activity/tasks.py) and finds the incidents
read from what the app already saved: the agent stopped (A1), no answer (A2), picked ads very
late (A3), the page or product photo not fixed (A5), a failed click, send or video (A6), the
out-of-ads box seen (A7). The money refusals (A4, `out_of_money`) and the sign-up emails that
could not go (A8, `mail_not_sent`) are sent where they happen. The app being down (A9) is the
health page's (activity/health.py), which an outside checker opens."""

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from accounts.emails import send_to_staff
from chat import messages
from chat.ads_wait import ads_wait, latest_round
from chat.models import MarkedVideo, Message, Session
from chat.owner_waiting import asks_the_owner
from jobs import notices
from jobs.models import PlanCard, Product, ProductPhoto

from . import timeline
from .models import Mailed, Row

logger = logging.getLogger(__name__)

PACIFIC = ZoneInfo("America/Los_Angeles")

STOPPED = "stuck_stopped"
NO_ANSWER = "stuck_no_answer"
LATE = "stuck_late"
OUT_OF_MONEY = "out_of_money"
PAGE = "stuck_page"
FAILED = "stuck_failed"
OUT_OF_ADS = "stuck_out_of_ads"
MAIL = "stuck_mail"
KINDS = (STOPPED, NO_ANSWER, LATE, OUT_OF_MONEY, PAGE, FAILED, OUT_OF_ADS, MAIL)
# The row that says the minute check's first run is done: before it, every incident already
# due was claimed without sending, so nothing from before the ship goes out.
_FIRST_RUN = "stuck_first_run"

# At most this many stuck emails a Pacific day, all kinds together (Julian, Dec 18 2026).
DAILY_CAP = 20
# An incident that began longer ago than this when it is found is never mailed.
LOOK_BACK = timedelta(hours=24)

STOP_KINDS = (
    notices.PRODUCER_STOPPED.name,
    notices.AD_BLOCKED_BY_FILTER.name,
    notices.CHAT_FULL.name,
)
STOPPED_FOR = timedelta(minutes=5)
UNANSWERED_FOR = timedelta(minutes=10)
UNFIXED_FOR = timedelta(minutes=10)
LATE_BY = timedelta(minutes=15)
# Failed clicks: the first at once, then at most one email per shop this often.
FAILED_EVERY = timedelta(minutes=60)
# What the wait box tells the owner, top of the range, in minutes, by how many ads: it mirrors
# frontend/src/ownerWait.ts:ADS_READY_MINUTES; change both together.
ADS_READY_TOP = {1: 20, 2: 30, 3: 30}
ADS_READY_TOP_MORE = 40
_CUT = 300


def told_top(ads: int) -> int:
    """The top of the range of minutes the wait box told for `ads` picked ads."""
    return ADS_READY_TOP.get(max(ads, 1), ADS_READY_TOP_MORE)


pacific = timeline.pacific


def pacific_day(now: datetime) -> str:
    """The Pacific date of `now`, like "2026-12-18"."""
    return f"{now.astimezone(PACIFIC):%Y-%m-%d}"


def _pacific_midnight(now: datetime) -> datetime:
    local = now.astimezone(PACIFIC)
    return datetime.combine(local.date(), time(), tzinfo=PACIFIC).astimezone(UTC)


def cut(text: str | None, limit: int = _CUT) -> str:
    """`text` on one line, cut to `limit` characters, or "(none)"."""
    flat = " ".join((text or "").split())
    if not flat:
        return "(none)"
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def claim(user: User | None, kind: str, key: str, *, sent: bool, now: datetime) -> bool:
    """Records the alert as handled; False when it was already."""
    try:
        with transaction.atomic():
            Mailed.objects.create(user=user, kind=kind, key=key[:80], sent=sent, at=now)
    except IntegrityError:
        return False
    return True


def sent_today(now: datetime, kinds: Iterable[str] = KINDS) -> int:
    """How many emails of `kinds` (the stuck ones) went since Pacific midnight."""
    return Mailed.objects.filter(
        kind__in=list(kinds), sent=True, at__gte=_pacific_midnight(now), at__lte=now
    ).count()


def send(
    user: User | None,
    kind: str,
    key: str,
    *,
    subject: str,
    lines: list[str],
    now: datetime | None = None,
) -> bool:
    """Emails staff one stuck alert unless (`user`, `kind`, `key`) was handled before. With
    STUCK_ALERTS off, or once DAILY_CAP went today, it is claimed as not sent and never goes
    later. True when it went now."""
    return send_capped(
        user,
        kind,
        key,
        subject=subject,
        lines=lines,
        now=now or timezone.now(),
        switched_on=settings.STUCK_ALERTS,
        kinds=KINDS,
        what="stuck alerts",
    )


def send_capped(
    user: User | None,
    kind: str,
    key: str,
    *,
    subject: str,
    lines: list[str],
    now: datetime,
    switched_on: bool,
    kinds: Iterable[str],
    what: str,
) -> bool:
    """Emails staff once for (`user`, `kind`, `key`), with its own off switch and a cap of
    DAILY_CAP a Pacific day counted over `kinds`. Switched off, or past the cap, it is claimed
    as not sent (past the cap, logged) and never goes later. True when it went now."""
    if not switched_on:
        claim(user, kind, key, sent=False, now=now)
        return False
    if sent_today(now, kinds) >= DAILY_CAP:
        if claim(user, kind, key, sent=False, now=now):
            logger.error(
                "Today's %s %s went already; not sent: %s %s", DAILY_CAP, what, kind, subject
            )
        return False
    if not claim(user, kind, key, sent=True, now=now):
        return False
    send_to_staff(subject=subject, lines=lines)
    return True


def handled(user: User | None, kind: str, key: str) -> bool:
    return Mailed.objects.filter(user=user, kind=kind, key=key[:80]).exists()


@dataclass(frozen=True)
class Incident:
    """One stuck incident the minute check found due: whose, which, since when, and how to
    write its email (only called when it is mailed)."""

    user: User | None
    kind: str
    key: str
    began: datetime
    write: Callable[[], tuple[str, list[str]]]


def send_due(*, now: datetime | None = None) -> None:
    """Mails staff every stuck incident due and not yet handled. On the first run, and for an
    incident that began over LOOK_BACK ago, only claims it, so nothing already past goes."""
    now = now or timezone.now()
    first_run = claim(None, _FIRST_RUN, "", sent=False, now=now)
    for incident in _due(now):
        if handled(incident.user, incident.kind, incident.key):
            continue
        if first_run or incident.began < now - LOOK_BACK:
            claim(incident.user, incident.kind, incident.key, sent=False, now=now)
            continue
        subject, lines = incident.write()
        send(incident.user, incident.kind, incident.key, subject=subject, lines=lines, now=now)


def _due(now: datetime) -> list[Incident]:
    found: list[Incident] = []
    for finder in _FINDERS:
        found += finder(now)
    return found


# The shop's chats the minute check reads: not deleted, of a shop, with a message in the last
# day and a bit, so old chats cost nothing.
def _shop_chats(now: datetime, *, within: timedelta = LOOK_BACK + timedelta(hours=2)) -> Any:
    recent = Message.objects.filter(session=OuterRef("pk"), created_at__gte=now - within)
    return (
        Session.objects.filter(owner__in=timeline.shops(), deleted_at=None)
        .filter(Exists(recent))
        .select_related("owner")
    )


def _at(warning: dict[str, Any]) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(warning.get("at", "")))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _warnings(session: Session, kinds: Iterable[str]) -> list[tuple[datetime, dict[str, Any]]]:
    """The Product's warnings of `kinds`, oldest first, with their times."""
    wanted = set(kinds)
    product = Product.objects.filter(session=session).values_list("warnings", flat=True).first()
    found = [
        (when, warning)
        for warning in product or []
        if warning.get("kind") in wanted and (when := _at(warning)) is not None
    ]
    return sorted(found, key=lambda pair: pair[0])


def _last_agent_at(session: Session, now: datetime) -> datetime | None:
    return (
        session.messages.filter(role=Message.Role.AGENT, created_at__lte=now)
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )


def open_stops(session: Session, now: datetime) -> list[tuple[datetime, dict[str, Any]]]:
    """The stop notices shown since the agent last wrote, oldest first: an open A1 incident."""
    wrote = _last_agent_at(session, now)
    return [
        (when, warning)
        for when, warning in _warnings(session, STOP_KINDS)
        if when <= now and (wrote is None or when > wrote)
    ]


def chat_lines(session: Session, what: list[str]) -> list[str]:
    """An alert's body about a chat: `what` happened, then the shop, the chat, the last thing
    each side said, and links to the chat and the shop's Activity page."""
    owner = session.owner
    assert owner is not None
    base = settings.PUBLIC_APP_URL.rstrip("/")
    said = {
        role: session.messages.filter(role=role, pasted_page=False)
        .exclude(text="")
        .order_by("-seq")
        .values_list("text", "created_at")
        .first()
        for role in (Message.Role.USER, Message.Role.AGENT)
    }

    def last(role: Message.Role, who: str) -> str:
        found = said[role]
        if found is None:
            return f"{who} last said: (none)"
        return f"{who} last said ({pacific(found[1])}): {cut(found[0])}"

    return [
        *what,
        f"Shop: {owner.email or owner.username}",
        f"Chat: {session.name or 'New chat'}",
        last(Message.Role.USER, "The shop"),
        last(Message.Role.AGENT, "The agent"),
        f"The chat: {base}/chats/{session.pk}",
        f"Their activity: {base}/activity/{owner.pk}",
    ]


def _shop(session: Session) -> str:
    owner = session.owner
    assert owner is not None
    return owner.email or owner.username


def _stopped(now: datetime) -> list[Incident]:
    """A1: a shop's chat shows a stop line, the agent hasn't written since, nothing runs, and
    STOPPED_FOR has passed since the newest stop. One incident for every stop since the agent
    last wrote."""
    found: list[Incident] = []
    for session in _shop_chats(now).filter(producer_running=False):
        stops = open_stops(session, now)
        if not stops or now - stops[-1][0] < STOPPED_FOR:
            continue
        began = stops[0][0]
        found.append(
            Incident(
                session.owner,
                STOPPED,
                f"{session.pk}:{began:%Y%m%dT%H%M%S}",
                began,
                _stopped_email(session, stops[-1], now),
            )
        )
    return found


def _stopped_email(
    session: Session, stop: tuple[datetime, dict[str, Any]], now: datetime
) -> Callable[[], tuple[str, list[str]]]:
    def write() -> tuple[str, list[str]]:
        reasons = [
            warning
            for when, warning in _warnings(session, [notices.PRODUCER_GAVE_UP.name])
            if when <= now
        ]
        why = reasons[-1].get("text") if reasons else None
        when, warning = stop
        return f"Stuck: {_shop(session)}, the agent stopped", chat_lines(
            session,
            [
                f"The agent stopped at {pacific(when)} and is still stopped "
                f"{timeline.duration(now - when)} later.",
                f"The shop saw: {cut(warning.get('text'))}",
                f"Why (for us): {cut(why, 600)}",
            ],
        )

    return write


def _no_answer(now: datetime) -> list[Incident]:
    """A2: a shop's newest message (typed, an Ideas card pick or a marked fix; not a pasted
    page) has no agent message nor Ideas card after it UNANSWERED_FOR later, and no stop
    (A1's) came after it. Not for a paused chat."""
    found: list[Incident] = []
    for session in _shop_chats(now).filter(paused_at=None):
        message = (
            session.messages.filter(role=Message.Role.USER, pasted_page=False, created_at__lte=now)
            .order_by("-seq")
            .first()
        )
        if message is None or now - message.created_at < UNANSWERED_FOR:
            continue
        if session.messages.filter(role=Message.Role.AGENT, seq__gt=message.seq).exists():
            continue
        if PlanCard.objects.filter(session=session, created_at__gt=message.created_at).exists():
            continue
        if any(when > message.created_at for when, _ in _warnings(session, STOP_KINDS)):
            continue
        found.append(
            Incident(
                session.owner,
                NO_ANSWER,
                str(message.pk),
                message.created_at,
                _no_answer_email(session, message, now),
            )
        )
    return found


def _no_answer_email(
    session: Session, message: Message, now: datetime
) -> Callable[[], tuple[str, list[str]]]:
    def write() -> tuple[str, list[str]]:
        beat = session.producer_beat_at
        running = "is marked running" if session.producer_running else "is not running"
        beat_line = f"its heartbeat last beat at {pacific(beat)}" if beat else "it never beat"
        what = (
            "an Ideas card pick"
            if message.answers_plan_card_id is not None
            else "a marked fix"
            if MarkedVideo.objects.filter(message=message).exists()
            else "a message"
        )
        return f"Stuck: {_shop(session)}, no answer for 10 minutes", chat_lines(
            session,
            [
                f"The shop sent {what} at {pacific(message.created_at)} and the agent hasn't "
                f"answered in {timeline.duration(now - message.created_at)}.",
                f"They sent: {cut(message.text)}",
                f"The agent {running}; {beat_line}.",
            ],
        )

    return write


def _late(now: datetime) -> list[Incident]:
    """A3: the newest round of picked ads is unfinished LATE_BY past the top of the range the
    wait box told. Not while the chat is paused or on hold, the agent is stopped (A1), or the
    chat asks the owner something."""
    found: list[Incident] = []
    for session in _shop_chats(now).filter(paused_at=None, on_hold_since=None):
        round_ = latest_round(session)
        if round_ is None or round_.finished is not None:
            continue
        top = told_top(len(round_.ads))
        if now < round_.since + timedelta(minutes=top) + LATE_BY:
            continue
        if open_stops(session, now):
            continue
        spoke = (
            session.messages.filter(role=Message.Role.USER)
            .order_by("-seq")
            .values_list("created_at", flat=True)
            .first()
        )
        if asks_the_owner(session, spoke or session.created_at):
            continue
        found.append(
            Incident(
                session.owner,
                LATE,
                f"{session.pk}:{round_.since:%Y%m%dT%H%M%S}",
                round_.since,
                _late_email(session, round_.since, len(round_.ads), top, now),
            )
        )
    return found


def _late_email(
    session: Session, since: datetime, ads: int, top: int, now: datetime
) -> Callable[[], tuple[str, list[str]]]:
    def write() -> tuple[str, list[str]]:
        wait = ads_wait(session) or {}
        stage = wait.get("stage", "unknown")
        done = f", {wait['done']} of {wait['of']} done" if "of" in wait else ""
        low = top - 10
        return f"Stuck: {_shop(session)}, ads late", chat_lines(
            session,
            [
                f"{ads} ad{'s' if ads != 1 else ''} picked at {pacific(since)}; the shop was "
                f"told {low}-{top} minutes. It has been {timeline.duration(now - since)}.",
                f"Stage: {stage}{done}.",
            ],
        )

    return write


def _page(now: datetime) -> list[Incident]:
    """A5: the page panel asks the shop to paste their page, or the read page has no product
    photo, and it is still so UNFIXED_FOR after it began."""
    found: list[Incident] = []
    chats = _shop_chats(now)
    asks = (
        messages.page_panel_asks()
        .filter(session__in=chats, created_at__lte=now - UNFIXED_FOR)
        .select_related("session__owner")
    )
    for ask in asks:
        found.append(_page_incident(ask.session, "page", ask.created_at, ask.text, now))
    photoless = (
        Product.objects.filter(session__in=chats)
        .exclude(page_text="")
        .exclude(
            Exists(
                ProductPhoto.objects.filter(
                    product=OuterRef("pk"), from_video=None, from_customer=False
                )
            )
        )
        .select_related("session__owner")
    )
    for product in photoless:
        session = product.session
        assert session is not None
        # A read page says so in NO_PRODUCT_PHOTO; a pasted page without photos asks for
        # them in PASTE_WANTS_PHOTOS.
        told = _warnings(session, [notices.NO_PRODUCT_PHOTO.name, notices.PASTE_WANTS_PHOTOS.name])
        began, text = (told[-1][0], told[-1][1].get("text")) if told else (session.created_at, "")
        if now - began >= UNFIXED_FOR:
            found.append(_page_incident(session, "photo", began, text, now))
    return found


def _page_incident(
    session: Session, which: str, began: datetime, told: str | None, now: datetime
) -> Incident:
    def write() -> tuple[str, list[str]]:
        problem = "page couldn't be read" if which == "page" else "no product photo"
        return f"Stuck: {_shop(session)}, {problem}", chat_lines(
            session,
            [
                f"Since {pacific(began)} ({timeline.duration(now - began)}): {problem}, and "
                "the shop hasn't fixed it.",
                f"The shop saw: {cut(told)}",
            ],
        )

    return Incident(
        session.owner,
        PAGE,
        f"{session.pk}:{which}:{began:%Y%m%dT%H%M%S}",
        began,
        write,
    )


def out_of_money(service: str, words: str, session: Session | None = None) -> None:
    """A4: our `service` account refused a call for money. Emails staff once a Pacific day per
    account, any chat or none, after the caller's transaction commits."""
    now = timezone.now()
    key = f"{service}:{pacific_day(now)}"
    if handled(None, OUT_OF_MONEY, key):
        return
    lines = [
        f"Our {service} account refused a call for money at {pacific(now)}.",
        f"{service} said: {cut(words)}",
        f"Every chat that needs {service} stops until it is topped up.",
    ]
    owner = session.owner if session is not None else None
    if session is not None and owner is not None:
        base = settings.PUBLIC_APP_URL.rstrip("/")
        lines += [
            f"First seen in: {session.name or 'New chat'} ({owner.email or owner.username})",
            f"The chat: {base}/chats/{session.pk}",
        ]
    lines.append("Later refusals today are not emailed.")
    transaction.on_commit(
        partial(
            send, None, OUT_OF_MONEY, key, subject=f"Out of money: {service}", lines=lines, now=now
        ),
        robust=True,
    )


_WHICH_MAIL = {"confirm": "sign-up confirm", "reset": "password reset"}


def mail_not_sent(which: str, to: str, why: str) -> None:
    """A8: a sign-up confirm or password reset email couldn't be sent (accounts/emails.py).
    Emails staff once a Pacific day, after the caller's transaction commits. If the mail
    server itself fails this fails too; the health page covers that."""
    now = timezone.now()
    key = f"mail:{pacific_day(now)}"
    if handled(None, MAIL, key):
        return
    what = _WHICH_MAIL.get(which, which)
    lines = [
        f"A {what} email to {to} couldn't be sent at {pacific(now)}.",
        f"Why: {cut(why)}",
        "They may not be able to get in. Later failures today are not emailed.",
    ]
    transaction.on_commit(
        partial(
            send,
            None,
            MAIL,
            key,
            subject="Stuck: a sign-up email couldn't be sent",
            lines=lines,
            now=now,
        ),
        robust=True,
    )


# Failed calls that never reach staff: no answer at all (mostly a sleeping tablet with the
# page hidden), signed out, and the ad limit's refusals (A7 and ad_limit.mail_staff tell those).
_QUIET_STATUSES = {0, 401}
_QUIET_CODES = {"ad_limit", "account_paused"}


def _failed(now: datetime) -> list[Incident]:
    """A6: a shop's click or send failed, or one of our videos wouldn't load. The first at
    once, then at most one email per shop each FAILED_EVERY, listing every failure since the
    last one."""
    rows = (
        Row.objects.filter(
            user__in=timeline.shops(),
            kind__in=[Row.Kind.FAILED_CALL, Row.Kind.VIDEO_FAILED],
            at__lte=now,
            at__gt=now - LOOK_BACK,
        )
        .select_related("user", "session")
        .order_by("at", "pk")
    )
    by_shop: dict[int, list[Row]] = {}
    for row in rows:
        said = row.details
        if row.kind == Row.Kind.FAILED_CALL and (
            said.get("status") in _QUIET_STATUSES or said.get("code") in _QUIET_CODES
        ):
            continue
        by_shop.setdefault(row.user_id, []).append(row)  # type: ignore[arg-type]
    found: list[Incident] = []
    for listed in by_shop.values():
        user = listed[0].user
        assert user is not None
        last = Mailed.objects.filter(user=user, kind=FAILED).order_by("-at").first()
        if last is not None:
            if last.at > now - FAILED_EVERY:
                continue
            after = _at({"at": last.key})
            listed = [row for row in listed if after is None or row.at > after]
        if not listed:
            continue
        found.append(
            Incident(
                user, FAILED, listed[-1].at.isoformat(), listed[0].at, _failed_email(user, listed)
            )
        )
    return found


def _failed_email(user: User, rows: list[Row]) -> Callable[[], tuple[str, list[str]]]:
    def write() -> tuple[str, list[str]]:
        base = settings.PUBLIC_APP_URL.rstrip("/")
        email = user.email or user.username
        lines = [f"{email} hit {len(rows)} failure{'s' if len(rows) != 1 else ''} in the app:"]
        for row in rows:
            line = f"{pacific(row.at)}: {cut(timeline.row_words(row), 400)}"
            if row.session is not None:
                line += f" (chat {row.session.name or 'New chat'}: {base}/chats/{row.session_id})"
            lines.append(line)
        lines.append(f"Their activity: {base}/activity/{user.pk}")
        return f"Stuck: {email}, something failed in the app", lines

    return write


def _out_of_ads(now: datetime) -> list[Incident]:
    """A7: a shop's page showed the out-of-ads stop box since the last such email, and the
    shop still can start no ad. Once per shop per allowance (the ads it is allowed), not while
    it has an open ask for more ads or is paused for money: those email staff already."""
    from accounts import ad_limit
    from accounts.models import MoreAdsAsk

    shown = (
        Row.objects.filter(
            user__in=timeline.shops(),
            kind=Row.Kind.OUT_OF_ADS_SHOWN,
            at__lte=now,
            at__gt=now - LOOK_BACK,
        )
        .select_related("user", "session")
        .order_by("at", "pk")
    )
    newest: dict[int, Row] = {}
    for row in shown:
        newest[row.user_id] = row  # type: ignore[index]
    found: list[Incident] = []
    for row in newest.values():
        user = row.user
        assert user is not None
        last = Mailed.objects.filter(user=user, kind=OUT_OF_ADS).order_by("-at").first()
        if last is not None and row.at <= last.at:
            continue
        if MoreAdsAsk.objects.filter(user=user, answered_at=None).exists():
            continue
        state = ad_limit.for_account(user)
        # Staff added ads since, or a month began: the shop isn't stuck any more.
        if state is None or state.paused or state.left > 0:
            continue
        allowed = ad_limit.allowed(user)
        found.append(
            Incident(user, OUT_OF_ADS, str(allowed), row.at, _out_of_ads_email(user, row, allowed))
        )
    return found


def _out_of_ads_email(user: User, row: Row, allowed: int) -> Callable[[], tuple[str, list[str]]]:
    def write() -> tuple[str, list[str]]:
        from accounts import ad_limit, founding_offer

        base = settings.PUBLIC_APP_URL.rstrip("/")
        email = user.email or user.username
        month = founding_offer.month(user)
        plan = (
            "on free ads" if month is None else f"on a month of the founding offer ({month.kind})"
        )
        what = [
            f"{email} saw the out-of-ads box at {pacific(row.at)} and didn't ask for more.",
            f"Ads started: {ad_limit.ads_started(user)} of {allowed} allowed, {plan}.",
            f"Spent: ${ad_limit.spent(user):.2f}",
            f"Add ads on People: {base}/people",
        ]
        session = row.session
        if session is not None and session.owner_id == user.pk and session.deleted_at is None:
            lines = chat_lines(session, what)
        else:
            lines = [*what, f"Their activity: {base}/activity/{user.pk}"]
        return f"Stuck: {email}, out of ads", lines

    return write


_FINDERS: list[Callable[[datetime], list[Incident]]] = [
    _stopped,
    _no_answer,
    _late,
    _page,
    _failed,
    _out_of_ads,
]
