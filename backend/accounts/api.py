"""Signing in and out, and invites (spec #1211 behaviour 6-11)."""

from django.contrib import auth
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser, User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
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

from . import emails
from .auth import signed_in
from .emails import COULD_NOT_SEND, CouldNotSend
from .models import Invite, SignUp, SignUpLink, confirm_email, email_confirmed

WRONG_SIGN_IN = "That email and password don't match."
EMAIL_TAKEN = "That email already has an account. Sign in instead."


def _account(user: AbstractBaseUser | AnonymousUser) -> dict[str, object]:
    return {"email": getattr(user, "email", ""), "is_staff": getattr(user, "is_staff", False)}


def _check_csrf(request: Request) -> None:
    """DRF checks CSRF only for a signed-in person, and these are for people not signed in
    yet, so check it here (behaviour 9)."""
    SessionAuthentication().enforce_csrf(request)


def _site(request: Request) -> str:
    return request.build_absolute_uri("/")


def _could_not_send(**more: object) -> Response:
    return Response({"detail": COULD_NOT_SEND, **more}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


def _confirm_first(request: Request, user: User) -> Response:
    """Mails the person a fresh confirm link (at most one a minute) and says so."""
    try:
        emails.send_confirm_email(_site(request), user)
    except CouldNotSend:
        return _could_not_send(confirm=True)
    detail = f"Confirm your email first. We sent a link to {user.email}."
    return Response({"detail": detail, "confirm": True}, status=status.HTTP_403_FORBIDDEN)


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
        _check_csrf(request)
        given = SignInSerializer(data=request.data)
        if not given.is_valid():
            return Response({"detail": WRONG_SIGN_IN}, status=status.HTTP_400_BAD_REQUEST)
        user = auth.authenticate(
            request._request,
            username=given.validated_data["email"].lower(),
            password=given.validated_data["password"],
        )
        if user is None:
            return Response({"detail": WRONG_SIGN_IN}, status=status.HTTP_400_BAD_REQUEST)
        assert isinstance(user, User)
        if not email_confirmed(user):
            return _confirm_first(request, user)
        auth.login(request._request, user)
        return Response(_account(user))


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
        return Response(_account(request.user))


class Check(APIView):
    """For Caddy's forward_auth in front of /media/: 204 for anyone signed in, else 401."""

    def get(self, request: Request) -> Response:
        return Response(status=status.HTTP_204_NO_CONTENT)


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
                turned_off_at=None, defaults={"made_by": made_by}
            )
    except IntegrityError:  # Two staff opened the dialog at once: the other one made it.
        live = SignUpLink.objects.get(turned_off_at=None)
    return live


