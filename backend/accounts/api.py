"""Signing in and out, invites, the emailed confirm and reset links (spec #1211
behaviour 6-11, ticket #1493), asking for more ads and the staff People page (spec #1535),
and the founding offer: its Offer and Terms pages and a shop's card (spec #1544)."""

import posixpath
from contextlib import suppress
from urllib.parse import unquote

from django.conf import settings
from django.contrib import auth
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser, User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import permissions, serializers, status
from rest_framework.authentication import SessionAuthentication
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle, ScopedRateThrottle
from rest_framework.views import APIView

from activity import founder_video as watched
from activity import recording
from activity.models import Row
from chat.models import Session
from jobs import preview_copy

from . import (
    ad_limit,
    emails,
    first_password,
    founder_video,
    founding_offer,
    pay_link,
    payments,
)
from .auth import signed_in
from .emails import COULD_NOT_SEND, CouldNotSend
from .models import CONFIRM_LIFETIME, Invite, PendingSignUp, SignUp, SignUpLink
from .tasks import charge_the_cards

WRONG_SIGN_IN = "That email and password don't match."
EMAIL_TAKEN = "That email already has an account. Sign in instead."
PASSWORD_ALREADY_SET = "This account has a password already."


def account_body(user: AbstractBaseUser | AnonymousUser) -> dict[str, object]:
    """Who is signed in, and the account's free ad limit (null when it has none)."""
    limit = ad_limit.for_account(user) if isinstance(user, User) else None
    records = recording.records(user)
    account: dict[str, object] = {
        "email": getattr(user, "email", ""),
        "is_staff": getattr(user, "is_staff", False),
        "ad_limit": None if limit is None else limit.as_json(),
        # Whether the page reports what this account does (spec #1766).
        "records_activity": records,
        # Whether the page records this account's screen too (activity/screens.py).
        "records_screen": records and settings.SCREEN_RECORDINGS,
    }
    # How a shop's own link's account sets its first password; left out for every other one.
    if (set_password := first_password.way(user)) is not None:
        account["set_password"] = set_password
    return account


def _record(request: Request, kind: Row.Kind, user: User | None, how: str = "") -> None:
    """Keeps what happened to this account's sign-in or password on its timeline (spec #2138).
    An email with no account makes no row."""
    if user is not None:
        agent = request.headers.get("User-Agent", "")
        recording.record(kind, user=user, user_agent=agent, how=how)


def check_csrf(request: Request) -> None:
    """DRF checks CSRF only for a signed-in person, and these are for people not signed in
    yet, so check it here (behaviour 9)."""
    SessionAuthentication().enforce_csrf(request)


def _site(request: Request) -> str:
    return request.build_absolute_uri("/")


