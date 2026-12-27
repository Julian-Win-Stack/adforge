"""The one door that writes activity (spec #1766): what the page reports, what a shared
link's page reports, and what the server records itself. Nothing here ever breaks the
request it runs in: a write that fails is reported to Sentry and dropped.

Staff and the machine account are never recorded. A shared link's opens, plays and
downloads are recorded whoever made the link, unless the viewer is signed in as staff."""

import re
import uuid
from collections.abc import Iterable, Iterator, Mapping, Set
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlsplit

from django.conf import settings
from django.contrib import auth
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AnonymousUser, User
from django.db import connection, transaction
from django.db.models import F, IntegerField, Value
from django.http import HttpRequest
from django.utils import timezone

from accounts.auth import MACHINE_USERNAME
from accounts.models import Invite, SignUpLink
from adforge import monitoring
from chat.models import Attachment, Message, Session, SharedVideo
from jobs import preview_copy
from jobs.models import ProducedItem
from outreach.models import ShopLink

from . import box_steps, devices, founder_video, reported, staff_looks, timeline
from .models import Row, Visit
from .reported import ADDRESS_LIMIT, NAME_LIMIT, SAID_LIMIT, WORD_LIMIT
from .reported import number as _number
from .reported import text as _text

MOST_ROWS = 200
ID_LIMIT = 64
# A page keeps rows it could not send for its next call; one older than this is junk.
OLDEST = timedelta(days=1)
# A tab that closes this soon after it was hidden was hidden by closing.
JUST_HIDDEN = timedelta(seconds=5)
# The pay link's page takes reports from anyone, and holds one box: a call brings one look, or two
# when the video was changed meanwhile.
MOST_PAY_LOOKS = 5

# What a page before sign-in may report. Anything else is skipped.
_FROM_THE_DOOR = {
    Row.Kind.PAGE_LOADED,
    Row.Kind.PAGE_SHOWN,
    Row.Kind.CLICK,
    Row.Kind.PICKED,
    Row.Kind.KEY,
    Row.Kind.TYPING,
    Row.Kind.FILES_PICKED,
    Row.Kind.COPIED,
    Row.Kind.SCROLL,
    Row.Kind.SEEN,
    Row.Kind.APP_ERROR,
    Row.Kind.SLOW_CALL,
    Row.Kind.OFFLINE,
    Row.Kind.FAILED_CALL,
}
# What the app's page may report.
_FROM_THE_APP = _FROM_THE_DOOR | {
    Row.Kind.CHAT_SHOWN,
    Row.Kind.PLAY,
    Row.Kind.DOWNLOAD,
    Row.Kind.DOWNLOAD_STOPPED,
    Row.Kind.MENU_OPENED,
    Row.Kind.OFFER_SEEN,
    Row.Kind.VIDEO_FAILED,
    Row.Kind.OUT_OF_ADS_SHOWN,
}
# What a shared video's page may report, and the kind each is stored as. A click that carries no
# download is a `shared_click`.
_FROM_A_SHARED_PAGE = {
    "play": Row.Kind.SHARED_PLAY,
    "click": Row.Kind.SHARED_DOWNLOAD,
    "pressed": Row.Kind.SHARED_PRESSED,
    "video_failed": Row.Kind.SHARED_FAILED,
    "question_seen": Row.Kind.SHARED_ASKED,
    "download_locked": Row.Kind.SHARED_LOCKED,
    "box_step": Row.Kind.SHARED_ASKED,
    "offer_seen": Row.Kind.SHARED_OFFER,
    "stay": Row.Kind.SHARED_STAY,
}
_SHARED_CLICK_KEEPS = ("session", "name", "role", "area", "to")
# A viewer id is a plain id the watch page made (a UUID, or its fallback); anything else is
# kept blank.
_PLAIN_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


def records(user: AbstractBaseUser | AnonymousUser | None) -> bool:
    """Whether what this account does is recorded: a signed-in account that is not staff
    nor the machine, while ACTIVITY_RECORDING is on."""
    return (
        settings.ACTIVITY_RECORDING
        and isinstance(user, User)
        and not user.is_staff
        and user.username != MACHINE_USERNAME
    )


