"""Who a locked shop's link still lets in (ADR 0067). Staff lock one that went to another shop
by mistake: from then on it asks for the shop's email."""

from django.contrib import auth
from django.db.models import QuerySet
from django.http import HttpRequest

from activity import recording, staff_looks
from activity.models import Row

from . import shop_links
from .models import ShopLink

# In the browser's Django session: the links whose email it typed, by id.
_LET_IN = "shop_links_let_in"


def may_enter(request: HttpRequest, link: ShopLink, viewer: str = "") -> bool:
    """Whether this browser may see and open the link: one that is not locked, or one it is
    known to. `viewer` is the browser's viewer id, when the call brings it."""
    if link.locked_at is None or link.pk in request.session.get(_LET_IN, []):
        return True
    if link.account_id is not None and auth.get_user(request).pk == link.account_id:
        return True
    return _is_staffs(request, viewer) or _used_it_before(link, viewer)


def unlock(links: QuerySet[ShopLink]) -> None:
    links.update(locked_at=None, lock_from=None)


def _is_staffs(request: HttpRequest, viewer: str) -> bool:
    if recording.viewer_is_staff(request):
        return True
    # The robot's id is no secret, unlike a browser's own.
    return viewer != staff_looks.ROBOT_VIEWER and staff_looks.is_staff_viewer(viewer)


def _used_it_before(link: ShopLink, viewer: str) -> bool:
    """Whether this browser opened the link before it first went to another shop."""
    if not viewer or link.lock_from is None:
        return False
    return Row.objects.filter(
        kind=Row.Kind.LINK_OPENED, shop_link=link, viewer=viewer, at__lt=link.lock_from
    ).exists()


def let_in(request: HttpRequest, link: ShopLink) -> None:
    """Remember that this browser may enter, for its next calls, which don't all say who it is."""
    known = request.session.get(_LET_IN, [])
    if link.locked_at is not None and link.pk not in known:
        request.session[_LET_IN] = [*known, link.pk]


def is_its_email(link: ShopLink, typed: str) -> bool:
    return typed.strip().lower() in shop_links.emails_of(link)
