"""The one door that writes activity (spec #1766): what the page reports, what a shared
link's page reports, and what the server records itself. Nothing here ever breaks the
request it runs in: a write that fails is reported to Sentry and dropped.

Staff and the machine account are never recorded. A shared link's opens, plays and
downloads are recorded whoever made the link, unless the viewer is signed in as staff."""

import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlsplit

from django.conf import settings
from django.contrib import auth
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AnonymousUser, User
from django.db import transaction
from django.db.models import IntegerField, Value
from django.http import HttpRequest
from django.utils import timezone

from accounts.auth import MACHINE_USERNAME
from accounts.models import Invite, SignUpLink
from adforge import monitoring
from chat.models import Attachment, Session, SharedVideo
from jobs.models import ProducedItem

from . import devices
from .models import Row, Visit

MOST_ROWS = 200
NAME_LIMIT = 80
SAID_LIMIT = 200
ADDRESS_LIMIT = 500
WORD_LIMIT = 20
ID_LIMIT = 64
# A page keeps rows it could not send for its next call; one older than this is junk.
OLDEST = timedelta(days=1)

# What the page may report. Anything else is skipped.
_FROM_THE_APP = {
    Row.Kind.CHAT_SHOWN,
    Row.Kind.CLICK,
    Row.Kind.TYPING,
    Row.Kind.FAILED_CALL,
    Row.Kind.PLAY,
    Row.Kind.OFFER_SEEN,
}
# What a shared video's page may report, and the kind each is stored as.
_FROM_A_SHARED_PAGE = {"play": Row.Kind.SHARED_PLAY, "click": Row.Kind.SHARED_DOWNLOAD}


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
) -> None:
    """One row the server records itself, now: a sign-in or sign-out of `user`, a shared
    link opened, a sign-up or invite link opened. With `user_agent`, the row keeps the
    device and browser. A link's rows have no account; staff's own are left out."""
    if not settings.ACTIVITY_RECORDING:
        return
    if user is not None and not records(user):
        return
    with _never_breaks(kind):
        row = Row(
            user=user if isinstance(user, User) else None,
            kind=kind,
            at=timezone.now(),
            shared_video=shared_video,
            session_id=shared_video.attachment.message.session_id if shared_video else None,
            sign_up_link=sign_up_link if isinstance(sign_up_link, SignUpLink) else None,
            invite=sign_up_link if isinstance(sign_up_link, Invite) else None,
        )
        if user_agent:
            row.details = {
                "device": devices.device(user_agent),
                "browser": devices.browser(user_agent),
            }
        row.save()


def page_report(user: AbstractBaseUser | AnonymousUser, report: object, user_agent: str) -> None:
    """What the app's page reports in one call to POST /api/seen/: a ping that starts,
    extends or ends the visit of its page load, and the rows it queued. At most three
    queries and one insert."""
    if not records(user) or not isinstance(report, Mapping):
        return
    assert isinstance(user, User)
    with _never_breaks("seen"):
        now = timezone.now()
        page = _text(report.get("page"), ID_LIMIT)
        if page:
            _ping(user, page, report, user_agent, now)
        given = [
            _row(raw, now, page, report.get("session"))
            for raw in _listed(report.get("rows"))
            if raw.get("kind") in _FROM_THE_APP
        ]
        rows = [row for row in given if row is not None]
        for row in rows:
            row.user = user
        _store(rows, _OwnVideos(user))


def shared_report(link: SharedVideo, report: object) -> None:
    """What a shared video's page reports to POST /api/shared/<token>/seen/: its plays and
    downloads only, stored on the link with no account."""
    if not settings.ACTIVITY_RECORDING or not isinstance(report, Mapping):
        return
    with _never_breaks("shared_seen"):
        now = timezone.now()
        page = _text(report.get("page"), ID_LIMIT)
        rows = []
        for raw in _listed(report.get("rows")):
            kind = _FROM_A_SHARED_PAGE.get(str(raw.get("kind")))
            if kind is None or (kind == Row.Kind.SHARED_DOWNLOAD and not raw.get("download")):
                continue
            row = _row(raw, now, page, None)
            if row is None:
                continue
            row.kind = kind
            row.shared_video = link
            row.session_id = link.attachment.message.session_id
            row.details.pop("session", None)
            rows.append(row)
        _store(rows, None)