def viewer_is_staff(request: HttpRequest) -> bool:
    """Whether the browser opening a shared link is signed in as staff, whose looks are not
    recorded. Read from the browser's Django sign-in: those views run with no DRF sign-in,
    which leaves `request.user` anonymous once DRF has looked."""
    user = auth.get_user(request)
    return user.is_authenticated and not records(user)


def record(
    kind: Row.Kind,
    *,
    user: AbstractBaseUser | AnonymousUser | None = None,
    user_agent: str = "",
    shared_video: SharedVideo | None = None,
    sign_up_link: SignUpLink | Invite | None = None,
    shop_link: ShopLink | None = None,
    viewer: object = None,
    how: str = "",
) -> None:
    """One row the server records itself, now: a sign-in or sign-out of `user`, one that failed,
    a password reset asked for or a password set (`how`), a shared link opened, a sign-up or
    invite link or a shop's own link opened. With `user_agent`, the row keeps the device and
    browser; with `viewer`, the row of a shared link or a
    shop's own link keeps who opened it (spec #1971).
    A link's rows have no account; staff's own are left out."""
    if not settings.ACTIVITY_RECORDING:
        return
    if user is not None and not records(user):
        return
    with never_breaks(kind):
        row = Row(
            user=user if isinstance(user, User) else None,
            kind=kind,
            at=timezone.now(),
            shared_video=shared_video,
            session_id=shared_video.attachment.message.session_id if shared_video else None,
            sign_up_link=sign_up_link if isinstance(sign_up_link, SignUpLink) else None,
            invite=sign_up_link if isinstance(sign_up_link, Invite) else None,
            shop_link=shop_link,
            viewer=viewer_id(viewer),
        )
        if user_agent:
            row.details = _device(user_agent)
        if how:
            row.details["how"] = how
        row.save()


def viewer_id(given: object) -> str:
    """The viewer id a watch page sent, or blank when it is missing or not a plain id."""
    return given if isinstance(given, str) and _PLAIN_ID.fullmatch(given) else ""


def _device(user_agent: str, width: int | None = None) -> dict[str, str]:
    return {"device": devices.device(user_agent, width), "browser": devices.browser(user_agent)}


def page_report(
    user: AbstractBaseUser | AnonymousUser, report: object, user_agent: str, network: str = ""
) -> None:
    """What the app's page reports in one call to POST /api/seen/: a ping that starts,
    extends or ends the visit of its page load, and the rows it queued. At most three
    queries and one insert of rows. `network` is the address it came from, only compared with
    the ones staff use (activity/staff_looks.py)."""
    if not records(user) or not isinstance(report, Mapping):
        return
    assert isinstance(user, User)
    with never_breaks("seen"):
        now = timezone.now()
        page = _text(report.get("page"), ID_LIMIT)
        if page:
            _ping(user, page, report, user_agent, network, now)
        rows = _page_rows(report, _FROM_THE_APP, page, user_agent, now)
        for row in rows:
            row.user = user
        _store(rows, _OwnFiles(user))


def door_report(report: Mapping[str, Any], user_agent: str = "") -> None:
    """What a page before sign-in reports to POST /api/door/seen/ (spec #2138): its rows, with no
    account, the browser's viewer id and the shop's own link its page is about, if any."""
    if not settings.ACTIVITY_RECORDING:
        return
    with never_breaks("door_seen"):
        now = timezone.now()
        page = _text(report.get("page"), ID_LIMIT)
        rows = _page_rows(report, _FROM_THE_DOOR, page, user_agent, now)
        token = _text(report.get("link"), ID_LIMIT)
        link = ShopLink.objects.filter(token=token).first() if rows and token else None
        for row in rows:
            row.viewer = viewer_id(report.get("viewer"))
            row.shop_link = link
        _store(rows, None)


def _page_rows(
    report: Mapping[str, Any], kinds: Set[str], page: str, user_agent: str, now: datetime
) -> list[Row]:
    """The rows of these kinds a page of ours queued. A page load says on what it was."""
    rows = []
    for raw in _listed(report.get("rows")):
        row = _row(raw, now, page, report.get("session")) if _kind(raw) in kinds else None
        # A click that carries a download is one, so the kind is looked at again.
        if row is None or row.kind not in kinds:
            continue
        if row.kind == Row.Kind.PAGE_LOADED:
            row.details |= _device(user_agent, _pixels(report.get("width")))
            row.details["system"] = devices.system(user_agent)
        rows.append(row)
    return rows


