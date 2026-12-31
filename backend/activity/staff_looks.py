"""Leaving staff's own looks at shared links out (spec #1971). A browser signed in as staff
is left out already (`recording.viewer_is_staff`). On top of that, every internet address a
signed-in staff account uses is remembered, and a shared link's open or report from one seen
within COUNTS_FOR is not recorded; the viewer id it came with becomes staff's from then on,
on any address. Staff can also press This was me on a row (`hide`). The robot that plays a user
during a deploy (scripts/deploy-check) is staff too, by its viewer id. Viewer addresses are
only compared, never stored."""

import ipaddress
import threading
from collections.abc import Callable
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.http import HttpRequest, HttpResponse
from django.utils import timezone

from accounts.auth import MACHINE_USERNAME
from adforge import monitoring
from outreach.models import Mailbox

from .models import OwnAccount, Row, StaffAddress, StaffViewer

# A staff address stops counting once staff haven't used it this long, so a phone carrier's
# shared address doesn't hide shops for long.
COUNTS_FOR = timedelta(days=30)
# Each process writes an address's time at most this often.
REMEMBER_EVERY = timedelta(minutes=5)

# The viewer id the deploy robot's browser sends (scripts/deploy-check/browser.py).
ROBOT_VIEWER = "deploy-check-robot"

_written: dict[str, datetime] = {}
_lock = threading.Lock()


def network(request: HttpRequest) -> str:
    """The visitor's address as staff addresses are kept: IPv4 as is, IPv6 as its /64. Behind
    the cloud machine's Caddy (SHARED_FILES_SENT_BY_CADDY) it is the last X-Forwarded-For
    entry, which Caddy sets; elsewhere the request's own address. Blank when unreadable."""
    raw = request.META.get("REMOTE_ADDR", "")
    if settings.SHARED_FILES_SENT_BY_CADDY:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        raw = forwarded.split(",")[-1].strip() if forwarded else raw
    try:
        address = ipaddress.ip_address(raw.strip("[]"))
    except ValueError:
        return ""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


def remember(request: HttpRequest, *, now: datetime | None = None) -> None:
    """Keeps the address of a request by a signed-in staff account (not the machine key).
    Never breaks the request."""
    try:
        user = getattr(request, "user", None)
        if not isinstance(user, User) or not user.is_staff or user.username == MACHINE_USERNAME:
            return
        found = network(request)
        if not found:
            return
        now = now or timezone.now()
        with _lock:
            last = _written.get(found)
            if last is not None and now - last < REMEMBER_EVERY:
                return
            _written[found] = now
        StaffAddress.objects.update_or_create(network=found, defaults={"last_seen_at": now})
    except Exception as error:
        monitoring.failed("staff_address_not_kept", f"{type(error).__name__}: {error}")


class RememberStaffAddresses:
    """Middleware: `remember` for every request, after Django's sign-in is read."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        remember(request)
        return self.get_response(request)


def is_staff_look(request: HttpRequest, viewer: str, *, now: datetime | None = None) -> bool:
    """Whether a shared link's open or report is staff's own and is not recorded: from a
    browser signed in as staff, from a viewer id that is staff's, or from an address staff
    used within COUNTS_FOR. The viewer id of a staff look becomes staff's from then on."""
    from . import recording

    now = now or timezone.now()
    if is_staff_viewer(viewer):
        return True
    staff = recording.viewer_is_staff(request)
    if not staff:
        found = network(request)
        staff = (
            bool(found)
            and StaffAddress.objects.filter(
                network=found, last_seen_at__gte=now - COUNTS_FOR
            ).exists()
        )
    if staff and viewer:
        _add_viewer(viewer, now)
    return staff


def is_staff_viewer(viewer: str) -> bool:
    """Whether this viewer id is staff's already. Unlike `is_staff_look`, marks nobody."""
    if viewer == ROBOT_VIEWER:
        return True
    return bool(viewer) and StaffViewer.objects.filter(viewer=viewer).exists()


def probably_staff(viewer: str, network: str, now: datetime) -> tuple[str, list[str | datetime]]:
    """The SQL that says whether a visit is probably staff's own, tried out in a shop's account:
    its viewer id is staff's, or its address is one staff used within COUNTS_FOR. SQL, so the
    insert of the visit asks it with no call to the database of its own (recording.py:_ping).
    Marks nobody."""
    sql = f"""(
        EXISTS (SELECT 1 FROM "{StaffViewer._meta.db_table}" WHERE "viewer" = %s AND %s <> '')
        OR EXISTS (
            SELECT 1 FROM "{StaffAddress._meta.db_table}"
            WHERE "network" = %s AND %s <> '' AND "last_seen_at" >= %s
        )
    )"""
    return sql, [viewer, viewer, network, network, now - COUNTS_FOR]


def _add_viewer(viewer: str, now: datetime) -> None:
    try:
        with transaction.atomic():
            StaffViewer.objects.get_or_create(viewer=viewer, defaults={"at": now})
    except IntegrityError:
        pass


def staff_viewers() -> set[str]:
    return {ROBOT_VIEWER, *StaffViewer.objects.values_list("viewer", flat=True)}


def own_accounts() -> set[int]:
    """The accounts that are staff's own among those Activity covers, by id: marked with This
    account is mine, or signed up with the address of a connected Gmail inbox or of a staff
    account."""
    addresses = {
        one.lower()
        for one in (
            *Mailbox.objects.values_list("address", flat=True),
            *User.objects.filter(is_staff=True).values_list("email", flat=True),
            *User.objects.filter(is_staff=True).values_list("username", flat=True),
        )
        if one
    }
    named = {
        pk
        for pk, email, username in User.objects.filter(is_staff=False).values_list(
            "pk", "email", "username"
        )
        if addresses & {email.lower(), username.lower()}
    }
    return named | set(OwnAccount.objects.values_list("user_id", flat=True))


def counts(row: Row, viewers: set[str]) -> bool:
    """Whether a shared link's row counts: not hidden with This was me, and not of a viewer
    id that is staff's."""
    return row.hidden_at is None and not (row.viewer and row.viewer in viewers)


def hide(row: Row, by: User, mine: bool, *, now: datetime | None = None) -> None:
    """This was me (`mine`) or Undo on one shared link's row. This was me hides the row and
    makes its viewer id staff's, hiding all its rows; Undo shows the row again, takes its
    viewer id off staff's and shows that viewer's other hidden rows too."""
    now = now or timezone.now()
    with transaction.atomic():
        if mine:
            Row.objects.filter(pk=row.pk).update(hidden_at=now, hidden_by=by)
            if row.viewer:
                _add_viewer(row.viewer, now)
        else:
            Row.objects.filter(pk=row.pk).update(hidden_at=None, hidden_by=None)
            if row.viewer:
                StaffViewer.objects.filter(viewer=row.viewer).delete()
                Row.objects.filter(viewer=row.viewer, hidden_at__isnull=False).update(
                    hidden_at=None, hidden_by=None
                )
