"""Staff's Connections page, and Instantly telling us about a new reply (spec #2012)."""

import re
from typing import Any
from uuid import UUID

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import Count
from django.shortcuts import get_object_or_404
from rest_framework import permissions, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from . import gmail, instantly, mailboxes, tasks
from .models import Mailbox


class Connections(APIView):
    """GET /api/outreach/connections/: the mailboxes AdForge reads and answers shops in."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        mailbox = mailboxes.instantly_mailbox()
        state = instantly.state()
        return Response(
            {
                "instantly": {
                    "connected": state.connected,
                    "problem": state.problem,
                    "inboxes": state.inboxes,
                    "campaigns": state.campaigns,
                    "last_checked_at": mailbox.last_checked_at,
                    "threads": mailbox.threads.count(),
                },
                "gmail": [
                    _gmail_row(one)
                    for one in mailboxes.connected_gmail()
                    .annotate(followed=Count("threads"))
                    .order_by("pk")
                ],
            }
        )


def gmail_problem(mailbox: Mailbox) -> str:
    """Why this Gmail account is not read; blank when it is."""
    if not mailbox.app_password():
        return "Its app password can't be read any more. Connect it again."
    return mailbox.problem


def not_read() -> list[str]:
    """One sentence for each connected Gmail account whose replies don't come in. From the
    database alone: it is asked every minute."""
    return [
        f"{one.address} is not being read. {problem}"
        for one in mailboxes.connected_gmail().order_by("pk")
        if (problem := gmail_problem(one))
    ]


def _gmail_row(mailbox: Mailbox) -> dict[str, Any]:
    """What Connections shows of a Gmail account: never its app password. `mailbox` carries
    `followed`, the number of its threads."""
    problem = gmail_problem(mailbox)
    return {
        "id": mailbox.pk,
        "address": mailbox.address,
        "connected": not problem,
        "problem": problem,
        "last_checked_at": mailbox.last_checked_at,
        "threads": getattr(mailbox, "followed", 0),
    }


class GmailAccounts(APIView):
    """POST /api/outreach/gmail/ {address, password}: connect a Gmail account by its app
    password, or connect it again. The password is never answered back; Sentry
    blanks a field or variable called `password`, so it is kept in nothing else."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request) -> Response:
        if not isinstance(request.data, dict):
            return Response(status=status.HTTP_400_BAD_REQUEST)
        address = str(request.data.get("address") or "").strip().lower()
        password = "".join(str(request.data.get("password") or "").split())
        try:
            validate_email(address)
            address.encode("ascii")
        except ValidationError, UnicodeEncodeError:
            return _refused("Type the whole Gmail address.")
        # Google shows it as four groups of four letters; the spaces don't count.
        if not re.fullmatch(r"[a-zA-Z]{16}", password):
            return _refused("An app password is 16 letters. Copy the whole one from Google.")
        try:
            mailboxes.connect_gmail(address, password)
        except gmail.GmailError as error:
            return _refused(str(error))
        return Response(status=status.HTTP_204_NO_CONTENT)


def _refused(words: str) -> Response:
    return Response({"detail": words}, status=status.HTTP_400_BAD_REQUEST)


class GmailAccount(APIView):
    """DELETE /api/outreach/gmail/<id>/: remove a Gmail account and its app password."""

    permission_classes = [permissions.IsAdminUser]

    def delete(self, request: Request, mailbox_id: int) -> Response:
        mailboxes.remove_gmail(get_object_or_404(mailboxes.connected_gmail(), pk=mailbox_id))
        return Response(status=status.HTTP_204_NO_CONTENT)


class InstantlyReplies(APIView):
    """POST /api/outreach/instantly-replies/: Instantly says a shop replied. No sign-in and no
    CSRF: the secret in the header, given to Instantly when we registered (instantly.py:
    keep_webhook), is what lets it in. Only the email's id is taken from the call; the email
    itself is read from Instantly."""

    permission_classes = [permissions.AllowAny]
    authentication_classes: list[type] = []

    def post(self, request: Request) -> Response:
        if not instantly.is_from_instantly(request.headers.get(instantly.WEBHOOK_HEADER, "")):
            return Response(status=status.HTTP_403_FORBIDDEN)
        said = request.data if isinstance(request.data, dict) else {}
        try:
            email_id = UUID(str(said.get("email_id")))
        except ValueError:
            # Nothing to look up by: the next check, at most 30 seconds away, finds it.
            return Response(status=status.HTTP_204_NO_CONTENT)
        tasks.take_in_instantly_email.delay(str(email_id))
        return Response(status=status.HTTP_204_NO_CONTENT)
