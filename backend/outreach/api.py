"""The outreach's addresses (spec #2012): the shop's own page behind its link, and staff's
pages.

The shop's page (`/start/<token>`, ticket #2016) is public, no sign-in. Reading it changes
nothing; opening it signs the browser into the account the link made, once there is one."""

from typing import Any

from django.contrib import auth
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import permissions, serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts.api import ThrottlePostsOnly, account_body, check_csrf
from accounts.auth import signed_in
from activity import recording, staff_looks
from activity.models import Row
from chat.api import NotSent
from chat.models import Session
from jobs.product_page_finder import NotOpened, product_at

from . import drafts, shop_links, sorting, writing
from .models import (
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopLink,
    WritingRules,
)

CANNOT_OPEN = "We couldn't open that page. Check the link and try again."
ALREADY_STARTED = "Your ad has already started. Reload the page to see it."
EMAIL_TAKEN = "That email already has an AdForge account."
TAKEN_OVER = "This account has its own password now. Sign in to open it."
PRODUCT_CHANGED = "The product changed. Check it's the right one, then press Make my ad again."
NO_PRODUCT = "Paste the link to your product's page first."
STAFF = (
    "You're signed in as staff, so this link doesn't sign you in as the shop. "
    "Open it in a private window to use it."
)
STAFF_BROWSER = (
    "This browser has been used by AdForge staff, so it can't start the shop's ad. "
    "Open the link in a private window to use it."
)


def _page(link: ShopLink) -> dict[str, Any]:
    """What the page shows before the shop has started."""
    return {
        "state": "ready",
        "shop": link.shop_name,
        "email": link.email,
        "product": {
            "search": shop_links.search_state(link),
            "page": link.product_page,
            "name": link.product_name,
            "photo": link.product_photo,
        },
    }


def _signed_in(request: Request, account: User, session: Session | None) -> Response:
    """Signs the browser into the account the link made, and says which session to show."""
    if auth.get_user(request._request) != account:
        auth.login(request._request, account)
    return Response(
        {
            "state": "in",
            "account": account_body(account),
            "session": str(session.pk) if session else None,
        }
    )


def _refused(code: str, detail: str) -> Response:
    return Response({"code": code, "detail": detail}, status=status.HTTP_409_CONFLICT)


def _viewer(request: Request) -> str:
    """The browser's viewer id, the one it has on shared videos' pages."""
    return recording.viewer_id(
        request.data.get("viewer") if isinstance(request.data, dict) else None
    )


class _ShopLinkView(ThrottlePostsOnly, APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "shop-link"

    def handle_exception(self, exc: Exception) -> Response:
        return super().handle_exception(Http404() if isinstance(exc, shop_links.NotOpen) else exc)


@method_decorator(ensure_csrf_cookie, name="dispatch")
class ShopPage(_ShopLinkView):
    """GET /api/shop-links/<token>/: what the page shows, asked again while the product is
    being found. It records nothing and signs nobody in."""

    def get(self, request: Request, token: str) -> Response:
        link = shop_links.opened(token)
        if link.account is not None:
            return Response({"state": "started"})
        return Response(_page(link))


class OpenShopLink(_ShopLinkView):
    """POST /api/shop-links/<token>/open/: the page was opened in a browser. Recorded, except
    for staff's own looks; once the shop has started it signs the browser in, unless the
    account is its email's owner's by now. A browser signed in as staff stays staff."""

    def post(self, request: Request, token: str) -> Response:
        check_csrf(request)
        link = shop_links.opened(token)
        # A shop on an address staff used is not marked as staff's here: it couldn't start.
        viewer = _viewer(request)
        if not (
            staff_looks.is_staff_look(request._request, "") or staff_looks.is_staff_viewer(viewer)
        ):
            ShopLink.objects.filter(pk=link.pk, opened_at=None).update(opened_at=timezone.now())
            recording.record(
                Row.Kind.LINK_OPENED,
                shop_link=link,
                user_agent=request.headers.get("User-Agent", ""),
                viewer=viewer,
            )
        if link.account is None:
            return Response(_page(link))
        if recording.viewer_is_staff(request._request):
            return Response({"state": "staff", "detail": STAFF})
        if link.taken_over:
            return Response({"state": "sign_in", "detail": TAKEN_OVER})
        return _signed_in(request, link.account, shop_links.newest_session(link.account))


class PastedLinkSerializer(serializers.Serializer[None]):
    page = serializers.CharField(max_length=shop_links.LINK_LENGTH)

    def validate_page(self, page: str) -> str:
        return page if "://" in page else f"https://{page}"


class ShopLinkProduct(_ShopLinkView):
    """POST /api/shop-links/<token>/product/: the shop pasted another product's page. Answers
    the page as it now is, with that product's name and photo."""

    def post(self, request: Request, token: str) -> Response:
        check_csrf(request)
        shop_links.opened(token)  # Nothing is fetched for a link that is off.
        given = PastedLinkSerializer(data=request.data)
        if not given.is_valid():
            return _refused("no_page", CANNOT_OPEN)
        try:
            product = product_at(given.validated_data["page"])
            return Response(_page(shop_links.set_product(token, product)))
        except NotOpened:
            return _refused("no_page", CANNOT_OPEN)
        except shop_links.AlreadyStarted:
            return _refused("started", ALREADY_STARTED)


class StartSerializer(serializers.Serializer[None]):
    # The email becomes the username, which holds at most 150 characters.
    email = serializers.EmailField(max_length=150)
    # As it was typed, so often not an email at all ("sara@gmailcom").
    other_email = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=254
    )
    product_page = serializers.CharField(max_length=shop_links.LINK_LENGTH)