def shared_report(link: SharedVideo, report: object, user_agent: str = "") -> None:
    """What a shared video's page reports to POST /api/shared/<token>/seen/: its plays,
    downloads, presses of the round play button and other presses, videos that failed to load,
    its question coming on screen, steps in its feedback box (activity/box_steps.py), presses of
    a locked Download, looks at the box it opens and how long it was on screen, stored on the
    link with no account, with the viewer's id, device and browser (spec #1971)."""
    if not settings.ACTIVITY_RECORDING or not isinstance(report, Mapping):
        return
    with never_breaks("shared_seen"):
        now = timezone.now()
        page = _text(report.get("page"), ID_LIMIT)
        viewer = viewer_id(report.get("viewer"))
        rows = []
        for raw in _listed(report.get("rows")):
            kind = _FROM_A_SHARED_PAGE.get(_kind(raw))
            if kind is None:
                continue
            if kind == Row.Kind.SHARED_DOWNLOAD and not raw.get("download"):
                kind = Row.Kind.SHARED_CLICK
            row = _row(raw, now, page, None)
            if row is None:
                continue
            row.kind = kind
            row.shared_video = link
            row.session_id = link.attachment.message.session_id
            row.viewer = viewer
            if kind == Row.Kind.SHARED_CLICK:
                row.details = {
                    name: value
                    for name, value in row.details.items()
                    if name in _SHARED_CLICK_KEEPS
                }
            if kind == Row.Kind.SHARED_OFFER:
                row.details["where"] = founder_video.SENT_AD
            if user_agent:
                row.details |= _device(user_agent)
            rows.append(row)
        _store(rows, None)


def pay_report(
    user: AbstractBaseUser | AnonymousUser | None, report: object, user_agent: str = ""
) -> None:
    """What the pay link's page reports to POST /api/pay/seen/: looks at the offer's box, kept on
    the shop's account when it is signed in, else with the viewer's id."""
    if not settings.ACTIVITY_RECORDING or not isinstance(report, Mapping):
        return
    with never_breaks("pay_seen"):
        now = timezone.now()
        page = _text(report.get("page"), ID_LIMIT)
        account = user if isinstance(user, User) and records(user) else None
        rows = []
        for raw in _listed(report.get("rows"))[:MOST_PAY_LOOKS]:
            row = _row(raw, now, page, None) if _kind(raw) == Row.Kind.OFFER_SEEN else None
            if row is None or row.play is None or not founder_video.is_ours(row.details):
                continue
            row.user = account
            row.viewer = "" if account else viewer_id(report.get("viewer"))
            row.details.pop("session", None)
            row.details["where"] = founder_video.PAY_LINK
            if user_agent:
                row.details |= _device(user_agent)
            rows.append(row)
        _store(rows, None)


def box_did(
    link: SharedVideo, viewer: str, steps: list[dict[str, Any]], look: box_steps.Look
) -> None:
    """Keeps the steps one saved answer took in the feedback box (ticket #2112), in their
    order."""
    if not settings.ACTIVITY_RECORDING or not steps:
        return
    with never_breaks("box_step"):
        now = timezone.now()
        Row.objects.bulk_create(
            Row(
                kind=Row.Kind.SHARED_ASKED,
                at=now + timedelta(microseconds=place),
                page=look.page,
                shared_video=link,
                session_id=link.attachment.message.session_id,
                viewer=viewer,
                details=step
                | {"video_at": look.video_at}
                | ({"box": look.box} if step["step"] == "sent" else {})
                | (_device(look.user_agent) if look.user_agent else {}),
            )
            for place, step in enumerate(steps)
        )


def box_look(said: Mapping[str, Any], user_agent: str) -> box_steps.Look:
    """What the page says about where an answer came from."""
    return box_steps.Look(
        page=_text(said.get("page"), ID_LIMIT),
        video_at=box_steps.seconds_in(said.get("video_at")),
        box=box_steps.box(said.get("box")),
        user_agent=user_agent,
    )


@contextmanager
def never_breaks(what: str) -> Iterator[None]:
    try:
        with transaction.atomic():
            yield
    except Exception as error:
        monitoring.failed("activity_not_recorded", f"{what}: {type(error).__name__}: {error}")