@contextmanager
def _never_breaks(what: str) -> Iterator[None]:
    try:
        with transaction.atomic():
            yield
    except Exception as error:
        monitoring.failed("activity_not_recorded", f"{what}: {type(error).__name__}: {error}")


def _listed(rows: object) -> list[Mapping[str, Any]]:
    if not isinstance(rows, list):
        return []
    return [row for row in rows[:MOST_ROWS] if isinstance(row, Mapping)]


def _text(value: object, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _chat_id(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _ping(user: User, page: str, report: Mapping[str, Any], user_agent: str, now: datetime) -> None:
    """Start or extend the page load's open visit when it says it is on screen, else end it.
    One query either way: an open visit is unique per page load, so starting one that is
    already open extends it instead."""
    if report.get("visible") is not True:
        Visit.objects.filter(user=user, page=page, ended_at__isnull=True).update(
            ended_at=now, last_seen_at=now
        )
        return
    width = _number(report.get("width"))
    width_px = int(width) if width is not None and 0 < width < 100_000 else None
    replay = _text(report.get("replay"), ADDRESS_LIMIT)
    replay = replay if settings.REPLAY_SITE and replay.startswith(settings.REPLAY_SITE) else ""
    visit = Visit(
        user=user,
        page=page,
        started_at=now,
        last_seen_at=now,
        device=devices.device(user_agent, width_px),
        browser=devices.browser(user_agent),
        width=width_px,
        replay=replay,
    )
    Visit.objects.bulk_create(
        [visit],
        update_conflicts=True,
        unique_fields=["user", "page", "ended_at"],
        update_fields=["last_seen_at", "device", "browser", "width", *(["replay"] * bool(replay))],
    )


def _row(raw: Mapping[str, Any], now: datetime, page: str, chat: object) -> Row | None:
    """The row one reported thing makes, before its video and chat are checked. Every
    string is cut to its limit; what a person typed is never among them."""
    ago = _number(raw.get("ago_ms")) or 0.0
    at = now - min(timedelta(milliseconds=max(ago, 0.0)), OLDEST)
    kind: Row.Kind | None = None
    details: dict[str, Any] = {"session": _chat_id(raw.get("session", chat))}
    play: str | None = None
    match raw.get("kind"):
        case "click" if raw.get("download"):
            kind = Row.Kind.DOWNLOAD
            details |= {
                "name": _text(raw.get("name"), NAME_LIMIT),
                "area": _text(raw.get("area"), NAME_LIMIT),
                "video": _text(raw.get("download"), ADDRESS_LIMIT),
            }
        case "click":
            details |= {
                "name": _text(raw.get("name"), NAME_LIMIT),
                "role": _text(raw.get("role"), WORD_LIMIT),
                "area": _text(raw.get("area"), NAME_LIMIT),
                "control": raw.get("control") is not False,
            }
        case "typing":
            details |= {
                "name": _text(raw.get("name"), NAME_LIMIT),
                "area": _text(raw.get("area"), NAME_LIMIT),
            }
        case "failed_call":
            status = _number(raw.get("status"))
            details |= {
                "method": _text(raw.get("method"), WORD_LIMIT),
                "path": _text(raw.get("path"), ADDRESS_LIMIT).split("?", 1)[0],
                "status": int(status) if status is not None else 0,
                "said": _text(raw.get("said"), SAID_LIMIT),
            }
        case "play":
            play = _text(raw.get("play"), ID_LIMIT)
            if not play:
                return None
            details |= {
                "video": _text(raw.get("video"), ADDRESS_LIMIT),
                "furthest": _number(raw.get("furthest")) or 0.0,
                "length": _number(raw.get("length")),
                "ended": raw.get("ended") is True,
            }
        case "offer_seen":
            details["where"] = _text(raw.get("where"), WORD_LIMIT)
        case "chat_shown":
            pass
        case _:
            return None
    return Row(kind=kind or Row.Kind(raw["kind"]), at=at, page=page, play=play, details=details)


@dataclass
class _Video:
    session_id: uuid.UUID
    what: str
    ad: int | None
    scene: int | None


class _OwnVideos:
    """The chats an account owns among those its rows name, and what each video its rows
    played or downloaded is: finished ad N, scene N's clip, or a video the owner sent, by
    matching the file to the chat's attachments and what the ads made. One query."""

    def __init__(self, user: User) -> None:
        self.user = user
        self.chats: set[uuid.UUID] = set()
        self.videos: dict[str, _Video] = {}

    def look_up(self, rows: list[Row]) -> None:
        chats = {row.details["session"] for row in rows if row.details.get("session")}
        files = {_file_key(row.details["video"]) for row in rows if row.details.get("video")}
        files.discard("")
        if not chats and not files:
            return
        nothing = Value(None, output_field=IntegerField())
        owned = (
            Session.objects.filter(owner=self.user, pk__in=chats)
            .order_by()
            .values_list("pk", Value(""), nothing, nothing, Value("session"))
        )
        made = (
            ProducedItem.objects.filter(job__session__owner=self.user, file__in=files)
            .order_by()
            .values_list("job__session_id", "file", "job__number", "scene__number", "kind")
        )
        shown = (
            Attachment.objects.filter(
                message__session__owner=self.user, kind=Attachment.Kind.VIDEO, file__in=files
            )
            .order_by()
            .values_list("message__session_id", "file", "ad", "scene", "message__role")
        )
        found: list[tuple[uuid.UUID, str, int | None, int | None, str]] = list(
            owned.union(made, shown, all=True).order_by()
        )
        for chat, file, number, scene, what in found:
            if what == "session":
                self.chats.add(chat)
            elif what in ProducedItem.Kind.values:
                self.videos[file] = _Video(chat, what, number, scene)
            elif file not in self.videos:
                self.videos[file] = _Video(
                    chat, "own_video" if what == "user" else "video", number, scene
                )


def _file_key(address: str) -> str:
    """The file store's key of a /media/ address, or blank for any other address."""
    path = unquote(urlsplit(address).path)
    return path.removeprefix(settings.MEDIA_URL) if path.startswith(settings.MEDIA_URL) else ""


def _seen_plays(rows: list[Row]) -> dict[str, Row]:
    """The rows already kept for the plays these rows report again. One query, only when
    there are plays."""
    plays = [row.play for row in rows if row.play]
    if not plays:
        return {}
    kept = Row.objects.filter(play__in=plays).only(
        "play", "details", "user", "shared_video", "kind", "at"
    )
    return {row.play: row for row in kept if row.play}


def _store(rows: list[Row], videos: _OwnVideos | None) -> None:
    """Keep the rows in one insert. A play reported again updates its row instead, keeping
    the furthest second reached and that it ended; one whose id another account or link
    already holds is dropped. A row naming a chat that isn't the account's keeps no chat."""
    seen = _seen_plays(rows)
    plays: dict[str, Row] = {}
    fresh: list[Row] = []
    for row in rows:
        if row.play is None:
            fresh.append(row)
            continue
        earlier = plays.get(row.play) or seen.get(row.play)
        if earlier is None:
            plays[row.play] = row
            fresh.append(row)
            continue
        if (earlier.user_id, earlier.shared_video_id) != (row.user_id, row.shared_video_id):
            continue
        earlier.details = earlier.details | {
            "furthest": max(earlier.details.get("furthest") or 0.0, row.details["furthest"]),
            "ended": bool(earlier.details.get("ended")) or row.details["ended"],
            "length": row.details.get("length") or earlier.details.get("length"),
        }
        plays[row.play] = earlier
    if videos is not None:
        videos.look_up(fresh)
    for row in fresh:
        _place(row, videos)
    # New objects, so the one insert holds no row with a primary key (Django would split it).
    again = [
        Row(
            user_id=row.user_id,
            shared_video_id=row.shared_video_id,
            kind=row.kind,
            at=row.at,
            play=play,
            details=row.details,
        )
        for play, row in plays.items()
        if play in seen
    ]
    if fresh or again:
        Row.objects.bulk_create(
            fresh + again, update_conflicts=True, unique_fields=["play"], update_fields=["details"]
        )


def _place(row: Row, videos: _OwnVideos | None) -> None:
    """Put the row in its chat, and say what its video is."""
    chat = row.details.pop("session", None)
    if videos is None:
        return
    row.session_id = chat if chat in videos.chats else None
    video = videos.videos.get(_file_key(row.details.get("video", "")))
    if video is not None:
        row.session_id = video.session_id
        row.details |= {"what": video.what, "ad": video.ad, "scene": video.scene}