def _could_not_send(**more: object) -> Response:
    return Response({"detail": COULD_NOT_SEND, **more}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


def _open_pending(email: str) -> QuerySet[PendingSignUp]:
    """Sign-ups for `email` still waiting for their link to be clicked, newest first: made
    within CONFIRM_LIFETIME through a link that is still live."""
    return PendingSignUp.objects.filter(
        email=email,
        made_at__gt=timezone.now() - CONFIRM_LIFETIME,
        link__turned_off_at=None,
    ).order_by("-made_at")


def _confirm_first(request: Request, pending: PendingSignUp) -> Response:
    """Mails the person a fresh confirm link (at most one a minute) and says so."""
    try:
        emails.send_confirm_email(_site(request), pending)
    except CouldNotSend:
        return _could_not_send(confirm=True)
    detail = f"Confirm your email first. We sent a link to {pending.email}."
    return Response({"detail": detail, "confirm": True}, status=status.HTTP_403_FORBIDDEN)


class ThrottlePostsOnly:
    """Only tries at a password count against the sign-in limit; reading a link is free."""

    def get_throttles(self) -> list[BaseThrottle]:
        throttles: list[BaseThrottle] = super().get_throttles()  # type: ignore[misc]
        return throttles if self.request.method == "POST" else []  # type: ignore[attr-defined]


def invite_link(base: str, invite: Invite | SignUpLink) -> str:
    return f"{base.rstrip('/')}/invite/{invite.token}"


class SignInSerializer(serializers.Serializer[None]):
    email = serializers.EmailField()
    password = serializers.CharField(trim_whitespace=False)


class SignIn(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def post(self, request: Request) -> Response:
        check_csrf(request)
        given = SignInSerializer(data=request.data)
        if not given.is_valid():
            return Response({"detail": WRONG_SIGN_IN}, status=status.HTTP_400_BAD_REQUEST)
        email = given.validated_data["email"].lower()
        password = given.validated_data["password"]
        user = auth.authenticate(request._request, username=email, password=password)
        if user is None:
            # Signed up but never clicked the emailed link: no account yet, so say to.
            for pending in _open_pending(email):
                if check_password(password, pending.password):
                    return _confirm_first(request, pending)
            known = User.objects.filter(username=email).first()
            _record(request, Row.Kind.SIGN_IN_FAILED, known)
            return Response({"detail": WRONG_SIGN_IN}, status=status.HTTP_400_BAD_REQUEST)
        auth.login(request._request, user)
        return Response(account_body(user))


class SignOut(APIView):
    def post(self, request: Request) -> Response:
        auth.logout(request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


@method_decorator(ensure_csrf_cookie, name="dispatch")
class Me(APIView):
    """Who is signed in; it also hands the page its CSRF cookie before anyone signs in."""

    permission_classes = [permissions.AllowAny]

    def get(self, request: Request) -> Response:
        if not request.user.is_authenticated:
            return Response({"detail": "Not signed in."}, status=status.HTTP_401_UNAUTHORIZED)
        return Response(account_body(request.user))


class Check(APIView):
    """For Caddy's forward_auth in front of /media/: 204 for anyone signed in, else 401.
    While the preview mark is on, 403 for a finished ad's clean file to an account that may not
    download it (spec #2083). 503 while a preview copy is still being made; the player then
    asks again."""

    def get(self, request: Request) -> Response:
        key = _media_key(request.headers.get("X-Forwarded-Uri", ""))
        if preview_copy.is_preview(key):
            if not preview_copy.ready(key):
                return Response(status=status.HTTP_503_SERVICE_UNAVAILABLE)
        elif (
            key.endswith(".mp4")
            and founding_offer.sees_preview(signed_in(request))
            and preview_copy.is_clean_ad(key)
        ):
            return Response(status=status.HTTP_403_FORBIDDEN)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _media_key(uri: str) -> str:
    """The file-store key of the /media/ address Caddy was asked for, or blank for any other.
    Read as Caddy's file server reads it, so `/media//x/../ad.mp4` names ad.mp4 here too."""
    path = "/" + posixpath.normpath(unquote(uri.split("?", 1)[0])).lstrip("/")
    return path.removeprefix(settings.MEDIA_URL) if path.startswith(settings.MEDIA_URL) else ""


class InviteSerializer(serializers.Serializer[None]):
    email = serializers.EmailField()


class Invites(APIView):
    """Staff make an invite link for an email."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request) -> Response:
        given = InviteSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        invite = Invite.objects.create(
            email=given.validated_data["email"].lower(), made_by=signed_in(request)
        )
        base = request.build_absolute_uri("/")
        return Response({"link": invite_link(base, invite)}, status=status.HTTP_201_CREATED)


class PasswordSerializer(serializers.Serializer[None]):
    password = serializers.CharField(trim_whitespace=False)


class SignUpSerializer(PasswordSerializer):
    # The email becomes the username, which holds at most 150 characters.
    email = serializers.EmailField(max_length=150)


def _live_sign_up_link(made_by: User | None) -> SignUpLink:
    """The live shared link, made now if there is none (the unique constraint keeps one)."""
    try:
        with transaction.atomic():
            live, _ = SignUpLink.objects.get_or_create(
                turned_off_at=None, one_use=False, defaults={"made_by": made_by}
            )
    except IntegrityError:  # Two staff opened the dialog at once: the other one made it.
        live = SignUpLink.objects.get(turned_off_at=None, one_use=False)
    return live


class SignUpLinkView(APIView):
    """Staff read the one shared sign-up link, or make a new one, which turns the old one
    off (spec #1491 behaviour 2). One-person links are left as they are."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        live = _live_sign_up_link(signed_in(request))
        return Response({"link": invite_link(request.build_absolute_uri("/"), live)})

    def post(self, request: Request) -> Response:
        with transaction.atomic():
            # Lock the live row so two staff replacing at once queue up.
            shared = SignUpLink.objects.filter(turned_off_at=None, one_use=False)
            list(shared.select_for_update())
            shared.update(turned_off_at=timezone.now())
            live = SignUpLink.objects.create(made_by=signed_in(request))
        link = invite_link(request.build_absolute_uri("/"), live)
        return Response({"link": link}, status=status.HTTP_201_CREATED)


class OnePersonLinks(APIView):
    """Staff make a new one-person sign-up link: it works for one account, within 14 days
    (ticket #1518)."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request) -> Response:
        made = SignUpLink.objects.create(one_use=True, made_by=signed_in(request))
        link = invite_link(request.build_absolute_uri("/"), made)
        return Response({"link": link}, status=status.HTTP_201_CREATED)


def _open_invite(token: str, *, lock: bool = False) -> Invite | SignUpLink:
    """An emailed invite that is still open, or a live sign-up link; 404 otherwise."""
    emailed = Invite.objects.select_for_update() if lock else Invite.objects.all()
    invite = emailed.filter(token=token).first()
    if invite is not None:
        if not invite.is_open():
            raise Http404
        return invite
    return get_object_or_404(SignUpLink.objects.live(), token=token)


def _refused(field: str, messages: list[str]) -> Response:
    return Response({field: messages}, status=status.HTTP_400_BAD_REQUEST)


class InviteByToken(ThrottlePostsOnly, APIView):
    """Read who an invite is for (null for the shared sign-up link), or use it: an emailed
    invite makes that account (or sets a new password) and is used up; the shared link
    makes a new account for the email typed and stays live. Either signs the person in."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def get(self, request: Request, token: str) -> Response:
        invite = _open_invite(token)
        # The invite or sign-up page's first call: the link was opened.
        if not recording.viewer_is_staff(request._request):
            recording.record(
                Row.Kind.LINK_OPENED,
                sign_up_link=invite,
                user_agent=request.headers.get("User-Agent", ""),
            )
        return Response({"email": invite.email if isinstance(invite, Invite) else None})

    def post(self, request: Request, token: str) -> Response:
        check_csrf(request)
        if isinstance(_open_invite(token), SignUpLink):
            return self._sign_up(request, token)
        given = PasswordSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        password = given.validated_data["password"]
        users = get_user_model().objects
        with transaction.atomic():
            invite = _open_invite(token, lock=True)
            assert isinstance(invite, Invite)
            user = users.filter(username=invite.email).first() or users.model(
                username=invite.email, email=invite.email, is_staff=invite.staff
            )
            try:
                validate_password(password, user)
            except ValidationError as refused:
                return _refused("password", list(refused.messages))
            # An invite can also set a new password for an account that exists.
            how = "changed" if user.has_usable_password() else "first"
            is_new = user.pk is None
            user.set_password(password)
            user.save()
            # A card kept from the pay link for this email joins the account (ticket #1989).
            founding_offer.take_waiting_card(user)
            invite.used_at = timezone.now()
            invite.save(update_fields=["used_at"])
        if not is_new:
            _record(request, Row.Kind.PASSWORD_SET, user, how)
        auth.login(request._request, user)
        return Response(account_body(user))

    def _sign_up(self, request: Request, token: str) -> Response:
        given = SignUpSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        email = given.validated_data["email"].lower()
        password = given.validated_data["password"]
        users = get_user_model().objects
        if users.filter(username__iexact=email).exists():
            return _refused("email", [EMAIL_TAKEN])
        try:
            validate_password(password, users.model(username=email, email=email))
        except ValidationError as refused:
            return _refused("password", list(refused.messages))
        # No account until the emailed link is clicked: only this waiting sign-up.
        with transaction.atomic():
            link = get_object_or_404(SignUpLink.objects.live().select_for_update(), token=token)
            PendingSignUp.objects.filter(made_at__lte=timezone.now() - CONFIRM_LIFETIME).delete()
            pending = PendingSignUp.objects.create(
                email=email, password=make_password(password), link=link
            )
        try:
            emails.send_confirm_email(_site(request), pending, new=True)
        except CouldNotSend:
            return _could_not_send()
        return Response({"email": email, "confirm": True}, status=status.HTTP_201_CREATED)


class ConfirmEmail(APIView):
    """Opened from the confirm link: the sign-up becomes the account, with the password
    typed then, and the person is signed in. Every other waiting sign-up for that email is
    dropped, and a one-person sign-up link is used up. A link that is mangled, older than 3
    days, from a replaced or used-up sign-up link, or whose email already has an account
    is 404. A sign-up made through a one-person link within its 14 days can be confirmed
    after them."""

    permission_classes = [permissions.AllowAny]

    def post(self, request: Request, token: str) -> Response:
        check_csrf(request)
        pending = emails.pending_of_confirm_token(token)
        if pending is None or not _open_pending(pending.email).filter(pk=pending.pk).exists():
            raise Http404
        users = get_user_model().objects
        user = users.model(username=pending.email, email=pending.email, is_staff=False)
        user.password = pending.password
        try:
            with transaction.atomic():
                # Lock the sign-up link so two sign-ups can't both use up a one-person link.
                link = SignUpLink.objects.select_for_update().get(pk=pending.link_id)
                if link.turned_off_at is not None:
                    raise Http404
                if users.filter(username__iexact=pending.email).exists():
                    raise IntegrityError("That email has an account already.")
                if link.one_use:
                    link.turned_off_at = timezone.now()
                    link.save(update_fields=["turned_off_at"])
                user.save()
                founding_offer.take_waiting_card(user)
                SignUp.objects.create(user=user, link=link)
                PendingSignUp.objects.filter(email=pending.email).delete()
        except IntegrityError:  # Made a moment ago, by another link or staff.
            PendingSignUp.objects.filter(email=pending.email).delete()
            raise Http404 from None
        auth.login(request._request, user)
        return Response(account_body(user))


class EmailSerializer(serializers.Serializer[None]):
    email = serializers.EmailField()


def _account_for(data: object) -> User | None:
    given = EmailSerializer(data=data)
    if not given.is_valid():
        return None
    email = given.validated_data["email"].lower()
    return User.objects.filter(username=email, is_active=True).first()


class ResendConfirm(APIView):
    """Send again: mails a fresh link for the newest sign-up still waiting for one with this
    email. Always 204, so it never says whether anyone signed up with it."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def post(self, request: Request) -> Response:
        check_csrf(request)
        given = EmailSerializer(data=request.data)
        email = given.validated_data["email"].lower() if given.is_valid() else ""
        pending = _open_pending(email).first()
        if pending is not None:
            # A failed send is logged; the answer stays 204 so it never tells whether
            # anyone signed up with this email.
            with suppress(CouldNotSend):
                emails.send_confirm_email(_site(request), pending)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordReset(APIView):
    """Forgot password: mails a reset link when the email has an account. Always 204."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def post(self, request: Request) -> Response:
        check_csrf(request)
        user = _account_for(request.data)
        if user is not None:
            with suppress(CouldNotSend):  # Logged; 204 either way, as above.
                emails.send_reset_email(_site(request), user)
            _record(request, Row.Kind.RESET_ASKED, user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordResetByLink(ThrottlePostsOnly, APIView):
    """The emailed reset link: read whose it is, or choose a new password, which also signs
    the person in. Works once."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def get(self, request: Request, uid: str, token: str) -> Response:
        user = emails.user_of_reset_link(uid, token)
        if user is None:
            raise Http404
        return Response({"email": user.email, "first": not user.has_usable_password()})

    def post(self, request: Request, uid: str, token: str) -> Response:
        check_csrf(request)
        given = PasswordSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        password = given.validated_data["password"]
        with transaction.atomic():
            user = emails.user_of_reset_link(uid, token)
            if user is None:
                raise Http404
            # Lock the account so two tries with one link can't both set a password.
            user = User.objects.select_for_update().get(pk=user.pk)
            if emails.user_of_reset_link(uid, token) is None:
                raise Http404
            try:
                validate_password(password, user)
            except ValidationError as refused:
                return _refused("password", list(refused.messages))
            how = "reset" if user.has_usable_password() else "first"
            user.set_password(password)
            user.save()
            # One kept while a shop's own link had only typed this email (ADR 0055).
            founding_offer.take_waiting_card(user)
        _record(request, Row.Kind.PASSWORD_SET, user, how)
        auth.login(request._request, user)
        return Response(account_body(user))


class SetPassword(APIView):
    """A shop's own link's account sets its first password (ticket #2026). Typed here, it is
    saved and this browser stays signed in. For an email typed on the start page nothing is
    saved: a link to choose the password is mailed there, and the answer names the address."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def post(self, request: Request) -> Response:
        user = signed_in(request)
        if first_password.way(user) == "by_email":
            try:
                emails.send_reset_email(_site(request), user)
            except CouldNotSend:
                return _could_not_send()
            return Response({"mailed_to": user.email})
        given = PasswordSerializer(data=request.data)
        with transaction.atomic():
            # Locked, so of two tries at once the second finds a password and changes nothing.
            user = User.objects.select_for_update().get(pk=user.pk)
            if first_password.way(user) != "here":
                detail = {"detail": PASSWORD_ALREADY_SET}
                return Response(detail, status=status.HTTP_409_CONFLICT)
            given.is_valid(raise_exception=True)
            password = given.validated_data["password"]
            try:
                validate_password(password, user)
            except ValidationError as refused:
                return _refused("password", list(refused.messages))
            user.set_password(password)
            user.save(update_fields=["password"])
            # The sign-in is kept under the same cookie and saved together with the password: an
            # open chat asks every second or two, and a new cookie would often sign it out.
            request.session[auth.HASH_SESSION_KEY] = user.get_session_auth_hash()
            request.session.save()
        _record(request, Row.Kind.PASSWORD_SET, user, "first")
        return Response(account_body(user))


class MoreAdsSerializer(serializers.Serializer[None]):
    session = serializers.UUIDField()


class MoreAds(APIView):
    """A limited account asks for more ads from one of its chats: one open ask per account,
    and staff are emailed once for it. Answers the chat's limit, now with `asked`."""

    def post(self, request: Request) -> Response:
        user = signed_in(request)
        given = MoreAdsSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        chat = get_object_or_404(Session, pk=given.validated_data["session"], owner=user)
        if not ad_limit.limited(user):
            detail = "This account has no limit on its ads."
            return Response({"detail": detail}, status=status.HTTP_403_FORBIDDEN)
        ask, made = ad_limit.ask(user, chat)
        limit = ad_limit.state(chat)
        if made:
            base = settings.PUBLIC_APP_URL or _site(request)
            left = 0 if limit is None else limit.left
            # A failed send is logged for Sentry; the ask is saved and shows on People.
            with suppress(CouldNotSend):
                emails.send_more_ads_email(base, ask, ad_limit.person(user), left)
        return Response(
            {"ad_limit": None if limit is None else limit.as_json()},
            status=status.HTTP_201_CREATED if made else status.HTTP_200_OK,
        )


def _person_row(row: ad_limit.Person) -> dict[str, object]:
    # "card" only for an account that ever had one, so People is as before without them.
    card = {} if row.card is None else {"card": row.card}
    price = row.price
    # The prices only while the offer is on.
    prices = (
        {}
        if price is None
        else {"price": price.pays, "own_price": price.own, "normal_price": price.normal}
    )
    return {
        "id": row.user.pk,
        "email": row.user.email or row.user.username,
        "shop": row.shop,
        "joined_at": row.user.date_joined,
        "ads_started": row.ads_started,
        "ads_left": row.ads_left,
        "free_ads": row.free_ads,
        "free_used": row.free_used,
        "spent_usd": f"{row.spent:.2f}",
        "ceiling_usd": f"{row.ceiling:.2f}",
        "paused": row.paused,
        "asked_at": row.asked_at,
        **card,
        **prices,
    }


class People(APIView):
    """Staff see every account that is not staff, open asks for more ads first."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response([_person_row(row) for row in ad_limit.people()])


class FreeAdsChangeSerializer(serializers.Serializer[None]):
    by = serializers.ChoiceField(choices=[1, -1])


class ChangeFreeAds(APIView):
    """Staff change an account's free ads by 1, up or down (ticket #1988); a rise closes its
    open ask. Answers its row, or 409 when it would go below the free ads it has started."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request, pk: int) -> Response:
        user = get_object_or_404(User, pk=pk, is_staff=False)
        given = FreeAdsChangeSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        try:
            ad_limit.change_free_ads(user, given.validated_data["by"])
        except ad_limit.CantLower as refused:
            return Response({"detail": refused.detail}, status=status.HTTP_409_CONFLICT)
        return Response(_person_row(ad_limit.person(user)))


class SetPrice(APIView):
    """Staff give an account a price of its own, {"price": 10}, or the Offer page's again,
    {"price": null}. Answers its row, or 409 once the shop has paid."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request, pk: int) -> Response:
        _offer_is_on()
        user = get_object_or_404(User, pk=pk, is_staff=False)
        if not isinstance(request.data, dict) or "price" not in request.data:
            return _refused("price", ["Send a price."])
        try:
            founding_offer.set_price(user, request.data["price"], signed_in(request))
        except founding_offer.Refused as refused:
            return _refused(refused.field, [refused.sentence])
        except founding_offer.AlreadyPaid as refused:
            return Response({"detail": refused.detail}, status=status.HTTP_409_CONFLICT)
        return Response(_person_row(ad_limit.person(user)))


class Offer(APIView):
    """Staff read and save the founding offer's numbers, words and Terms (spec #1544); a
    save is live on the next request. A refused save answers the field and a sentence."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(founding_offer.as_json(founding_offer.current()))

    def put(self, request: Request) -> Response:
        if not isinstance(request.data, dict):
            return Response({"detail": "Send the offer's fields."}, status=400)
        try:
            offer = founding_offer.save(request.data, signed_in(request))
        except founding_offer.Refused as refused:
            return Response(
                {"detail": refused.sentence, "field": refused.field},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(founding_offer.as_json(offer))


class FounderVideoView(APIView):
    """Staff's own video beside the note in the offer's box (ticket #2116): GET what is saved, the
    copy being made or why one couldn't be, and who watched; POST {"video"} puts one in, which
    replaces the saved one once its copy is made; DELETE takes it out."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(self._state())

    def post(self, request: Request) -> Response:
        video = request.FILES.get("video")
        if video is None or video.content_type not in founder_video.TYPES:
            return _refused("video", ["Choose an MP4 or MOV video."])
        founder_video.put_in(video)
        return Response(self._state(), status=status.HTTP_202_ACCEPTED)

    def delete(self, request: Request) -> Response:
        founder_video.take_out()
        return Response(self._state())

    def _state(self) -> dict[str, object]:
        return founder_video.state() | {"watched": watched.table(founder_video.saved())}


class Terms(APIView):
    """The Terms anyone can read, signed in or not: the newest version, filled. A shop signed
    in reads its own price in them."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = [SessionAuthentication]

    def get(self, request: Request) -> Response:
        user = request.user
        return Response(
            founding_offer.public_terms(
                user if isinstance(user, User) else None,
                priced=request.query_params.get("price", ""),
            )
        )


def _offer_is_on() -> None:
    """The card endpoints are not there while the founding offer is off."""
    if not founding_offer.is_on():
        raise Http404


class SessionSerializer(serializers.Serializer[None]):
    session = serializers.UUIDField()


class MaybeSessionSerializer(serializers.Serializer[None]):
    session = serializers.UUIDField(required=False, allow_null=True)


def _own_chat_if_given(request: Request, user: User) -> Session | None:
    """The caller's own chat named by `session`, None when none is named; 404 for a chat
    that isn't theirs."""
    given = MaybeSessionSerializer(data=request.data)
    given.is_valid(raise_exception=True)
    chat_id = given.validated_data.get("session")
    return None if chat_id is None else get_object_or_404(Session, pk=chat_id, owner=user)


class CardPage(APIView):
    """A shop taps the offer's button in one of its chats, or in the Pricing window with no
    chat open: answers the Stripe card page to send its browser to, which comes back to that
    chat or to the start page. Refused when the account isn't offered a card now: it has
    one or it is staff."""

    def post(self, request: Request) -> Response:
        _offer_is_on()
        user = signed_in(request)
        chat = _own_chat_if_given(request, user)
        if not ad_limit.limited(user):
            detail = "This account has no limit on its ads."
            return Response({"detail": detail}, status=status.HTTP_403_FORBIDDEN)
        site = settings.PUBLIC_APP_URL or _site(request)
        try:
            url = founding_offer.open_card_page(user, chat, site)
        except founding_offer.NotOffered as refused:
            return Response({"detail": str(refused)}, status=status.HTTP_409_CONFLICT)
        except payments.StripeFailed:
            detail = "Couldn't open the card page. Try again in a minute."
            return Response({"detail": detail}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"url": url}, status=status.HTTP_201_CREATED)


class PayPage(APIView):
    """A shop taps Pay in one of its chats or in the Pricing window, after launch or after a
    failed charge: answers the Stripe pay page to send its browser to, which comes back to
    that chat, or to the start page when none was given. Refused when the account isn't
    offered paying now."""

    def post(self, request: Request) -> Response:
        _offer_is_on()
        user = signed_in(request)
        chat = _own_chat_if_given(request, user)
        if not ad_limit.limited(user):
            detail = "This account has no limit on its ads."
            return Response({"detail": detail}, status=status.HTTP_403_FORBIDDEN)
        site = settings.PUBLIC_APP_URL or _site(request)
        try:
            url = founding_offer.open_pay_page(user, chat, site)
        except founding_offer.NotOffered as refused:
            return Response({"detail": str(refused)}, status=status.HTTP_409_CONFLICT)
        except payments.StripeFailed:
            detail = "Couldn't open the pay page. Try again in a minute."
            return Response({"detail": detail}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"url": url}, status=status.HTTP_201_CREATED)


class CardCheck(APIView):
    """The page's check when a shop lands back from a Stripe card or pay page: keeps a card
    it saved or a payment it took, and answers the saved line (null when no unpaid card is on
    file) and the limit: the chat's when one is given, else the account's."""

    def post(self, request: Request) -> Response:
        _offer_is_on()
        user = signed_in(request)
        saved_line = founding_offer.check_on_return(user)
        chat = _own_chat_if_given(request, user)
        limit = ad_limit.for_account(user) if chat is None else ad_limit.state(chat)
        return Response(
            {"saved_line": saved_line, "ad_limit": None if limit is None else limit.as_json()}
        )


class RemoveMyCard(APIView):
    """A shop removes its own card, from its account menu: it is never charged. Answers the
    account's limit, or 409 when the card was already charged."""

    def post(self, request: Request) -> Response:
        _offer_is_on()
        user = signed_in(request)
        if not founding_offer.remove_my_card(user):
            detail = (
                "Your card was already charged, so there is nothing to remove. Questions? Email"
                " hello@adforge.media."
            )
            return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)
        limit = ad_limit.for_account(user)
        return Response({"ad_limit": None if limit is None else limit.as_json()})


class StripeWebhook(APIView):
    """Stripe tells the app a card or pay page finished. Open to anyone, with no sign-in and no
    CSRF: Stripe's signature, checked with STRIPE_WEBHOOK_SECRET, is what lets it in."""

    permission_classes = [permissions.AllowAny]
    authentication_classes: list[type] = []

    def post(self, request: Request) -> Response:
        _offer_is_on()
        signature = request.headers.get("Stripe-Signature", "")
        try:
            page_id = payments.finished_page(request.body, signature)
        except payments.BadSignature:
            return Response({"detail": "Bad signature."}, status=status.HTTP_400_BAD_REQUEST)
        if page_id is not None:
            # Stripe sends it again later on any error answer.
            founding_offer.record(page_id)
        return Response({"received": True})


class RemoveCard(APIView):
    """Staff remove an account's card: it is never charged, its month ends.
    Always done here; when Stripe fails to take it off, the answer says so."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request, pk: int) -> Response:
        user = get_object_or_404(User, pk=pk, is_staff=False)
        stripe_took_it_off = founding_offer.remove_card(user, signed_in(request))
        row = _person_row(ad_limit.person(user))
        card = row.get("card")
        if stripe_took_it_off is None and isinstance(card, dict) and card["state"] == "paid":
            row["detail"] = "This card was already charged, so it wasn't removed."
        if stripe_took_it_off is False:
            row["detail"] = f"Removed here. {founding_offer.STRIPE_SILENT}"
        return Response(row)


class ConfirmedPriceSerializer(serializers.Serializer[None]):
    """The dollars the confirm step named: a card with another price isn't charged."""

    price = serializers.IntegerField()


def _charge_note(charged: founding_offer.Charged | None, state: object) -> dict[str, object]:
    """What staff are told when a pressed charge left the card on file."""
    if charged is not None and charged.outcome == "unreachable":
        return {
            "detail": "Stripe didn't answer, so the card may or may not have been charged. Press"
            " Charge again: it is never charged twice."
        }
    if charged is not None and charged.outcome == "repriced":
        return {
            "detail": f"Nothing was charged: its price changed to ${charged.dollars}. Press Charge"
            " again to charge that."
        }
    if charged is None and state == "on_file":
        return {"detail": "This card is being charged already. Open this page again in a minute."}
    return {}


class ChargeCard(APIView):
    """Staff charge one account's card now, whatever the day (ADR 0073). Answers its row: paid,
    failed, or still on file with a note."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request, pk: int) -> Response:
        _offer_is_on()
        user = get_object_or_404(User, pk=pk, is_staff=False)
        given = ConfirmedPriceSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        charged = founding_offer.charge_shop(user, given.validated_data["price"])
        row = _person_row(ad_limit.person(user))
        card = row.get("card")
        state = card["state"] if isinstance(card, dict) else None
        return Response(row | _charge_note(charged, state))


class ChargeWaitingCard(APIView):
    """ChargeCard, for a card waiting for an account. Answers the rows."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request) -> Response:
        _offer_is_on()
        given = EmailSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        email = given.validated_data["email"].lower()
        confirmed = ConfirmedPriceSerializer(data=request.data)
        confirmed.is_valid(raise_exception=True)
        charged = founding_offer.charge_waiting_card(email, confirmed.validated_data["price"])
        rows = founding_offer.waiting_cards()
        state = next((row["card"]["state"] for row in rows if row["email"] == email), None)
        return Response({"waiting": rows} | _charge_note(charged, state))


class WaitingCards(APIView):
    """Staff see the cards kept from the pay link for emails with no account yet (ticket
    #1989), one row per email."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(founding_offer.waiting_cards())


class RemoveWaitingCard(APIView):
    """Staff remove a card waiting for an account: it is never charged. Answers the rows."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request) -> Response:
        given = EmailSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        email = given.validated_data["email"].lower()
        stripe_took_it_off = founding_offer.remove_waiting_card(email, signed_in(request))
        body: dict[str, object] = {"waiting": founding_offer.waiting_cards()}
        if stripe_took_it_off is None:
            body["detail"] = "This card was already charged or removed, so it wasn't removed."
        if stripe_took_it_off is False:
            body["detail"] = f"Removed here. {founding_offer.STRIPE_SILENT}"
        return Response(body)


class CardTotals(APIView):
    """The top of People while the offer is on: cards on file, spots, paid and failed."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        _offer_is_on()
        return Response(founding_offer.totals())


class ChargeTheCards(APIView):
    """Launch day: staff read what a press charges (the confirm step), and press it. The
    first press records launch; each press charges, in a worker, every card on file that
    hasn't paid, once."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        _offer_is_on()
        return Response(founding_offer.charge_preview())

    def post(self, request: Request) -> Response:
        _offer_is_on()
        run = founding_offer.start_run()
        if run is not None:
            founding_offer.launch()
            charge_the_cards.delay(run=run)
        return Response(founding_offer.charge_preview(), status=status.HTTP_202_ACCEPTED)


class PayLinkSerializer(serializers.Serializer[None]):
    # The email becomes the account's username, which holds at most 150 characters.
    email = serializers.EmailField(max_length=150, required=False, allow_blank=True)


def _limited_account(request: Request) -> User | None:
    user = request.user
    return user if isinstance(user, User) and ad_limit.limited(user) else None


@method_decorator(ensure_csrf_cookie, name="dispatch")
class PayLink(ThrottlePostsOnly, APIView):
    """The public pay link, /pay (ticket #1989): no sign-in needed. GET answers what the
    page shows: the box a new account gets, or with no email in the link and a limited
    account signed in, that account's own box and email. POST opens the Stripe page for the
    email typed (or the signed-in account), or says in one sentence that it is offered
    nothing, without telling whether the email has an account."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "pay-link"

    def get(self, request: Request) -> Response:
        _offer_is_on()
        account = _limited_account(request)
        if account is not None and not request.query_params.get("email"):
            box = founding_offer.offer_for(account)
            return Response(
                {
                    "open": True,
                    "account": account.email,
                    "box": box,
                    "detail": None if box else pay_link.NOTHING,
                }
            )
        typed = PayLinkSerializer(data={"email": request.query_params.get("email", "")})
        given = typed.validated_data["email"] if typed.is_valid() else ""
        return Response({"open": True, "account": None, "box": pay_link.new_account_box(given)})

    def post(self, request: Request) -> Response:
        _offer_is_on()
        check_csrf(request)
        given = PayLinkSerializer(data=request.data)
        if not given.is_valid():
            return _refused("email", ["Type your email, like you@shop.com."])
        email = (given.validated_data.get("email") or "").strip().lower()
        account = _limited_account(request)
        if account is not None and email not in ("", account.email.lower()):
            account = None  # Paying for another email than the one signed in.
        if account is not None:
            email = account.email.lower()
        elif not email:
            return _refused("email", ["Type your email, like you@shop.com."])
        site = settings.PUBLIC_APP_URL or _site(request)
        said = request.data if isinstance(request.data, dict) else {}
        viewer = recording.viewer_id(said.get("viewer"))
        try:
            opened = pay_link.open_for(email, site, signed_in=account, viewer=viewer)
        except payments.StripeFailed:
            detail = "Couldn't open the card page. Try again in a minute."
            return Response({"detail": detail}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        if opened is None:
            return Response({"url": None, "detail": pay_link.NOTHING})
        answer = Response({"url": opened.url}, status=status.HTTP_201_CREATED)
        # Only this browser can make the account on the done page.
        answer.set_cookie(
            pay_link.BROWSER_COOKIE,
            opened.token,
            max_age=int(pay_link.MAKE_ACCOUNT_WITHIN.total_seconds()),
            httponly=True,
            secure=request.is_secure(),
            samesite="Lax",
        )
        return answer


class PayLinkDone(ThrottlePostsOnly, APIView):
    """Back from Stripe on the pay link: GET keeps what the page saved or paid and answers
    what the done page shows; POST, while no account has the email, makes it with the
    password typed and signs the person in. Only the browser holding the page's token can."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    # Tries at a password, as signing in.
    throttle_scope = "sign-in"

    def get(self, request: Request, token: str) -> Response:
        _offer_is_on()
        try:
            found = pay_link.done(token, request.COOKIES.get(pay_link.BROWSER_COOKIE))
        except payments.StripeFailed:
            detail = "Couldn't reach the card service. Reload the page in a minute."
            return Response({"detail": detail}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        if found is None:
            raise Http404
        return Response({"state": found.state, "email": found.email, "line": found.line})

    def post(self, request: Request, token: str) -> Response:
        _offer_is_on()
        check_csrf(request)
        given = PasswordSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        try:
            browser = request.COOKIES.get(pay_link.BROWSER_COOKIE)
            user = pay_link.make_account(token, given.validated_data["password"], browser)
        except pay_link.Refused as refused:
            return _refused(refused.field, refused.messages)
        except payments.StripeFailed:
            detail = "Couldn't reach the card service. Try again in a minute."
            return Response({"detail": detail}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        auth.login(request._request, user)
        return Response(account_body(user), status=status.HTTP_201_CREATED)
