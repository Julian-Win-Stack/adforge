"""The one door that writes activity (spec #1766): what the page reports, what a shared
link's page reports, and what the server records itself. Nothing here ever breaks the
request it runs in: a write that fails is reported to Sentry and dropped.

Staff and the machine account are never recorded. A shared link's opens, plays and
downloads are recorded whoever made the link, unless the viewer is signed in as staff."""

import re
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
from django.db import connection, transaction
from django.db.models import F, IntegerField, Value
from django.http import HttpRequest
from django.utils import timezone

from accounts.auth import MACHINE_USERNAME
from accounts.models import Invite, SignUpLink
from adforge import monitoring
from chat.models import Attachment, Session, SharedVideo
from jobs import preview_copy
from jobs.models import ProducedItem
from outreach.models import ShopLink

from . import box_steps, devices, founder_video, timeline
from .models import Row, Visit

MOST_ROWS = 200
NAME_LIMIT = 80
SAID_LIMIT = 200
ADDRESS_LIMIT = 500
WORD_LIMIT = 20
ID_LIMIT = 64
# A page keeps rows it could not send for its next call; one older than this is junk.
OLDEST = timedelta(days=1)
# The pay link's page takes reports from anyone, and holds one box: a call brings one look, or two
# when the video was changed meanwhile.
MOST_PAY_LOOKS = 5

