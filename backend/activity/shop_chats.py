"""Staff's Chats tab: every chat of a shop's account, with exactly when the shop last wrote in it,
and all it wrote in one of them. What staff wrote there is marked and never counted as the
shop's (chat/messages.py:staff_sender). An account that is staff's own is apart (OwnAccount)."""

import uuid
from typing import Any

from django.contrib.auth.models import User
from django.db.models import Count, Max, Q
from django.db.models.functions import Coalesce

from chat import messages
from chat.models import Message, Session

from . import timeline
from .models import OwnAccount


def every_chat() -> list[dict[str, Any]]:
    """GET /api/activity/chats/: newest message of the shop first; a chat it wrote nothing in goes
    by its start."""
    by_the_shop = Q(messages__role=Message.Role.USER) & messages.not_by_staff("messages__")
    own = set(OwnAccount.objects.values_list("user_id", flat=True))
    found = (
        Session.objects.filter(owner__in=timeline.shops())
        .select_related("owner")
        .annotate(
            sent=Count("messages", filter=by_the_shop),
            last_at=Max("messages__created_at", filter=by_the_shop),
        )
        .annotate(newest=Coalesce("last_at", "created_at"))
        .order_by("-newest", "pk")
    )
    return [
        {
            "chat": timeline.chat_json(one),
            "account": one.owner_id,
            "email": timeline.email_of(one.owner) if one.owner else "",
            "started_at": one.created_at,
            "last_at": one.last_at,
            "sent": one.sent,
            "own": one.owner_id in own,
        }
        for one in found
    ]


def one_chat(session_id: uuid.UUID) -> list[dict[str, Any]] | None:
    """GET /api/activity/chats/<id>/: all that was written in a shop's chat, oldest first, also what
    the shop took back while it waited, whose words are gone. None when it is no shop's chat."""
    if not Session.objects.filter(pk=session_id, owner__in=timeline.shops()).exists():
        return None
    written = Message.objects.filter(
        session=session_id, role__in=(Message.Role.USER, Message.Role.WITHDRAWN)
    )
    return [_written(one) for one in timeline.counted(written).order_by("seq")]


def _written(message: Message) -> dict[str, Any]:
    line = timeline.message_lines(message)[0]
    if message.role == Message.Role.WITHDRAWN:
        line.label = "Sent, then removed"
    return {
        "id": message.pk,
        "at": message.created_at,
        "what": line.told,
        "text": line.text,
        "by_staff": line.by == "staff",
    }


def mark_own(account: User, own: bool) -> None:
    """This account is mine, or not any more."""
    if own:
        OwnAccount.objects.get_or_create(user=account)
    else:
        OwnAccount.objects.filter(user=account).delete()