def _listed(rows: object) -> list[Mapping[str, Any]]:
    if not isinstance(rows, list):
        return []
    return [row for row in rows[:MOST_ROWS] if isinstance(row, Mapping)]


def _kind(raw: Mapping[str, Any]) -> str:
    return _text(raw.get("kind"), WORD_LIMIT)


def _chat_id(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _pixels(value: object) -> int | None:
    size = _number(value)
    return int(size) if size is not None and 0 < size < 100_000 else None


def _active_seconds(report: Mapping[str, Any]) -> float:
    active = _number(report.get("active_ms")) or 0.0
    return min(max(active, 0.0) / 1000, OLDEST.total_seconds())


def _ping(
    user: User,
    page: str,
    report: Mapping[str, Any],
    user_agent: str,
    network: str,
    now: datetime,
) -> None:
    """Start or extend the page load's open visit when it says it is on screen, else end it.
    An open visit is unique per page load, so starting one that is already open extends it
    instead; one with no call for timeline.LIVE ended when it was last seen (its hide call
    was lost: a phone locked, a laptop slept), so the page starts a new one."""
    open_visit = Visit.objects.filter(user=user, page=page, ended_at__isnull=True)
    active = _active_seconds(report)
    if report.get("visible") is not True:
        # A page from before spec #2138 says only that it is off the screen, not why.
        left = report.get("left")
        how = left if left in Visit.EndedHow.values else ""
        ended = open_visit.update(
            ended_at=now,
            last_seen_at=now,
            ended_how=how,
            active_seconds=F("active_seconds") + active,
        )
        if not ended and how == Visit.EndedHow.CLOSED:
            # A browser says a tab is hidden just before it says it closes.
            Visit.objects.filter(
                user=user, page=page, ended_at__gte=now - JUST_HIDDEN, ended_how="hidden"
            ).update(ended_how=how)
        return
    open_visit.filter(last_seen_at__lt=now - timeline.LIVE).update(ended_at=F("last_seen_at"))
    width = _pixels(report.get("width"))
    _open_visit(
        Visit(
            user=user,
            page=page,
            started_at=now,
            last_seen_at=now,
            device=devices.device(user_agent, width),
            browser=devices.browser(user_agent),
            width=width,
            height=_pixels(report.get("height")),
            active_seconds=active,
            viewer=viewer_id(report.get("viewer")),
        ),
        network,
    )


# A call on a visit already open adds the time the person was doing something, in the database, so
# two at once both count. An older page's call, with no viewer id or height, blanks neither.
_EXTEND = """
ON CONFLICT ("user_id", "page", "ended_at") DO UPDATE SET
    "last_seen_at" = GREATEST("activity_visit"."last_seen_at", EXCLUDED."last_seen_at"),
    "device" = EXCLUDED."device",
    "browser" = EXCLUDED."browser",
    "width" = EXCLUDED."width",
    "height" = COALESCE(EXCLUDED."height", "activity_visit"."height"),
    "viewer" = COALESCE(NULLIF(EXCLUDED."viewer", ''), "activity_visit"."viewer"),
    "active_seconds" = "activity_visit"."active_seconds" + EXCLUDED."active_seconds",
    "by_staff" = "activity_visit"."by_staff" OR EXCLUDED."by_staff"
"""


def _open_visit(visit: Visit, network: str) -> None:
    given = [field for field in Visit._meta.concrete_fields if not field.primary_key]
    given = [field for field in given if field.name != "by_staff"]
    columns = ", ".join(f'"{field.column}"' for field in given)
    values = [
        field.get_db_prep_save(field.pre_save(visit, add=True), connection) for field in given
    ]
    by_staff, asked = staff_looks.probably_staff(visit.viewer, network, visit.started_at)
    marks = ", ".join(["%s"] * len(given))
    sql = f'INSERT INTO "activity_visit" ({columns}, "by_staff") VALUES ({marks}, {by_staff})'
    with connection.cursor() as cursor:
        cursor.execute(sql + _EXTEND, [*values, *asked])


def _row(raw: Mapping[str, Any], now: datetime, page: str, chat: object) -> Row | None:
    """The row one reported thing makes, before its file and chat are checked. Every
    string is cut to its limit; what a person typed is never among them. A row kept from an
    earlier page load names its own `page`."""
    ago = max(_number(raw.get("ago_ms")) or 0.0, 0.0)
    at = now - timedelta(seconds=min(ago / 1000, OLDEST.total_seconds()))
    kind: Row.Kind | None = None
    details: dict[str, Any] = {"session": _chat_id(raw.get("session", chat))}
    # A row's own id, by its old name on a page from before spec #2138.
    play = _text(raw.get("id"), ID_LIMIT) or _text(raw.get("play"), ID_LIMIT) or None
    match given := _kind(raw):
        case "click" if raw.get("download"):
            kind = Row.Kind.DOWNLOAD
            details |= {
                "name": _text(raw.get("name"), NAME_LIMIT),
                "area": _text(raw.get("area"), NAME_LIMIT),
                "video": reported.address(raw.get("download")),
            }
        case "click":
            details |= {
                "name": _text(raw.get("name"), NAME_LIMIT),
                "role": _text(raw.get("role"), WORD_LIMIT),
                "area": _text(raw.get("area"), NAME_LIMIT),
                "control": raw.get("control") is not False,
            } | reported.details(given, raw)
        case "typing":
            details |= {
                "name": _text(raw.get("name"), NAME_LIMIT),
                "area": _text(raw.get("area"), NAME_LIMIT),
            } | reported.details(given, raw)
        case "failed_call":
            status = _number(raw.get("status"))
            details |= {
                "method": _text(raw.get("method"), WORD_LIMIT),
                "path": reported.cut_path(_text(raw.get("path"), ADDRESS_LIMIT)),
                "status": int(status) if status is not None else 0,
                "said": _text(raw.get("said"), SAID_LIMIT),
                "code": _text(raw.get("code"), WORD_LIMIT),
            } | reported.details(given, raw)
        case "video_failed":
            error = _number(raw.get("error"))
            details |= {
                "video": reported.address(raw.get("video")),
                "error": int(error) if error is not None else None,
            } | reported.details(given, raw)
        case "out_of_ads_shown":
            pass
        case "pressed":
            kind = Row.Kind.SHARED_PRESSED
            details["video"] = reported.address(raw.get("video"))
        case "play":
            if play is None:
                return None
            details |= {
                "video": reported.address(raw.get("video")),
                "from": reported.amount(raw.get("from")),
                "furthest": reported.amount(raw.get("furthest")) or 0.0,
                "length": reported.amount(raw.get("length")),
                "ended": raw.get("ended") is True,
                # When the page last reported the play: watch emails wait until it stops.
                "reported": now.isoformat(timespec="microseconds"),
            } | reported.details(given, raw)
        case "stay":
            kind = Row.Kind.SHARED_STAY
            details |= reported.details(kind, raw)
        case "question_seen":
            kind = Row.Kind.SHARED_ASKED
        case "box_step":
            kind = Row.Kind.SHARED_ASKED
            if raw.get("step") not in box_steps.FROM_THE_PAGE:
                return None
            details |= {"step": raw["step"], "video_at": box_steps.seconds_in(raw.get("video_at"))}
            if raw["step"] == "writing":
                details["box"] = box_steps.box(raw.get("box"))
        case "download_locked":
            kind = Row.Kind.SHARED_LOCKED
        case "offer_seen":
            details["where"] = _text(raw.get("where"), WORD_LIMIT)
            details |= founder_video.details(raw, _number)
        case "chat_shown":
            pass
        case _ if given in reported.WHOLE:
            details |= reported.details(given, raw)
        case _:
            return None
    return Row(
        kind=kind or Row.Kind(given),
        at=at,
        page=_text(raw.get("page"), ID_LIMIT) or page,
        play=play,
        details=details,
    )


@dataclass
class _File:
    session_id: uuid.UUID
    what: str
    ad: int | None
    scene: int | None


# What a file an ad made is, by its kind. Every kind not here is a picture.
_MADE: dict[str, str] = {
    ProducedItem.Kind.FINISHED_AD: "finished_ad",
    ProducedItem.Kind.CLIP: "clip",
    ProducedItem.Kind.VOICE: "sound",
    ProducedItem.Kind.LINE_AUDIO: "sound",
    ProducedItem.Kind.MUSIC: "sound",
}


class _OwnFiles:
    """The chats an account owns among those its rows name, and what each file its rows
    played, downloaded or opened is: finished ad N, scene N's clip, a video the owner sent, a
    sound or a picture, by matching the file to the chat's attachments and what the ads made.
    One query."""

    def __init__(self, user: User) -> None:
        self.user = user
        self.chats: set[uuid.UUID] = set()
        self.files: dict[str, _File] = {}

    def look_up(self, rows: list[Row]) -> None:
        chats = {row.details["session"] for row in rows if row.details.get("session")}
        files = {_file_key(_file_of(row.details)) for row in rows}
        files.discard("")
        # A preview copy played is its finished ad played.
        previews = [file for file in files if preview_copy.is_preview(file)]
        clean_of: dict[str, str] = (
            dict(
                ProducedItem.objects.filter(
                    job__session__owner=self.user, preview_file__in=previews
                ).values_list("preview_file", "file")
            )
            if previews
            else {}
        )
        files |= set(clean_of.values())
        if not chats and not files:
            return
        nothing = Value(None, output_field=IntegerField())
        owned = (
            Session.objects.filter(owner=self.user, pk__in=chats)
            .order_by()
            .values_list("pk", Value(""), nothing, nothing, Value("session"), Value(""))
        )
        made = (
            ProducedItem.objects.filter(job__session__owner=self.user, file__in=files)
            .order_by()
            .values_list(
                "job__session_id", "file", "job__number", "scene__number", "kind", Value("")
            )
        )
        shown = (
            Attachment.objects.filter(message__session__owner=self.user, file__in=files)
            .order_by()
            .values_list("message__session_id", "file", "ad", "scene", "message__role", "kind")
        )
        found: list[tuple[uuid.UUID, str, int | None, int | None, str, str]] = list(
            owned.union(made, shown, all=True).order_by()
        )
        for chat, file, number, scene, what, kind in found:
            if what == "session":
                self.chats.add(chat)
            elif what in ProducedItem.Kind.values:
                self.files[file] = _File(chat, _MADE.get(what, "picture"), number, scene)
            elif file not in self.files:
                if kind == Attachment.Kind.VIDEO:
                    kind = "own_video" if what == Message.Role.USER else "video"
                self.files[file] = _File(chat, kind, number, scene)
        for preview, clean in clean_of.items():
            if clean in self.files:
                self.files[preview] = self.files[clean]


def _file_of(details: Mapping[str, Any]) -> str:
    """The address of the file a row is about: what it played or downloaded, whose menu it opened,
    or where its link leads."""
    return str(details.get("video") or details.get("file") or details.get("to") or "")


def _file_key(address: str) -> str:
    """The file store's key of a /media/ address, or blank for any other address."""
    path = unquote(urlsplit(address).path)
    return path.removeprefix(settings.MEDIA_URL) if path.startswith(settings.MEDIA_URL) else ""


def _store(rows: list[Row], files: _OwnFiles | None) -> None:
    """Keep each row once. One whose id is stored already makes no second row; if it is of a kind
    that grows, its stored row takes what the later report adds (_GROW). One whose id another
    account or link already holds is left alone. A row naming a chat that isn't the account's
    keeps no chat."""
    if files is not None:
        files.look_up(rows)
    for row in rows:
        _place(row, files)
    # One insert can't meet the same id twice, so a second report of a row goes in the next one.
    waiting = rows
    while waiting:
        given: dict[str, Row] = {}
        again = [row for row in waiting if row.play and given.setdefault(row.play, row) is not row]
        second = {id(row) for row in again}
        _insert([row for row in waiting if id(row) not in second])
        waiting = again


_FIELDS = [field for field in Row._meta.concrete_fields if not field.primary_key]
# The kinds sent again with the same id as they change. Every other kind is stored once.
_GROWING = (
    Row.Kind.PLAY,
    Row.Kind.SHARED_PLAY,
    Row.Kind.OFFER_SEEN,
    Row.Kind.SHARED_OFFER,
    Row.Kind.TYPING,
    Row.Kind.SCROLL,
    Row.Kind.FAILED_CALL,
    Row.Kind.APP_ERROR,
    Row.Kind.OFFLINE,
    Row.Kind.SHARED_STAY,
)
# Numbers that only go up while a row grows, so they also say which of two reports is the later.
_COUNTED = (
    "furthest",
    "watched",
    "starts",
    "pauses",
    "seeks",
    "back",
    "waited",
    "stalled",
    "silent",
    "seconds",
    "active_seconds",
    "times",
)
# What else keeps the greatest: `true` is greater than `false` and a later time than an earlier.
_GREATEST = (
    *_COUNTED,
    "rate",
    "ended",
    "started",
    "sound",
    "fullscreen",
    "pasted",
    "up",
    "scrolled",
    "reported",
)
_NEWEST = ("length", "chars", "stopped", "reached")


def _sql_words(words: Iterable[str]) -> str:
    return ", ".join(f"'{word}'" for word in words)


# How a stored row takes a later report of itself, in the database, where the row is locked, so
# two calls at once never take it backwards. Any other detail stays as it was first told, and so
# do the row's time, chat and page. The details that take the newest are left alone by a report
# that is `behind` (a slow call landing after a faster one), which one of its counted numbers
# being smaller says; the furthest second may differ by a rounding. A blank `stopped` says the
# play goes on, which only a report that got further can say.
_GROW = f"""
ON CONFLICT ("play") DO UPDATE SET "details" = "activity_row"."details" || (
    SELECT COALESCE(jsonb_object_agg(said."key", CASE
        WHEN COALESCE("activity_row"."details"->said."key", 'null') = 'null' THEN said."value"
        WHEN said."key" IN ({_sql_words(_GREATEST)})
            THEN GREATEST("activity_row"."details"->said."key", said."value")
        WHEN said."key" IN ({_sql_words(_NEWEST)})
            AND said."value" <> 'null'
            AND NOT COALESCE(count.behind, false)
            AND (
                said."value" <> '""'
                OR (said."key" = 'stopped' AND COALESCE(count.further, false))
            )
            THEN said."value"
        ELSE "activity_row"."details"->said."key"
    END), '{{}}')
    FROM jsonb_each(EXCLUDED."details") AS said
    CROSS JOIN (
        SELECT
            bool_or(
                (EXCLUDED."details"->>"name")::float
                < ("activity_row"."details"->>"name")::float
                    - CASE "name" WHEN 'furthest' THEN 1 ELSE 0 END
            ) AS behind,
            bool_or(
                (EXCLUDED."details"->>"name")::float
                > ("activity_row"."details"->>"name")::float
            ) AS further
        FROM unnest(ARRAY[{_sql_words(_COUNTED)}]) AS "name"
    ) AS count
)
WHERE "activity_row"."kind" = EXCLUDED."kind"
    AND EXCLUDED."kind" IN ({_sql_words(_GROWING)})
    AND "activity_row"."user_id" IS NOT DISTINCT FROM EXCLUDED."user_id"
    AND "activity_row"."shared_video_id" IS NOT DISTINCT FROM EXCLUDED."shared_video_id"
    AND (
        EXCLUDED."user_id" IS NOT NULL
        OR EXCLUDED."shared_video_id" IS NOT NULL
        OR "activity_row"."viewer" = EXCLUDED."viewer"
    )
"""


def _insert(rows: list[Row]) -> None:
    columns = ", ".join(f'"{field.column}"' for field in _FIELDS)
    one = "(" + ", ".join(["%s"] * len(_FIELDS)) + ")"
    values = [
        field.get_db_prep_save(field.pre_save(row, add=True), connection)
        for row in rows
        for field in _FIELDS
    ]
    sql = f'INSERT INTO "activity_row" ({columns}) VALUES {", ".join([one] * len(rows))}'
    with connection.cursor() as cursor:
        cursor.execute(sql + _GROW, values)


def _place(row: Row, files: _OwnFiles | None) -> None:
    """Put the row in its chat, say what its file is, and cut where its link leads unless that is
    a file of the account's own."""
    chat = row.details.pop("session", None)
    if files is not None:
        row.session_id = chat if chat in files.chats else None
        file = files.files.get(_file_key(_file_of(row.details)))
        if file is not None:
            row.session_id = file.session_id
            row.details |= {"what": file.what, "ad": file.ad, "scene": file.scene}
            return
    for name in ("file", "to"):
        if (address := row.details.get(name, "")).startswith("/"):
            row.details[name] = reported.cut_path(address)
