"""The first password of an account a shop's own link made (ticket #2026). Such an account
has none: the link signs any browser in (ADR 0055)."""

from typing import Literal

from django.contrib.auth.models import AbstractBaseUser, AnonymousUser, User

# "here": typed in the app. "by_email": from a link mailed to the account's email, because the
# email was typed on the start page and only its inbox proves whose it is, or because staff
# switched the link off or locked it, and whoever came in with it must not keep the account for
# good.
Way = Literal["here", "by_email"]


def way(user: AbstractBaseUser | AnonymousUser) -> Way | None:
    """How the account sets its first password, or None when it isn't a shop's own link's
    account without one."""
    if not isinstance(user, User) or user.is_staff or user.has_usable_password():
        return None
    link = getattr(user, "shop_link", None)
    if link is None:
        return None
    stopped = link.switched_off_at is not None or link.locked_at is not None
    return "by_email" if link.email_typed or stopped else "here"