# What the page may report. Anything else is skipped.
_FROM_THE_APP = {
    Row.Kind.CHAT_SHOWN,
    Row.Kind.CLICK,
    Row.Kind.TYPING,
    Row.Kind.FAILED_CALL,
    Row.Kind.PLAY,
    Row.Kind.OFFER_SEEN,
    Row.Kind.VIDEO_FAILED,
    Row.Kind.OUT_OF_ADS_SHOWN,
}
# What a shared video's page may report, and the kind each is stored as.
_FROM_A_SHARED_PAGE = {
    "play": Row.Kind.SHARED_PLAY,
    "click": Row.Kind.SHARED_DOWNLOAD,
    "pressed": Row.Kind.SHARED_PRESSED,
    "video_failed": Row.Kind.SHARED_FAILED,
    "question_seen": Row.Kind.SHARED_ASKED,
    "download_locked": Row.Kind.SHARED_LOCKED,
    "box_step": Row.Kind.SHARED_ASKED,
    "offer_seen": Row.Kind.SHARED_OFFER,
}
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
) -> None:
    """One row the server records itself, now: a sign-in or sign-out of `user`, a shared
    link opened, a sign-up or invite link or a shop's own link opened. With `user_agent`,
    the row keeps the device and browser; with `viewer`, the row of a shared link or a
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
        row.save()


def viewer_id(given: object) -> str:
    """The viewer id a watch page sent, or blank when it is missing or not a plain id."""
    return given if isinstance(given, str) and _PLAIN_ID.fullmatch(given) else ""


def _device(user_agent: str) -> dict[str, str]:
    return {"device": devices.device(user_agent), "browser": devices.browser(user_agent)}


def page_report(user: AbstractBaseUser | AnonymousUser, report: object, user_agent: str) -> None:
    """What the app's page reports in one call to POST /api/seen/: a ping that starts,
    extends or ends the visit of its page load, and the rows it queued. At most three
    queries and one insert of rows."""
    if not records(user) or not isinstance(report, Mapping):
        return
    assert isinstance(user, User)
    with never_breaks("seen"):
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


def shared_report(link: SharedVideo, report: object, user_agent: str = "") -> None:
    """What a shared video's page reports to POST /api/shared/<token>/seen/: its plays,
    downloads, presses of the round play button, videos that failed to load, its question
    coming on screen, steps in its feedback box (activity/box_steps.py), presses of a locked
    Download and looks at the box it opens, stored on the link with no account, with the viewer's
    id, device and browser (spec #1971)."""
    if not settings.ACTIVITY_RECORDING or not isinstance(report, Mapping):
        return
    with never_breaks("shared_seen"):
        now = timezone.now()
        page = _text(report.get("page"), ID_LIMIT)
        viewer = viewer_id(report.get("viewer"))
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
            row.viewer = viewer
            row.details.pop("session", None)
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
            row = _row(raw, now, page, None) if raw.get("kind") == Row.Kind.OFFER_SEEN else None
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
    An open visit is unique per page load, so starting one that is already open extends it
    instead; one with no call for timeline.LIVE ended when it was last seen (its hide call
    was lost: a phone locked, a laptop slept), so the page starts a new one."""
    open_visit = Visit.objects.filter(user=user, page=page, ended_at__isnull=True)
    if report.get("visible") is not True:
        open_visit.update(ended_at=now, last_seen_at=now)
        return
    open_visit.filter(last_seen_at__lt=now - timeline.LIVE).update(ended_at=F("last_seen_at"))
    width = _number(report.get("width"))
    width_px = int(width) if width is not None and 0 < width < 100_000 else None
    viewer = viewer_id(report.get("viewer"))
    visit = Visit(
        user=user,
        page=page,
        started_at=now,
        last_seen_at=now,
        device=devices.device(user_agent, width_px),
        browser=devices.browser(user_agent),
        width=width_px,
        viewer=viewer,
    )
    Visit.objects.bulk_create(
        [visit],
        update_conflicts=True,
        unique_fields=["user", "page", "ended_at"],
        update_fields=[
            "last_seen_at",
            "device",
            "browser",
            "width",
            *(["viewer"] * bool(viewer)),
        ],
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
                "code": _text(raw.get("code"), WORD_LIMIT),
            }
        case "video_failed":
            error = _number(raw.get("error"))
            details |= {
                "video": _text(raw.get("video"), ADDRESS_LIMIT),
                "error": int(error) if error is not None else None,
            }
        case "out_of_ads_shown":
            pass
        case "pressed":
            kind = Row.Kind.SHARED_PRESSED
            details["video"] = _text(raw.get("video"), ADDRESS_LIMIT)
        case "play":
            play = _text(raw.get("play"), ID_LIMIT)
            if not play:
                return None
            details |= {
                "video": _text(raw.get("video"), ADDRESS_LIMIT),
                "from": _number(raw.get("from")),
                "furthest": _number(raw.get("furthest")) or 0.0,
                "length": _number(raw.get("length")),
                "ended": raw.get("ended") is True,
                # When the page last reported the play: watch emails wait until it stops.
                "reported": now.isoformat(),
            }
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
            play = _text(raw.get("play"), ID_LIMIT) or None
            details["where"] = _text(raw.get("where"), WORD_LIMIT)
            details |= founder_video.details(raw, _number)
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
        for preview, clean in clean_of.items():
            if clean in self.videos:
                self.videos[preview] = self.videos[clean]


def _file_key(address: str) -> str:
    """The file store's key of a /media/ address, or blank for any other address."""
    path = unquote(urlsplit(address).path)
    return path.removeprefix(settings.MEDIA_URL) if path.startswith(settings.MEDIA_URL) else ""


def _store(rows: list[Row], videos: _OwnVideos | None) -> None:
    """Keep the rows in one insert. A play, or a look at the offer's box, reported again updates
    its row instead, keeping
    the furthest second reached and that it ended, merged in the database so two calls at
    once never take it backwards; one whose id another account or link already holds is
    left alone. A row naming a chat that isn't the account's keeps no chat."""
    plays: dict[str, Row] = {}
    kept: list[Row] = []
    for row in rows:
        if row.play is None:
            kept.append(row)
            continue
        earlier = plays.get(row.play)
        if earlier is None:
            plays[row.play] = row
            kept.append(row)
            continue
        earlier.details |= _further(earlier.details, row.details)
    if videos is not None:
        videos.look_up(kept)
    for row in kept:
        _place(row, videos)
    if kept:
        _insert(kept)


def _further(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What a later report of the same play or look changes, as _PLAY_AGAIN does in the database."""
    kept: dict[str, Any] = {
        name: max(before.get(name) or 0.0, after[name])
        for name in ("furthest", "silent")
        if name in after
    }
    kept |= {
        name: bool(before.get(name)) or after[name] for name in ("ended", "sound") if name in after
    }
    for name in ("length", "reported"):
        if after.get(name):
            kept[name] = after[name]
    return kept


_FIELDS = [field for field in Row._meta.concrete_fields if not field.primary_key]
# A play's row already kept takes only how far and whether it ended from a later report,
# and only from the account or link that played it. A look at the offer's box also takes how long
# its video played with no sound, and whether they tapped for sound.
_PLAY_AGAIN = """
ON CONFLICT ("play") DO UPDATE SET "details" = "activity_row"."details" || jsonb_build_object(
    'furthest', GREATEST(
        COALESCE(("activity_row"."details"->>'furthest')::float, 0),
        COALESCE((EXCLUDED."details"->>'furthest')::float, 0)
    ),
    'ended', COALESCE(("activity_row"."details"->>'ended')::boolean, false)
        OR COALESCE((EXCLUDED."details"->>'ended')::boolean, false),
    'length', COALESCE(
        NULLIF(EXCLUDED."details"->'length', 'null'::jsonb), "activity_row"."details"->'length'
    ),
    'reported', COALESCE(EXCLUDED."details"->'reported', "activity_row"."details"->'reported')
) || CASE WHEN EXCLUDED."details" ? 'silent' THEN jsonb_build_object(
    'silent', GREATEST(
        COALESCE(("activity_row"."details"->>'silent')::float, 0),
        COALESCE((EXCLUDED."details"->>'silent')::float, 0)
    ),
    'sound', COALESCE(("activity_row"."details"->>'sound')::boolean, false)
        OR COALESCE((EXCLUDED."details"->>'sound')::boolean, false)
) ELSE '{}'::jsonb END
WHERE "activity_row"."kind" = EXCLUDED."kind"
    AND "activity_row"."user_id" IS NOT DISTINCT FROM EXCLUDED."user_id"
    AND "activity_row"."shared_video_id" IS NOT DISTINCT FROM EXCLUDED."shared_video_id"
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
        cursor.execute(sql + _PLAY_AGAIN, values)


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
