"""Whether a chat waits on its shop owner (spec #1377): nothing runs for it, the owner's Pause
isn't showing, and something is left for them to answer or an ad is unfinished. Code works it
out, so the page can say "Waiting for your answer" whatever the agent wrote.

Each fact is read inside one query over sessions, so the chat list answers for every chat at
once. The Nudge reads the facts that ask the owner something from here too (asks_the_owner)."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.db.models import Exists, JSONField, OuterRef, QuerySet, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from agents.models import AUTOMATIC_PAGE_CALL, ToolCall
from jobs import notices
from jobs.models import Job, PlanCard, ProducedItem, Product, ProductPhoto

from . import messages
from .models import Message, Session
from .session_copy import running_steps, watching_page_videos

# Only chats with a message this recent can be marked waiting in the chat list.
LISTED_FOR = timedelta(hours=24)

_ASKS = ("card_open", "panel_wanted", "no_product_photo")


def _with_asks(sessions: QuerySet[Session]) -> QuerySet[Session]:
    """`sessions` with what each asks of the owner: an open Ideas card, the page panel, a
    read page without a product photo, and the product's notices with the time the owner last
    wrote, to find an unanswered request among them."""
    product = Product.objects.filter(session=OuterRef("pk"))
    spoke = Message.objects.filter(session=OuterRef("pk"), role=Message.Role.USER).order_by("-seq")
    return sessions.annotate(
        card_open=Exists(
            PlanCard.objects.filter(session=OuterRef("pk"), answered_at=None, replaced_at=None)
        ),
        panel_wanted=messages.page_panel_wanted_in(OuterRef("pk")),
        no_product_photo=Exists(
            product.exclude(page_text="").exclude(
                Exists(
                    ProductPhoto.objects.filter(
                        product=OuterRef("pk"), from_video=None, from_customer=False
                    )
                )
            )
        ),
        product_warnings=Subquery(product.values("warnings")[:1], output_field=JSONField()),
        owner_spoke_at=Coalesce(Subquery(spoke.values("created_at")[:1]), "created_at"),
    )


def _asked(row: dict[str, Any], since: datetime) -> bool:
    return any(row[ask] for ask in _ASKS) or notices.asked_since(
        row["product_warnings"] or [], since
    )


def asks_the_owner(session: Session, since: datetime) -> bool:
    """Whether something in `session` waits for the owner's answer: an open Ideas card, the
    page panel, a request in the product's notices since `since`, or a read page without a
    product photo."""
    row = (
        _with_asks(Session.objects.filter(pk=session.pk)).values(*_ASKS, "product_warnings").first()
    )
    return row is not None and _asked(row, since)


def wants_more_than_words(session: Session) -> str:
    """What the chat asks for that no typed answer gives, in words, or ""."""
    row = _with_asks(Session.objects.filter(pk=session.pk)).values(*_ASKS).first()
    if row is None:
        return ""
    if row["panel_wanted"]:
        return "the product page to be pasted"
    return "a product photo" if row["no_product_photo"] else ""


def waiting(sessions: QuerySet[Session]) -> set[UUID]:
    """The ids of the chats among `sessions` that wait on the owner, in one query."""
    idle = (
        sessions.filter(producer_running=False, paused_at=None)
        .exclude(Exists(running_steps(OuterRef("pk"))))
        .exclude(Exists(watching_page_videos(OuterRef("pk"), queued=True)))
        .exclude(
            Exists(
                ToolCall.objects.filter(
                    session=OuterRef("pk"),
                    call_id__startswith=AUTOMATIC_PAGE_CALL,
                    finished_at__isnull=True,
                )
            )
        )
    )
    unfinished = Job.objects.filter(session=OuterRef("pk"), dropped_at=None).exclude(
        Exists(ProducedItem.objects.filter(job=OuterRef("pk"), kind=ProducedItem.Kind.FINISHED_AD))
    )
    rows = (
        _with_asks(idle)
        .annotate(unfinished_ad=Exists(unfinished))
        .values(
            "pk", "on_hold_since", "unfinished_ad", *_ASKS, "product_warnings", "owner_spoke_at"
        )
    )
    return {
        row["pk"]
        for row in rows
        if row["on_hold_since"] is not None
        or row["unfinished_ad"]
        or _asked(row, row["owner_spoke_at"])
    }


def is_waiting(session: Session) -> bool:
    """Whether `session` waits on the owner, as the database has it now."""
    return session.pk in waiting(Session.objects.filter(pk=session.pk))


def listed_waiting(sessions: Iterable[Session]) -> set[UUID]:
    """The chats among `sessions` the chat list marks waiting: only those with a message in the
    last LISTED_FOR, so older chats stay quiet and the list reads few rows."""
    recent = Message.objects.filter(
        session=OuterRef("pk"), created_at__gte=timezone.now() - LISTED_FOR
    )
    ids = [session.pk for session in sessions]
    return waiting(Session.objects.filter(pk__in=ids).filter(Exists(recent)))
