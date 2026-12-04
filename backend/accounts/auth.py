"""Who a request is: a signed-in person (the session cookie), or a script on the machine
holding ADFORGE_MACHINE_KEY."""

import hmac

from django.conf import settings
from django.contrib.auth.models import User
from rest_framework import authentication, exceptions
from rest_framework.request import Request
from rest_framework.test import APIClient

MACHINE_USERNAME = "machine"


def machine_user() -> User:
    """The staff account scripts act as, made the first time one calls."""
    user, made = User.objects.get_or_create(username=MACHINE_USERNAME, defaults={"is_staff": True})
    if made:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    return user


class MachineKeyAuthentication(authentication.BaseAuthentication):
    """`Authorization: Bearer <ADFORGE_MACHINE_KEY>`. Refused when the key is wrong or no
    key is set on this machine. Listed first, so a request without any sign-in gets 401
    (DRF answers 401 only when the first class names a WWW-Authenticate header)."""

    def authenticate(self, request: Request) -> tuple[User, None] | None:
        header = authentication.get_authorization_header(request).split()
        if not header or header[0].lower() != b"bearer":
            return None
        key = settings.ADFORGE_MACHINE_KEY
        given = header[1] if len(header) == 2 else b""
        if not key or not hmac.compare_digest(given, key.encode()):
            raise exceptions.AuthenticationFailed("That machine key isn't right.")
        return machine_user(), None

    def authenticate_header(self, request: Request) -> str:
        return 'Bearer realm="api"'


def signed_in(request: Request) -> User:
    """The account behind a request the permission check has let through."""
    user = request.user
    if not isinstance(user, User):
        raise exceptions.NotAuthenticated
    return user


def staff_client() -> APIClient:
    """An in-process API client acting as the machine's staff account, for evals that drive
    the chat without a browser."""
    client = APIClient()
    client.force_authenticate(machine_user())
    return client
