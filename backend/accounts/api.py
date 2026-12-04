"""Signing in and out, and invites (spec #1211 behaviour 6-11)."""

from django.contrib import auth
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import permissions, serializers, status
from rest_framework.authentication import SessionAuthentication
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .auth import signed_in
from .models import Invite

WRONG_SIGN_IN = "That email and password don't match."


def _account(user: AbstractBaseUser | AnonymousUser) -> dict[str, object]:
    return {"email": getattr(user, "email", ""), "is_staff": getattr(user, "is_staff", False)}


def _check_csrf(request: Request) -> None:
    """DRF checks CSRF only for a signed-in person, and these are for people not signed in
    yet, so check it here (behaviour 9)."""
    SessionAuthentication().enforce_csrf(request)


def invite_link(base: str, invite: Invite) -> str:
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


def _open_invite(token: str, *, lock: bool = False) -> Invite:
    found = Invite.objects.select_for_update() if lock else Invite.objects.all()
    invite = get_object_or_404(found, token=token)
    if not invite.is_open():
        raise Http404
    return invite


class InviteByToken(APIView):
    """Read the email an invite is for, or choose a password with it: that makes the
    account (or sets a new password), uses the invite up, and signs the person in."""

    permission_classes = [permissions.AllowAny]

    def get(self, request: Request, token: str) -> Response:
        return Response({"email": _open_invite(token).email})

    def post(self, request: Request, token: str) -> Response:
        _check_csrf(request)
        given = PasswordSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        password = given.validated_data["password"]
        users = get_user_model().objects
        with transaction.atomic():
            invite = _open_invite(token, lock=True)
            user = users.filter(username=invite.email).first() or users.model(
                username=invite.email, email=invite.email, is_staff=invite.staff
            )
            try:
                validate_password(password, user)
            except ValidationError as refused:
                return Response(
                    {"password": list(refused.messages)}, status=status.HTTP_400_BAD_REQUEST
                )
            user.set_password(password)
            user.save()
            invite.used_at = timezone.now()
            invite.save(update_fields=["used_at"])
        auth.login(request._request, user)
        return Response(_account(user))
