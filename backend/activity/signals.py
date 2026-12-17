"""Sign-ins and sign-outs, from Django's own signals: every place that signs someone in
(sign-in, invite, confirm, password reset) calls auth.login."""

from typing import Any

from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.dispatch import receiver
from django.http import HttpRequest

from . import recording
from .models import Row


@receiver(user_logged_in)
def signed_in(sender: object, request: HttpRequest | None, user: Any, **kwargs: object) -> None:
    recording.record(Row.Kind.SIGNED_IN, user=user, user_agent=_agent(request))


@receiver(user_logged_out)
def signed_out(sender: object, request: HttpRequest | None, user: Any, **kwargs: object) -> None:
    if user is not None:
        recording.record(Row.Kind.SIGNED_OUT, user=user, user_agent=_agent(request))


def _agent(request: HttpRequest | None) -> str:
    return request.headers.get("User-Agent", "") if request is not None else ""