class StartFromShopLink(_ShopLinkView):
    """POST /api/shop-links/<token>/start/: Make my ad."""

    def post(self, request: Request, token: str) -> Response:
        check_csrf(request)
        if recording.viewer_is_staff(request._request):
            return _refused("staff", STAFF)
        # Staff get this link from a shared video's page too (activity/shared_question.py).
        if staff_looks.is_staff_viewer(_viewer(request)):
            return _refused("staff", STAFF_BROWSER)
        given = StartSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        try:
            started = shop_links.start(token, **given.validated_data)
        except shop_links.EmailTaken:
            return _refused("email_taken", EMAIL_TAKEN)
        except shop_links.TakenOver:
            return _refused("sign_in", TAKEN_OVER)
        except shop_links.ProductChanged:
            return _refused("product_changed", PRODUCT_CHANGED)
        except shop_links.NoProduct:
            return _refused("no_product", NO_PRODUCT)
        except NotSent as refused:
            return _refused("not_sent", str(refused))
        return _signed_in(request, started.account, started.session)


class Writing(APIView):
    """GET and PUT /api/outreach/writing/: the four boxes of "How I write to shops" and the
    two switches. PUT {"boxes": {kind: text}} saves the boxes it names, all or
    none, and is refused when the automatic reply would lose the shop's link."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(
            {
                "boxes": {kind: writing.writing_rules(kind).text for kind in WritingRules.Kind},
                "automatic_reply_on": OutreachSettings.current().automatic_reply_on_since
                is not None,
                "ad_by_itself_on": OutreachSettings.current().automatic_ads_on_since is not None,
                "drafts_waiting": drafts.written().count(),
                "drafts_edited": drafts.written().filter(edited_at__isnull=False).count(),
            }
        )

    def put(self, request: Request) -> Response:
        boxes = request.data.get("boxes") if isinstance(request.data, dict) else None
        if not isinstance(boxes, dict) or not all(
            kind in WritingRules.Kind.values and isinstance(text, str)
            for kind, text in boxes.items()
        ):
            return Response({"detail": "Give the boxes and their words."}, status=400)
        try:
            with transaction.atomic():
                for kind, text in boxes.items():
                    rules = writing.writing_rules(WritingRules.Kind(kind))
                    rules.text = text.replace("\r\n", "\n").strip()
                    rules.clean()
                    rules.save()
        except ValidationError as refused:
            return Response({"detail": " ".join(refused.messages)}, status=400)
        return self.get(request)


class AutomaticReply(APIView):
    """POST /api/outreach/automatic-reply/ {"on": true|false}: its switch, for the whole app.
    Replies that came before it was turned on are never answered by it."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request) -> Response:
        on = _on_or_off(request)
        row = OutreachSettings.current()
        if on != (row.automatic_reply_on_since is not None):
            row.automatic_reply_on_since = timezone.now() if on else None
            row.save(update_fields=["automatic_reply_on_since"])
        return Response({"on": on})


class AdByItself(APIView):
    """POST /api/outreach/ad-by-itself/ {"on": true|false}: the switch of making the ad by
    itself (automatic_ads.py), for the whole app. The ads are made in the chats of whoever turns
    it on."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request) -> Response:
        on = _on_or_off(request)
        row = OutreachSettings.current()
        if on != (row.automatic_ads_on_since is not None):
            row.automatic_ads_on_since = timezone.now() if on else None
            row.automatic_ads_by = signed_in(request) if on else None
            row.save(update_fields=["automatic_ads_on_since", "automatic_ads_by"])
        return Response({"on": on})


def _on_or_off(request: Request) -> bool:
    on = request.data.get("on") if isinstance(request.data, dict) else None
    if not isinstance(on, bool):
        raise serializers.ValidationError({"detail": "Give true or false."})
    return on


class MessagePile(APIView):
    """POST /api/outreach/messages/<id>/pile/ {"pile"}: staff put a shop's reply in another
    pile (sorting.py:move). It sends nothing."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request, message_id: int) -> Response:
        message = get_object_or_404(
            OutreachMessage, pk=message_id, sender=OutreachMessage.Sender.SHOP
        )
        pile = request.data.get("pile") if isinstance(request.data, dict) else None
        if pile not in OutreachThread.Pile.values or pile == OutreachThread.Pile.NOT_SORTED:
            return Response({"detail": "Give one of the four piles."}, status=400)
        sorting.move(message, OutreachThread.Pile(pile))
        # To send asks for its rows right after this.
        drafts.keep_thread(message.thread_id)
        return Response(status=status.HTTP_204_NO_CONTENT)