class SignUpLinkView(APIView):
    """Staff read the one shared sign-up link, or make a new one, which turns the old one
    off (spec #1491 behaviour 2)."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        live = _live_sign_up_link(signed_in(request))
        return Response({"link": invite_link(request.build_absolute_uri("/"), live)})

    def post(self, request: Request) -> Response:
        with transaction.atomic():
            # Lock the live row so two staff replacing at once queue up.
            list(SignUpLink.objects.select_for_update().filter(turned_off_at=None))
            SignUpLink.objects.filter(turned_off_at=None).update(turned_off_at=timezone.now())
            live = SignUpLink.objects.create(made_by=signed_in(request))
        link = invite_link(request.build_absolute_uri("/"), live)
        return Response({"link": link}, status=status.HTTP_201_CREATED)


def _open_invite(token: str, *, lock: bool = False) -> Invite | SignUpLink:
    """An emailed invite that is still open, or the live shared link; 404 otherwise."""
    emailed = Invite.objects.select_for_update() if lock else Invite.objects.all()
    invite = emailed.filter(token=token).first()
    if invite is not None:
        if not invite.is_open():
            raise Http404
        return invite
    return get_object_or_404(SignUpLink, token=token, turned_off_at=None)


def _refused(field: str, messages: list[str]) -> Response:
    return Response({field: messages}, status=status.HTTP_400_BAD_REQUEST)


class InviteByToken(APIView):
    """Read who an invite is for (null for the shared sign-up link), or use it: an emailed
    invite makes that account (or sets a new password) and is used up; the shared link
    makes a new account for the email typed and stays live. Either signs the person in."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def get_throttles(self) -> list[BaseThrottle]:
        # Only tries at a password count; reading who a link is for is free.
        return super().get_throttles() if self.request.method == "POST" else []

    def get(self, request: Request, token: str) -> Response:
        invite = _open_invite(token)
        return Response({"email": invite.email if isinstance(invite, Invite) else None})

    def post(self, request: Request, token: str) -> Response:
        _check_csrf(request)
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
            user.set_password(password)
            user.save()
            invite.used_at = timezone.now()
            invite.save(update_fields=["used_at"])
            # Staff typed this email, so it is theirs to vouch for.
            confirm_email(user)
        auth.login(request._request, user)
        return Response(_account(user))

    def _sign_up(self, request: Request, token: str) -> Response:
        given = SignUpSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        email = given.validated_data["email"].lower()
        password = given.validated_data["password"]
        users = get_user_model().objects
        existing = users.filter(username__iexact=email).first()
        if existing is not None and not email_confirmed(existing):
            # Signed up before but never confirmed: mail the link again, password kept.
            return self._check_your_email(request, existing)
        if existing is not None:
            return _refused("email", [EMAIL_TAKEN])
        user = users.model(username=email, email=email, is_staff=False)
        try:
            validate_password(password, user)
        except ValidationError as refused:
            return _refused("password", list(refused.messages))
        user.set_password(password)
        try:
            with transaction.atomic():
                link = get_object_or_404(
                    SignUpLink.objects.select_for_update(), token=token, turned_off_at=None
                )
                user.save()
                SignUp.objects.create(user=user, link=link)
        except IntegrityError:  # Someone signed up with this email a moment ago.
            return _refused("email", [EMAIL_TAKEN])
        # Not signed in: nothing until the email is confirmed.
        return self._check_your_email(request, user)

    def _check_your_email(self, request: Request, user: User) -> Response:
        try:
            emails.send_confirm_email(_site(request), user)
        except CouldNotSend:
            return _could_not_send()
        return Response({"email": user.email, "confirm": True}, status=status.HTTP_201_CREATED)


class ConfirmEmail(APIView):
    """Opened from the confirm link: confirms the email and signs the person in. A link
    that is mangled, older than 3 days, or for an account already confirmed is 404."""

    permission_classes = [permissions.AllowAny]

    def post(self, request: Request, token: str) -> Response:
        _check_csrf(request)
        user = emails.user_of_confirm_token(token)
        if user is None or email_confirmed(user):
            raise Http404
        confirm_email(user)
        auth.login(request._request, user)
        return Response(_account(user))


class EmailSerializer(serializers.Serializer[None]):
    email = serializers.EmailField()


def _account_for(data: object) -> User | None:
    given = EmailSerializer(data=data)
    if not given.is_valid():
        return None
    email = given.validated_data["email"].lower()
    return User.objects.filter(username=email, is_active=True).first()


class ResendConfirm(APIView):
    """Send again: mails a fresh confirm link to an unconfirmed account. Always 204, so it
    never says whether an account exists."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def post(self, request: Request) -> Response:
        _check_csrf(request)
        user = _account_for(request.data)
        if user is not None and not email_confirmed(user):
            try:
                emails.send_confirm_email(_site(request), user)
            except CouldNotSend:
                return _could_not_send()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordReset(APIView):
    """Forgot password: mails a reset link when the email has an account. Always 204."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def post(self, request: Request) -> Response:
        _check_csrf(request)
        user = _account_for(request.data)
        if user is not None:
            try:
                emails.send_reset_email(_site(request), user)
            except CouldNotSend:
                return _could_not_send()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordResetByLink(APIView):
    """The emailed reset link: read whose it is, or choose a new password, which also
    confirms the email (the person opened our email) and signs them in. Works once."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "sign-in"

    def get_throttles(self) -> list[BaseThrottle]:
        return super().get_throttles() if self.request.method == "POST" else []

    def get(self, request: Request, uid: str, token: str) -> Response:
        user = emails.user_of_reset_link(uid, token)
        if user is None:
            raise Http404
        return Response({"email": user.email})

    def post(self, request: Request, uid: str, token: str) -> Response:
        _check_csrf(request)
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
            user.set_password(password)
            user.save()
            confirm_email(user)
        auth.login(request._request, user)
        return Response(_account(user))
