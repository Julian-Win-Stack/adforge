"""Staff's Connections page, and Instantly telling us about a new reply (spec #2012)."""

from uuid import UUID

from rest_framework import permissions, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from . import instantly, mailboxes, tasks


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
                }
            }
        )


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
