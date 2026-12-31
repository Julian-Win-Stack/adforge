import datetime
import json
import mimetypes
import uuid
from collections import defaultdict
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict
from functools import partial, wraps
from typing import Any, NamedTuple, cast
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser, User
from django.core.files.uploadedfile import UploadedFile
from django.core.validators import ProhibitNullCharactersValidator
from django.db import IntegrityError, transaction
from django.db.models import Max, Q, Subquery
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, serializers, status
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.validators import ProhibitSurrogateCharactersValidator

from accounts import ad_limit, founding_offer
from accounts.auth import signed_in
from adforge import file_store
from agents import (
    card_picks,
    dropped_ads,
    one_agent_scenes,
    own_chats,
    page_panel,
    pause,
    plan_card,
    producer_summary,
    send_now,
)
from agents.models import REPLAN_GO, ToolCall
from agents.tasks import (
    another_session_is_busy,
    hold_one_at_a_time_lock,
    waits_for_a_new_message,
    wake_producer,
)
from gateway.gateway import IMAGE_TYPE_NAMES, IMAGE_TYPES
from jobs import (
    card_versions,
    notices,
    owner_checks,
    preview_copy,
    scene_pictures,
    stale,
    step_lines,
    work,
)
from jobs.job_locks import PRODUCT_CARD_LOCK, try_one_at_a_time
from jobs.models import (
    PlanCard,
    ProducedItem,
    Scene,
    SceneAgentRun,
    SceneStep,
)
from jobs.notices import post_notice
from jobs.page import MAX_PHOTO_BYTES, MAX_PHOTOS
from jobs.product_videos import NEVER_ENDING_BYTES
from jobs.tasks import shrink_owner_video
from outreach.models import AutomaticAd

from . import (
    ads_wait,
    ideas_wait,
    marked_fixes,
    messages,
    owner_wait,
    owner_waiting,
    picture_progress,
    session_copy,
    waiting_messages,
)
from . import sent as sent_lists
from .ad_links import newest_ad_files
from .models import (
    Attachment,
    Folder,
    Message,
    Passage,
    Session,
    folders_of,
    sessions_visible_to,
)

# As much as one message may say. Long enough for a brief pasted in one go.
MAX_TEXT_CHARACTERS = 10_000
# The videos the shop owner may attach to one message, and how big each may be, as the video
# formats the app reads (spec #247 point 5: the chat takes a video as it takes a photo). Not
# approved yet: Claude's numbers.
MAX_VIDEOS = 3
# Not a limit on owner videos: only their length is limited (WATCH_VIDEO_MOST_SECONDS, spec
# #1612). This safety stop only keeps one file from filling the machine's disk.
MOST_VIDEO_BYTES = NEVER_ENDING_BYTES
VIDEO_TYPES = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm"}
# The photos the shop owner may send with one scene's note (Julian, Oct 15).
MAX_PHOTOS_PER_NOTE = 3
# As much as the page panel's message may say: a whole product page pasted in one go.
MAX_PASTED_PAGE_CHARACTERS = 200_000
MAX_PASSAGES = 10
ADD_A_NOTE = "Add a note to a reply, or type a message."
_COMMENT_VALIDATORS = (ProhibitNullCharactersValidator(), ProhibitSurrogateCharactersValidator())

# The poll's header saying whether the shop owner's pause holds: "true" or "false".
PAUSED_HEADER = "X-Session-Paused"
# The dropped ad numbers, ascending and comma separated, so the Your ads panel leaves them out.
DROPPED_ADS_HEADER = "X-Dropped-Ads"
READ_UP_TO_HEADER = "X-Producer-Read-Up-To"
PRODUCER_WORKING_HEADER = "X-Producer-Working"
# Whether the chat waits on the shop owner (spec #1377): "true" or "false".
WAITING_ON_OWNER_HEADER = "X-Waiting-On-Owner"
# What the chat's owner may still start in it under the free ad limit, as the chat's ad_limit
# JSON; left out while the chat isn't limited.
AD_LIMIT_HEADER = "X-Ad-Limit"
SCENE_CARD_VERSION_HEADER = "X-Scene-Card-Version"
PENDING_PASTED_PAGES_HEADER = "X-Pending-Pasted-Pages"
STEP_LINE_HEADER = "X-Step-Line"
# What the owner waits for, as JSON (spec #1475): {"for": "ads", "since", "ads", "stage",
# "done", "of"} while the ads they picked are made for the first time. Absent with no wait.
OWNER_WAIT_HEADER = "X-Owner-Wait"
STEP_LINE_FORMAT_HEADER = "X-Step-Line-Format"
MESSAGE_CHANGE_HEADER = "X-Message-Change"
REMOVED_MESSAGES_HEADER = "X-Removed-Messages"
TAKEN_MESSAGES_HEADER = "X-Taken-Messages"
SESSION_NAME_HEADER = "X-Session-Name"
SCENE_PLAN_HEADER = "X-Scene-Plan-Version"
SCENE_PLANS_HEADER = "X-Scene-Plan-Versions"
SCENE_PLAN_STALE_HEADER = "X-Scene-Plan-Stale"

# What the user is told when another session is working: only one works at a time.
ANOTHER_SESSION_IS_BUSY = "Another ad is being made right now. Please try again once it's finished."

# What the page panel is told when its message can't be taken.
PASTE_THE_PAGE = "Paste the text of the product's page."
PAGE_PANEL_NOT_WANTED = "Your product page doesn't need pasting right now."
PASTE_BEING_CHECKED = "Your pasted page is still being checked."
PASTE_TOO_LONG = (
    f"That's too long to use. Paste just the product's part of the page (its name, price, "
    f"description and details), up to {MAX_PASTED_PAGE_CHARACTERS:,} characters."
)
ATTACH_A_PHOTO = "Attach at least one photo of the product with the page's text."


class _FinishedAd(NamedTuple):
    """A session's finished ad as the chat shows it: its ad number, its cuts and its whole
    length in seconds, end card included (None when not kept), its version, and for staff
    where and from which code it was made (spec #1974)."""

    number: int
    cuts: list[dict[str, Any]]
    seconds: float | None
    version: int
    made_on: dict[str, str] | None
    created_at: datetime.datetime
    preview_file: str


def made_on_stamp(
    made_on: dict[str, str] | None, created_at: datetime.datetime
) -> dict[str, str] | None:
    """Where and from which code a finished video was made, and when (spec #1974): None
    before it was kept. A video shown again from an older one keeps that one's time."""
    if not made_on:
        return None
    return {
        "machine": str(made_on.get("machine", "")),
        "branch": str(made_on.get("branch", "")),
        "commit": str(made_on.get("commit", "")),
        "at": str(made_on.get("at") or created_at.isoformat()),
    }


def scene_spans(cuts: list[dict[str, Any]]) -> dict[int, tuple[float, float]]:
    """Where each scene of a finished ad plays, by its number in the cuts: a scene cut in
    several places spans from its first start to its last end."""
    spans: dict[int, tuple[float, float]] = {}
    for cut in cuts:
        scene, start, end = int(cut["scene"]), float(cut["start"]), float(cut["end"])
        had = spans.get(scene, (start, end))
        spans[scene] = (min(had[0], start), max(had[1], end))
    return spans


class AttachmentSerializer(serializers.ModelSerializer[Attachment]):
    url = serializers.SerializerMethodField()
    sent = serializers.SerializerMethodField()
    scene_times = serializers.SerializerMethodField()
    seconds = serializers.SerializerMethodField()
    finished_ad = serializers.SerializerMethodField()

    class Meta:
        model = Attachment
        fields = [
            "position",
            "kind",
            "url",
            "scene",
            "version",
            "sent",
            "note_scene",
            "scene_times",
            "seconds",
            "finished_ad",
        ]

    def get_url(self, attachment: Attachment) -> str:
        """The file's address; for a finished ad, its preview copy's to a viewer who may not
        have the clean one (spec #2083)."""
        finished = self._finished_ad(attachment)
        if finished is None or not self._sees_preview():
            return file_store.url(attachment.file)
        return file_store.url(finished.preview_file or preview_copy.settle_key(attachment.file))

    def _viewer(self) -> AbstractBaseUser | AnonymousUser | None:
        """Who the answer goes to."""
        if "viewer" in self.context:
            viewer: User = self.context["viewer"]
            return viewer
        user: AbstractBaseUser | AnonymousUser | None = getattr(
            self.context.get("request"), "user", None
        )
        return user

    def _sees_preview(self) -> bool:
        """Asked once per answer, however many ads it shows."""
        kept: dict[str, Any] = vars(self.root)
        if "_preview" not in kept:
            kept["_preview"] = founding_offer.sees_preview(self._viewer())
        return bool(kept["_preview"])

    def to_representation(self, instance: Attachment) -> dict[str, Any]:
        data = super().to_representation(instance)
        ad = instance.ad
        if ad is None and instance.clip is not None:
            ad = instance.clip.job.number
        if ad is None and (finished := self._finished_ad(instance)) is not None:
            ad = finished.number
        if ad is not None:
            data["ad"] = ad
        if (finished := self._finished_ad(instance)) is not None:
            data["ad_version"] = finished.version
            if self._staff() and (made := made_on_stamp(finished.made_on, finished.created_at)):
                data["made_on"] = made
        return data

    def _staff(self) -> bool:
        """Whether the answer goes to staff: only theirs say which code made a video."""
        return bool(getattr(self._viewer(), "is_staff", False))

    def get_sent(self, attachment: Attachment) -> dict[str, object] | None:
        """What the clip a video shows was sent, for the scene's card; null for any other
        file. A scene's clip shown before the chat kept which clip it was carries the empty
        sent list, as one made before its sent list was kept does."""
        is_a_clip = attachment.clip_id is not None or (
            attachment.kind == Attachment.Kind.VIDEO and attachment.scene is not None
        )
        return sent_lists.shown(attachment.clip) if is_a_clip else None

    def get_finished_ad(self, attachment: Attachment) -> bool:
        return (
            attachment.kind == Attachment.Kind.VIDEO
            and attachment.scene is None
            and attachment.file in self._finished_ads(attachment.message.session_id)
        )

    def get_scene_times(self, attachment: Attachment) -> list[dict[str, float | int | None]] | None:
        """For a finished ad, where each scene plays in it, in seconds, in the order the
        scenes start: a scene cut in several places spans from its first start to its last
        end. Null for any other file, and for an ad made before its cuts were kept."""
        finished = self._finished_ad(attachment)
        if finished is None or not finished.cuts:
            return None
        cuts = finished.cuts
        spans = scene_spans(cuts)
        current: dict[int, int | None] = {}
        numbers = self._cut_scene_numbers(attachment.message.session_id)
        for cut in cuts:
            clip = cut.get("clip")
            current.setdefault(
                int(cut["scene"]), numbers.get(clip) if isinstance(clip, int) else None
            )
        return [
            {"scene": scene, "start": start, "end": end, "current_scene": current[scene]}
            for scene, (start, end) in sorted(spans.items(), key=lambda span: span[1][0])
        ]

    def get_seconds(self, attachment: Attachment) -> float | None:
        """For a finished ad, how long the whole video plays, its end card included: the
        length the chat shows. Null for any other file."""
        finished = self._finished_ad(attachment)
        return None if finished is None else finished.seconds

    def _finished_ad(self, attachment: Attachment) -> _FinishedAd | None:
        if attachment.kind != Attachment.Kind.VIDEO or attachment.scene is not None:
            return None
        rows = self._finished_ads(attachment.message.session_id).get(attachment.file)
        if not rows:
            return None
        # An ad gone back to an earlier cut is a new version on the same file (agents/
        # producer_versions.py): each message shows the newest version made by its time.
        posted = attachment.message.created_at
        made_by_then = [row for row in rows if row.created_at <= posted]
        return made_by_then[-1] if made_by_then else rows[0]

    def _finished_ads(self, session_id: uuid.UUID) -> dict[str, list[_FinishedAd]]:
        """Each finished ad of the session's jobs, by its file, oldest version first (several
        share a file when an ad went back to an earlier cut), with its cuts: asked for once
        per session however many messages are shown, and kept on the outermost serializer,
        which shows every message of the answer."""
        kept: dict[uuid.UUID, dict[str, list[_FinishedAd]]] = vars(self.root).setdefault(
            "_finished_ads", {}
        )
        if session_id not in kept:
            found: dict[str, list[_FinishedAd]] = {}
            for file, number, cuts, seconds, version, made_on, created_at, preview in (
                ProducedItem.objects.filter(
                    kind=ProducedItem.Kind.FINISHED_AD, job__session_id=session_id
                )
                .order_by("version")
                .values_list(
                    "file",
                    "job__number",
                    "cuts",
                    "seconds",
                    "version",
                    "made_on",
                    "created_at",
                    "preview_file",
                )
            ):
                found.setdefault(file, []).append(
                    _FinishedAd(number, cuts, seconds, version, made_on, created_at, preview)
                )
            kept[session_id] = found
        return kept[session_id]

    def _cut_scene_numbers(self, session_id: uuid.UUID) -> dict[int, int]:
        """Find the live scene row a stored cut belongs to, even if its number moved."""
        kept: dict[uuid.UUID, dict[int, int]] = vars(self.root).setdefault("_cut_scene_numbers", {})
        if session_id not in kept:
            ids = {
                cut["clip"]
                for rows in self._finished_ads(session_id).values()
                for finished in rows
                for cut in finished.cuts
                if cut.get("clip") is not None
            }
            kept[session_id] = dict(
                ProducedItem.objects.filter(
                    pk__in=ids,
                    job__session_id=session_id,
                    kind=ProducedItem.Kind.CLIP,
                    scene__isnull=False,
                    scene__removed_at__isnull=True,
                ).values_list("pk", "scene__number")
            )
        return kept[session_id]


class MessageSerializer(serializers.ModelSerializer[Message]):
    attachments = AttachmentSerializer(many=True, read_only=True)
    step = serializers.SerializerMethodField()
    suggested_note = serializers.SerializerMethodField()
    tries = serializers.SerializerMethodField()
    question = serializers.SerializerMethodField()
    watch = serializers.SerializerMethodField()
    plan_card = serializers.SerializerMethodField()
    other_product = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = [
            "seq",
            "role",
            "level",
            "text",
            "created_at",
            "attachments",
            "step",
            "suggested_note",
            "tries",
            "question",
            "watch",
            "pasted_page",
            "pasted_page_result",
            "wants_pasted_page",
            "wants_more_photos",
            "wants_more_ads",
            "other_product",
            "plan_card",
            "answers_plan_card",
        ]

    def to_representation(self, instance: Message) -> dict[str, Any]:
        data = super().to_representation(instance)
        # Send now was used on it: shown on its waiting mark until the Producer reads it.
        data["sending_now"] = instance.sent_now_at is not None
        passages = list(instance.passages.all())
        data["passages"] = [
            {
                "message": passage.source_number,
                "on_card": passage.on_card,
                "text": passage.text,
                "comment": passage.comment,
            }
            for passage in passages
        ]
        data["text_after_passages"] = messages.text_after_passages(instance.text, passages)
        data["fixes"] = marked_fixes.shown(instance)
        if instance.first_reply:
            data["first_reply"] = True
        if instance.step_ad is not None:
            data["ad"] = instance.step_ad
        if instance.answers_plan_card is not None:
            data["plan_card_answer"] = plan_card.answer_shown(instance.answers_plan_card)
        if instance.change:
            data["change"] = instance.change
        # Only staff are told that staff, or a script, wrote in a shop's chat.
        sender = messages.staff_sender(instance)
        if sender and sender.pk != instance.session.owner_id and self._staff():
            data["written_by"] = sender.email or sender.username
        return data

    def _staff(self) -> bool:
        viewer = self.context.get("viewer") or getattr(self.context.get("request"), "user", None)
        return bool(getattr(viewer, "is_staff", False))

    def get_plan_card(self, message: Message) -> dict[str, object] | None:
        """The plan card the producer's message shows, as it stands now, or null."""
        if message.plan_card is None:
            return None
        return plan_card.shown(message.plan_card)

    def get_other_product(self, message: Message) -> dict[str, object] | None:
        """The other product the message is about: its photo, its name, and its chat's id once
        that is open. `full_chat` when it is this full chat's own product."""
        other = message.other_product
        if other is None:
            return None
        opened = other.opened_chat
        if opened and not Session.objects.filter(pk=opened, deleted_at=None).exists():
            opened = None
        return {
            "id": other.pk,
            "name": other.name,
            "photo": other.photo,
            "link": other.link,
            "full_chat": other.full_chat,
            "opened": str(opened) if opened else None,
        }

    def get_watch(self, message: Message) -> dict[str, object] | None:
        """The scene and exact clip the notice asks the owner to watch, if it has one."""
        clip = message.watch_clip
        if clip is None or clip.scene is None or clip.scene.removed_at is not None:
            return None
        return {
            "scene": clip.scene.number,
            "clip": clip.pk,
            "owner_check": owner_checks.choice(clip),
        }

    def get_step(self, message: Message) -> dict[str, object] | None:
        """The scene step the message is about, and how it stands, or null."""
        if message.step_scene is None:
            return None
        return {
            "scene": message.step_scene,
            "kind": message.step_kind,
            "state": message.step_state,
            **({"ad": message.step_ad} if message.step_ad is not None else {}),
        }

    def get_suggested_note(self, message: Message) -> dict[str, object] | None:
        """The note the message suggests for a scene's card, and its scene, or null."""
        if message.suggested_note_scene is None:
            return None
        return {"scene": message.suggested_note_scene, "text": message.suggested_note}

    def get_tries(self, message: Message) -> dict[str, object] | None:
        """Every try of a clip the judge failed every try of, as it stands now, each with what
        it was sent, with the one in the ad, whether one can be swapped in, and the fixing
        agent's pick and why it gave up, for a notice showing them to pick from, or null."""
        if message.tries_of is None:
            return None
        shown = work.tries_shown(message.tries_of)
        active = message.tries_of.scene.removed_at is None
        return {
            "scene": shown.scene,
            "in_ad": shown.in_ad.pk if active and shown.in_ad is not None else None,
            "on_offer": active and shown.on_offer,
            "picked": shown.picked.pk if shown.picked is not None else None,
            "reason": shown.reason,
            "clips": [
                {
                    "clip": each.clip.pk,
                    "name": each.name,
                    "version": each.version,
                    "url": file_store.url(each.clip.file),
                    "problem": each.problem,
                    # The kept try is never posted as a file of its own (a give-up's notice
                    # ends its step), so the card reads what it was sent here.
                    "sent": sent_lists.shown(each.clip),
                }
                for each in shown.tries
            ],
        }

    def get_question(self, message: Message) -> dict[str, object] | None:
        """The fixing agent's question for the shop owner, for its scene's card: its scene,
        the agent's words, and whether it still waits for an answer, as it stands now; null
        for any message but the notice saying it was asked."""
        asked = message.owner_question
        if asked is None or asked.scene.removed_at is not None:
            return None
        return {
            "scene": asked.scene.number,
            "text": asked.question,
            "open": asked.answered_at is None,
        }


class SessionSerializer(serializers.ModelSerializer[Session]):
    # Whether the shop owner's pause holds: until their next message (spec #247 point 14).
    paused = serializers.SerializerMethodField()
    # Whose it is, for staff looking at someone else's: null for one's own or ownerless.
    owner_email = serializers.SerializerMethodField()
    # Whether the chat waits on the shop owner (spec #1377). The list works it out for every
    # chat at once and passes the ids as "waiting"; one session alone is asked directly.
    waiting = serializers.SerializerMethodField()
    # What the chat's owner may still start in it under the free ad limit (spec #1535), or
    # null when the chat isn't limited.
    ad_limit = serializers.SerializerMethodField()
    # What the chat box checks a video against before sending it (spec #1612), so the page
    # holds no second copy of the numbers.
    video_limits = serializers.SerializerMethodField()

    class Meta:
        model = Session
        fields = [
            "id",
            "name",
            "created_at",
            "paused",
            "folder",
            "owner_email",
            "waiting",
            "ad_limit",
            "video_limits",
        ]
        read_only_fields = ["id", "created_at", "folder"]

    def get_paused(self, session: Session) -> bool:
        return session.paused_at is not None

    def get_waiting(self, session: Session) -> bool:
        listed: set[uuid.UUID] | None = self.context.get("waiting")
        if listed is not None:
            return session.pk in listed
        return owner_waiting.is_waiting(session)

    def get_ad_limit(self, session: Session) -> dict[str, Any] | None:
        limit = ad_limit.state(session, memo=self.context.get("ad_limits"))
        return None if limit is None else limit.as_json()

    def get_video_limits(self, session: Session) -> dict[str, int]:
        return {"most_seconds": settings.WATCH_VIDEO_MOST_SECONDS, "most_bytes": MOST_VIDEO_BYTES}

    def get_owner_email(self, session: Session) -> str | None:
        request = self.context.get("request")
        if session.owner is None or request is None or session.owner_id == request.user.pk:
            return None
        return session.owner.email


@api_view(["GET", "POST"])
def sessions(request: Request) -> Response:
    """List the sessions, newest first, or start a new one. A new session has no name
    until the user's first message names it."""
    if request.method == "POST":
        session = Session.objects.create(owner=signed_in(request))
        return Response(
            SessionSerializer(session, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )
    user = signed_in(request)
    listed = sessions_visible_to(user).select_related("owner")
    if user.is_staff:
        listed = listed.select_related("staff_note").prefetch_related("staff_note__statuses")
    visible = list(listed)
    context = {
        "request": request,
        "waiting": owner_waiting.listed_waiting(visible),
        "ad_limits": {},
    }
    rows = SessionSerializer(visible, many=True, context=context).data
    if user.is_staff:
        # Staff's statuses on the chat (#1749), by StaffStatus id in the menu's order: never
        # sent to an account that is not staff.
        for row, session in zip(rows, visible, strict=True):
            note = getattr(session, "staff_note", None)
            row["staff_statuses"] = [one.pk for one in note.ordered_statuses()] if note else []
        # How many ads staff can copy share links of from the row (#1755).
        files = newest_ad_files(visible)
        for row, session in zip(rows, visible, strict=True):
            row["copyable_ads"] = len(files.get(session.pk, []))
    return Response(rows)


def _paused_refusal(request: Request, session: Session) -> Response | None:
    """The 409 for an owner action that can lead to a new model call while the chat's owner
    is paused by the money stop (accounts/ad_limit.py), or None to go ahead. Work already
    running is never stopped here; only new owner actions are."""
    try:
        ad_limit.refuse_if_paused(session, signed_in(request))
    except ad_limit.AccountPaused as stopped:
        return Response(stopped.response_body(), status=status.HTTP_409_CONFLICT)
    return None


def _too_many_chats_refusal(session: Session, actor: User) -> Response | None:
    """The 409 for an owner action that would start a chat while its owner already has
    CHATS_AT_ONCE other chats working (accounts/ad_limit.py), or None to go ahead. Call under
    hold_one_at_a_time_lock."""
    try:
        ad_limit.refuse_if_too_many_chats(session, actor)
    except ad_limit.TooManyChats as refused:
        return Response(refused.response_body(), status=status.HTTP_409_CONFLICT)
    return None


def staff_take_over(view: Callable[..., Response]) -> Callable[..., Response]:
    """Whatever staff write or press here, AdForge stops answering the chat for them if it was
    (outreach/automatic_ads.py). Marked before the view does its work, so the two never cross."""

    @wraps(view)
    def marked(request: Request, session_id: uuid.UUID, *args: Any, **kwargs: Any) -> Response:
        user = signed_in(request)
        if user.is_staff and request.method not in permissions.SAFE_METHODS:
            AutomaticAd.objects.filter(
                session__in=sessions_visible_to(user).filter(pk=session_id), taken_over_at=None
            ).update(taken_over_at=timezone.now())
        return view(request, session_id, *args, **kwargs)

    return marked


def _session_for_view(request: Request, session_id: str, *, lock: bool = False) -> Session:
    """The session, or 404 when it was hidden or belongs to someone else."""
    visible = sessions_visible_to(signed_in(request))
    if lock:
        visible = visible.select_for_update()
    return get_object_or_404(visible, pk=session_id)


def _delete_is_blocked(session: Session, product_card_locks: ExitStack) -> bool:
    # A queued watch cannot run while paused. Keep it parked if the owner hides the chat.
    if session_copy.still_working(session, ignore_paused_watch=True):
        return True
    product = getattr(session, "product", None)
    # A card writer obtains the product lock before taking the session row lock. Try the
    # product lock without waiting, then hold it through commit to exclude new paid writes.
    return product is not None and not product_card_locks.enter_context(
        try_one_at_a_time(PRODUCT_CARD_LOCK, str(product.pk))
    )


def _delete_refused(session: Session, reason: str) -> Response:
    notices.record(session, notices.DELETE_REFUSED, reason, Message.Level.INFO)
    return Response({"detail": reason}, status=status.HTTP_409_CONFLICT)


class SessionChangeSerializer(serializers.Serializer[None]):
    """A new name of the user's choosing, a folder to file the session in (null for none),
    or both."""

    name = serializers.CharField(max_length=200, required=False)
    folder = serializers.PrimaryKeyRelatedField(
        queryset=Folder.objects.all(),
        allow_null=True,
        required=False,
        error_messages={"does_not_exist": "That folder isn't there any more."},
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Only the session owner's folders, so a chat never sits in someone else's folder
        # (where deleting that folder with its chats would hide it).
        # A chat from before accounts (staff only) goes in the staff member's folders.
        owner = self.context["session"].owner or signed_in(self.context["request"])
        cast(Any, self.fields["folder"]).queryset = folders_of(owner)

    def validate(self, data: dict[str, object]) -> dict[str, object]:
        if not data:
            raise serializers.ValidationError("Say what to change: a name or a folder.")
        return data


@api_view(["GET", "PATCH", "DELETE"])
def session(request: Request, session_id: str) -> Response:
    """Read, rename, move, or hide the session."""
    if request.method == "PATCH":
        with transaction.atomic():
            # A folder cannot disappear or gain a member while its deletion is checked.
            hold_one_at_a_time_lock()
            found = _session_for_view(request, session_id, lock=True)
            change = SessionChangeSerializer(
                data=request.data, context={"request": request, "session": found}
            )
            change.is_valid(raise_exception=True)
            for field, value in change.validated_data.items():
                setattr(found, field, value)
            fields = list(change.validated_data)
            if "name" in change.validated_data:
                found.name_source = Session.NameSource.FIXED
                fields.append("name_source")
            found.save(update_fields=fields)
        return Response(SessionSerializer(found, context={"request": request}).data)
    if request.method == "DELETE":
        return _delete_session(request, session_id)
    found = _session_for_view(request, session_id)
    history = (
        found.messages.exclude(_ASK_TO_WATCH)
        .select_related("owner_question__scene", "watch_clip__scene", "sent_by")
        .prefetch_related("attachments__clip__job", "passages", "marked_video__fixes")
    )
    return Response(
        {
            **SessionSerializer(found, context={"request": request}).data,
            "messages": MessageSerializer(history, many=True, context={"request": request}).data,
        }
    )


def _delete_session(request: Request, session_id: str) -> Response:
    with ExitStack() as card_locks, transaction.atomic():
        hold_one_at_a_time_lock()
        found = _session_for_view(request, session_id, lock=True)
        if not _delete_is_blocked(found, card_locks):
            found.deleted_at = timezone.now()
            found.save(update_fields=["deleted_at"])
            return Response(status=status.HTTP_204_NO_CONTENT)
    return _delete_refused(
        found,
        "This session is still making an ad. Pause it first, then delete it once the running "
        "steps have finished.",
    )


class FolderSerializer(serializers.ModelSerializer[Folder]):
    name = serializers.CharField(max_length=100)

    class Meta:
        model = Folder
        fields = ["id", "name", "parent", "created_at"]
        read_only_fields = ["id", "created_at"]
        # "parent" can't be declared above: serializers already use that name.
        extra_kwargs = {
            "parent": {"error_messages": {"does_not_exist": "That folder isn't there any more."}}
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # A folder only goes inside another folder of the same person's.
        cast(Any, self.fields["parent"]).queryset = folders_of(signed_in(self.context["request"]))

    def validate(self, data: dict[str, Any]) -> dict[str, Any]:
        moving = self.instance
        parent = data["parent"] if "parent" in data else getattr(moving, "parent", None)
        owner = moving.owner_id if moving is not None else signed_in(self.context["request"]).pk
        if parent is not None and parent.owner_id != owner:
            # Staff also see the folders made before accounts; one account's folder never
            # goes inside another's, so removing or deleting a folder only touches its owner's.
            raise serializers.ValidationError(
                {"parent": "A folder can only go inside a folder of the same account."}
            )
        if moving is not None and parent is not None:
            if moving.pk in _ancestry(parent):
                raise serializers.ValidationError(
                    {"parent": "A folder can't go inside itself or a folder inside it."}
                )
        name = data.get("name", getattr(moving, "name", ""))
        taken = folders_of(signed_in(self.context["request"])).filter(
            name__iexact=name, parent=parent
        )
        if moving is not None:
            taken = taken.exclude(pk=moving.pk)
        clash = taken.first()
        if clash is not None:
            raise serializers.ValidationError({"name": _name_taken(clash.name, parent)})
        return data

    def to_representation(self, instance: Folder) -> dict[str, Any]:
        shown = super().to_representation(instance)
        # Staff's statuses on the folder, by StaffStatus id in the menu's order: never sent to
        # an account that is not staff.
        if signed_in(self.context["request"]).is_staff:
            shown["staff_statuses"] = [one.pk for one in instance.staff_statuses.all()]
        return shown


def _ancestry(folder: Folder) -> list[object]:
    """The ids of `folder` and every folder it sits in, up to the top."""
    seen: list[object] = []
    current: Folder | None = folder
    while current is not None and current.pk not in seen:
        seen.append(current.pk)
        current = current.parent
    return seen


def _name_taken(name: str, parent: Folder | None = None) -> str:
    where = f" in {parent.name}" if parent is not None else ""
    return f"There's already a folder called {name}{where}."


def _save_folder(saving: FolderSerializer, **extra: object) -> Response | None:
    """Saves a checked folder, or answers 400 when another request took its name first:
    the check above and the save are not one step, so the database's rule decides."""
    try:
        with transaction.atomic():
            saving.save(**extra)
    except IntegrityError:
        name = saving.validated_data.get("name") or getattr(saving.instance, "name", "")
        parent = saving.validated_data.get("parent", getattr(saving.instance, "parent", None))
        return Response({"name": [_name_taken(name, parent)]}, status=status.HTTP_400_BAD_REQUEST)
    return None


@api_view(["GET", "POST"])
def folders(request: Request) -> Response:
    """The user's folders, oldest first, or a new one with the name they gave it, at the top
    or inside the folder given as its parent."""
    if request.method == "POST":
        with transaction.atomic():
            # The parent cannot be removed while the new folder goes in it.
            hold_one_at_a_time_lock()
            making = FolderSerializer(data=request.data, context={"request": request})
            making.is_valid(raise_exception=True)
            if (refused := _save_folder(making, owner=signed_in(request))) is not None:
                return refused
        return Response(making.data, status=status.HTTP_201_CREATED)
    listed = folders_of(signed_in(request)).prefetch_related("staff_statuses")
    return Response(FolderSerializer(listed, many=True, context={"request": request}).data)


@api_view(["PATCH", "DELETE"])
def folder(request: Request, folder_id: str) -> Response:
    """Rename a folder or move it into another (null for the top), or remove it, optionally
    hiding every session inside it, its folders' included."""
    if request.method == "DELETE":
        return _delete_folder(
            request, folder_id, with_sessions=request.query_params.get("sessions") == "delete"
        )
    with transaction.atomic():
        hold_one_at_a_time_lock()
        found = get_object_or_404(folders_of(signed_in(request)).select_for_update(), pk=folder_id)
        renaming = FolderSerializer(
            found, data=request.data, partial=True, context={"request": request}
        )
        renaming.is_valid(raise_exception=True)
        if (refused := _save_folder(renaming)) is not None:
            return refused
        return Response(renaming.data)


def _folders_inside(found: Folder) -> list[Folder]:
    """`found` and every folder inside it, at any depth."""
    tree = [found]
    level = [found]
    while level:
        level = list(
            Folder.objects.filter(parent__in=level, owner=found.owner_id).exclude(
                pk__in=[f.pk for f in tree]
            )
        )
        tree.extend(level)
    return tree


def _free_name(name: str, parent: Folder | None, owner_folders: Any, leaving: Folder) -> str:
    """`name`, or `name 2`, `name 3`… when a folder already in `parent`, other than the one
    `leaving` it, has it."""
    taken = {
        one.lower()
        for one in owner_folders.filter(parent=parent)
        .exclude(pk=leaving.pk)
        .values_list("name", flat=True)
    }
    candidate, number = name, 1
    while candidate.lower() in taken:
        number += 1
        suffix = f" {number}"
        candidate = name[: 100 - len(suffix)] + suffix
    return candidate


def _delete_folder(request: Request, folder_id: str, *, with_sessions: bool) -> Response:
    with ExitStack() as card_locks, transaction.atomic():
        hold_one_at_a_time_lock()
        owner_folders = folders_of(signed_in(request))
        found = get_object_or_404(owner_folders.select_for_update(), pk=folder_id)
        tree = _folders_inside(found)
        members = (
            list(
                Session.objects.filter(folder__in=tree, deleted_at__isnull=True)
                .select_for_update()
                .order_by("pk")
            )
            if with_sessions
            else []
        )
        blocked = next((one for one in members if _delete_is_blocked(one, card_locks)), None)
        if blocked is None:
            if members:
                Session.objects.filter(pk__in=[member.pk for member in members]).update(
                    deleted_at=timezone.now()
                )
            if not with_sessions:
                # What was inside moves up to where the folder was.
                found.sessions.update(folder=found.parent)
                for child in found.children.order_by("created_at"):
                    child.name = _free_name(child.name, found.parent, owner_folders, found)
                    child.parent = found.parent
                    child.save(update_fields=["name", "parent"])
            found.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
    return _delete_refused(
        blocked,
        f"{blocked.name or 'Untitled'} is still making an ad. Pause it first, then delete the "
        "folder once the running steps have finished.",
    )


@api_view(["GET"])
def ideas_wait_view(request: Request, session_id: str) -> Response:
    """What the app has found so far while the first Ideas card is on its way (spec #1567);
    204 when there is nothing to tell."""
    found = _session_for_view(request, session_id)
    if (steps := ideas_wait.for_session(found)) is None:
        return Response(status=status.HTTP_204_NO_CONTENT)
    return Response(steps)


@api_view(["GET"])
def session_warnings(request: Request, session_id: str) -> Response:
    """Each shared warning and each ad's own warnings, in time order (spec #272)."""
    found = _session_for_view(request, session_id)
    return Response(sorted(notices.warnings_for(found), key=lambda warning: warning.get("at", "")))


class PassageInput(NamedTuple):
    message: int
    text: str
    comment: str


class SendSerializer(serializers.Serializer[None]):
    """What the chat box sends: free text, passage replies and files."""

    # Held to its cap in `validate`, typed text to MAX_TEXT_CHARACTERS and a pasted page to
    # MAX_PASTED_PAGE_CHARACTERS, counted once its line ends are one character each. This
    # bound only stops a send far past both before it is read.
    text = serializers.CharField(
        max_length=2 * MAX_PASTED_PAGE_CHARACTERS, required=False, allow_blank=True, default=""
    )
    photos = serializers.ListField(
        child=serializers.FileField(), required=False, max_length=MAX_PHOTOS, default=list
    )
    videos = serializers.ListField(
        child=serializers.FileField(), required=False, max_length=MAX_VIDEOS, default=list
    )
    # JSONField reads a JSON list in a form field as well as a list in a JSON body.
    passages = serializers.JSONField(required=False)
    fixes = serializers.JSONField(required=False)
    photo_fixes = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        default=list,
        help_text="For each photo in order, its fix's place in the send, starting at 1.",
    )
    ad = serializers.IntegerField(min_value=1, required=False)
    # Send now from the composer (spec #1183): the Producer reads it at once.
    send_now = serializers.BooleanField(default=False)
    photo_scenes = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        default=list,
        help_text="Sent by the scene cards: for each photo in order, the number of the scene "
        "whose note it goes with. Empty for photos sent in the chat box.",
    )
    video_scenes = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        default=list,
        help_text="Sent by the scene cards: for each video in order, the number of the scene "
        "whose note it goes with. Empty for videos sent in the chat box.",
    )
    photo_ads = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        default=list,
        help_text="Beside `photo_scenes`: for each photo in order, the number of the ad whose "
        "scene's note it goes with. Left out, each goes with the message's `ad`, or ad 1.",
    )
    video_ads = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        default=list,
        help_text="Beside `video_scenes`: for each video in order, the number of the ad whose "
        "scene's note it goes with. Left out, each goes with the message's `ad`, or ad 1.",
    )
    pasted_page = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Sent by the page panel: the text is the product page the shop owner pasted, "
        "and the photos are its photos. Never set by typing.",
    )

    def validate_photos(self, photos: list[UploadedFile[bytes]]) -> list[UploadedFile[bytes]]:
        # The same formats and size the rest of the system keeps: what the models can read.
        for photo in photos:
            if photo.content_type not in IMAGE_TYPES:
                raise serializers.ValidationError(f"{photo.name} isn't a {IMAGE_TYPE_NAMES} image.")
            if (photo.size or 0) > MAX_PHOTO_BYTES:
                raise serializers.ValidationError(
                    f"{photo.name} is over {MAX_PHOTO_BYTES // 1_000_000} MB."
                )
        return photos

    def validate_videos(self, videos: list[UploadedFile[bytes]]) -> list[UploadedFile[bytes]]:
        for video in videos:
            if video.content_type not in VIDEO_TYPES:
                raise serializers.ValidationError(f"{video.name} isn't an MP4, MOV or WebM video.")
            if (video.size or 0) > MOST_VIDEO_BYTES:
                raise serializers.ValidationError(
                    f"{video.name} is over {MOST_VIDEO_BYTES / 1_000_000_000:g} GB, the most "
                    "the app takes."
                )
        return videos

    def validate_passages(self, value: object) -> list[PassageInput]:
        if not isinstance(value, list):
            raise serializers.ValidationError("Send the replies to selected text in a list.")
        if len(value) > MAX_PASSAGES:
            raise serializers.ValidationError(f"Reply to up to {MAX_PASSAGES} passages at once.")
        passages = []
        for selected in value:
            if not isinstance(selected, dict) or type(selected.get("message")) is not int:
                raise serializers.ValidationError("Each passage needs its agent message number.")
            text = selected.get("text")
            if not isinstance(text, str) or not text.strip():
                raise serializers.ValidationError("Select some text to reply to.")
            if len(text) > Passage.MAX_TEXT_CHARACTERS:
                raise serializers.ValidationError(
                    f"Keep each passage to {Passage.MAX_TEXT_CHARACTERS:,} characters."
                )
            # A note may be blank: the message then needs other words, checked in `validate`.
            comment = selected.get("comment", "")
            if not isinstance(comment, str):
                raise serializers.ValidationError("Send each reply's note as text.")
            for validate in _COMMENT_VALIDATORS:
                validate(comment)
            passages.append(
                PassageInput(selected["message"], text, comment.strip().replace("\r\n", "\n"))
            )
        return passages

    def validate_fixes(self, value: object) -> marked_fixes.FixesInput:
        return marked_fixes.read_input(value)

    def validate(self, data: dict[str, object]) -> dict[str, object]:
        text = str(data["text"])
        if (fixes := data.get("fixes")) is not None:
            if text or any(
                data.get(field)
                for field in (
                    "passages",
                    "pasted_page",
                    "videos",
                    "photo_scenes",
                    "photo_ads",
                    "video_scenes",
                    "video_ads",
                    "ad",
                )
            ):
                raise serializers.ValidationError(
                    {"fixes": "A message with marked fixes carries nothing else."}
                )
            assert isinstance(fixes, marked_fixes.FixesInput)
            marked_fixes.check_photos(
                fixes,
                len(cast(list[UploadedFile[bytes]], data["photos"])),
                cast(list[int], data["photo_fixes"]),
            )
            return data
        if data["photo_fixes"]:
            raise serializers.ValidationError(
                {"photo_fixes": "Send marked fixes with these photos."}
            )
        if data.get("passages") and data["pasted_page"]:
            raise serializers.ValidationError(
                {"passages": ["Send replies to selected text from the chat box."]}
            )
        if data["pasted_page"]:
            if data["videos"]:
                raise serializers.ValidationError({"videos": "A pasted page takes photos only."})
            # A browser sends a text box's line ends as two characters each; the owner pasted
            # one, and the page keeps one.
            text = text.replace("\r\n", "\n")
            if not text.strip():
                raise serializers.ValidationError({"text": PASTE_THE_PAGE})
            if len(text) > MAX_PASTED_PAGE_CHARACTERS:
                raise serializers.ValidationError({"text": PASTE_TOO_LONG})
            return {**data, "text": text}
        # A form's line ends come as two characters each, as the scene cards' notes with
        # photos do; the owner typed one.
        text = text.replace("\r\n", "\n")
        if len(text) > MAX_TEXT_CHARACTERS:
            raise serializers.ValidationError(
                {"text": f"Ensure this field has no more than {MAX_TEXT_CHARACTERS} characters."}
            )
        scenes: list[int] = data["photo_scenes"]  # type: ignore[assignment]
        ads: list[int] = data["photo_ads"]  # type: ignore[assignment]
        _check_file_ads(ads, scenes, "photo")
        if scenes:
            if not text.strip():
                raise serializers.ValidationError(
                    {"text": "Say in the note what to take from its photo."}
                )
            if len(scenes) != len(data["photos"]):  # type: ignore[arg-type]
                raise serializers.ValidationError(
                    {"photo_scenes": "Say which scene's note each photo goes with."}
                )
            notes = list(zip(ads, scenes, strict=True)) if ads else [(0, s) for s in scenes]
            for note in sorted(set(notes)):
                if notes.count(note) > MAX_PHOTOS_PER_NOTE:
                    ad, scene = note
                    where = f"ad {ad}, scene {scene}" if ad else f"scene {scene}"
                    raise serializers.ValidationError(
                        {
                            "photo_scenes": f"Up to {MAX_PHOTOS_PER_NOTE} photos can go with "
                            f"one scene's note: {where} has {notes.count(note)}."
                        }
                    )
        video_scenes: list[int] = data["video_scenes"]  # type: ignore[assignment]
        _check_file_ads(data["video_ads"], video_scenes, "video")  # type: ignore[arg-type]
        if video_scenes:
            if not text.strip():
                raise serializers.ValidationError(
                    {"text": "Say in the note what to take from its video."}
                )
            if len(video_scenes) != len(data["videos"]):  # type: ignore[arg-type]
                raise serializers.ValidationError(
                    {"video_scenes": "Say which scene's note each video goes with."}
                )
        passages: list[PassageInput] = data.get("passages") or []  # type: ignore[assignment]
        if (
            passages
            and not text.strip()
            and not data["photos"]
            and not data["videos"]
            and not any(passage.comment for passage in passages)
        ):
            raise serializers.ValidationError({"passages": [ADD_A_NOTE]})
        if not text and not data["photos"] and not data["videos"] and not passages:
            raise serializers.ValidationError({"text": "Type something, or attach a photo."})
        return {**data, "text": text}


def _check_file_ads(ads: list[int], scenes: list[int], name: str) -> None:
    """Refuse a list of each file's ad that doesn't pair with its list of scenes, as when
    ads come with no scenes."""
    if ads and len(ads) != len(scenes):
        raise serializers.ValidationError(
            {f"{name}_ads": f"Say which ad's scene each {name} goes with."}
        )


# An old chat line asking the owner to watch a clip: no longer shown (Julian, Dec 8); the
# clip's scene card still offers the owner's check.
_ASK_TO_WATCH = Q(watch_clip__isnull=False)


class PollSerializer(serializers.Serializer[None]):
    after = serializers.IntegerField(min_value=0, default=0)
    changed_after = serializers.IntegerField(min_value=0, required=False)
    picture_progress = serializers.BooleanField(default=False)
    picture_keys = serializers.CharField(default="", allow_blank=True)


@api_view(["GET", "POST"])
@staff_take_over
def session_messages(request: Request, session_id: str) -> Response:
    """Send a message, or ask for the messages numbered above `?after=`. The page passes
    the last number it has seen, so a poll only gets what it hasn't shown yet."""
    found = _session_for_view(request, session_id)
    if request.method == "POST":
        return _paused_refusal(request, found) or _send(
            found, SendSerializer(data=request.data), signed_in(request)
        )
    poll = PollSerializer(data=request.query_params)
    poll.is_valid(raise_exception=True)
    revisions = _scene_plan_revisions(found)
    changed_after = poll.validated_data.get("changed_after")
    newer_than = Q(seq__gt=poll.validated_data["after"])
    headers = {
        MESSAGE_CHANGE_HEADER: str(found.messages.aggregate(last=Max("change"))["last"] or 0),
    }
    if changed_after is not None:
        # Read the watermark first. Changes beyond it will also arrive on the next poll.
        changes = found.messages.filter(change__gt=changed_after)
        mark = int(headers[MESSAGE_CHANGE_HEADER])
        removed = changes.filter(role=Message.Role.WITHDRAWN, change__lte=mark)
        headers.update(
            {
                MESSAGE_CHANGE_HEADER: str(mark),
                REMOVED_MESSAGES_HEADER: ",".join(
                    str(seq) for seq in removed.values_list("seq", flat=True)
                ),
            }
        )
        newer_than |= Q(change__gt=changed_after, change__lte=mark)
    newer = (
        found.messages.filter(newer_than)
        .exclude(role=Message.Role.WITHDRAWN)
        .exclude(_ASK_TO_WATCH)
        .select_related(
            "owner_question__scene",
            "watch_clip__scene",
            "tries_of__scene",
            "plan_card",
            "answers_plan_card",
            "other_product",
            "sent_by",
        )
        .prefetch_related("attachments__clip__job", "passages", "marked_video__fixes")
    )
    # Before the messages: a card saved between the two must not say "open" beside the preview
    # copies' addresses, or the page would never ask for the clean ones (`Chat.tsx`).
    limit = ad_limit.state(found)
    shown = MessageSerializer(newer, many=True, context={"request": request}).data
    # The Producer may have gathered a message and replied while this poll loaded its rows.
    # Read the mark afterwards so the reply can't come with a mark from before it.
    found.refresh_from_db(fields=["name", "paused_at", "producer_read_up_to", "producer_running"])
    pending_pastes = page_panel.unlooked_at(found).order_by("seq").values_list("seq", flat=True)
    taken = found.messages.filter(role=Message.Role.USER, taken_by_code=True).filter(
        Q(seq__gt=found.producer_read_up_to) | Q(pasted_page=True, pasted_page_result="")
    )
    poll_headers = {
        **headers,
        "Vary": STEP_LINE_FORMAT_HEADER,
        SESSION_NAME_HEADER: quote(found.name, safe=""),
        PAUSED_HEADER: "true" if found.paused_at is not None else "false",
        DROPPED_ADS_HEADER: dropped_ads.header(found),
        READ_UP_TO_HEADER: str(found.producer_read_up_to),
        **_scene_plan_headers(revisions),
        PENDING_PASTED_PAGES_HEADER: ",".join(str(seq) for seq in pending_pastes),
        TAKEN_MESSAGES_HEADER: ",".join(str(seq) for seq in taken.values_list("seq", flat=True)),
    }
    poll_headers[PRODUCER_WORKING_HEADER] = "true" if found.producer_running else "false"
    poll_headers[WAITING_ON_OWNER_HEADER] = "true" if owner_waiting.is_waiting(found) else "false"
    if limit is not None:
        poll_headers[AD_LIMIT_HEADER] = json.dumps(limit.as_json())
    if (wait := ads_wait.ads_wait(found) or owner_wait.for_poll(found)) is not None:
        poll_headers[OWNER_WAIT_HEADER] = json.dumps(wait)
    latest_card_change = (
        found.tool_calls.filter(
            agent="producer",
            answer="made",
            tool__in=(
                "give_up",
                "edit_scene",
                "add_scene",
                "remove_scene",
                "reorder_scenes",
                "set_place",
                "set_references",
            ),
        )
        .order_by("-pk")
        .values_list("pk", flat=True)
        .first()
    )
    poll_headers[SCENE_CARD_VERSION_HEADER] = str(latest_card_change or 0)
    if (line := step_lines.current(found)) is not None:
        # Already-open tabs still expect a JSON string.
        parts = request.headers.get(STEP_LINE_FORMAT_HEADER) == "parts"
        poll_headers[STEP_LINE_HEADER] = json.dumps(
            {"place": line.place, "action": line.action} if parts else line.legacy
        )
    if poll.validated_data["picture_progress"]:
        sequences = {message["seq"] for message in shown}
        picture_keys = {
            int(key)
            for key in poll.validated_data["picture_keys"].split(",")
            if key.isascii() and key.isdecimal() and len(key) <= 19
        }
        poll_headers[picture_progress.HEADER] = json.dumps(
            picture_progress.for_poll(
                found, sequences, after=poll.validated_data["after"], picture_keys=picture_keys
            )
        )
    return Response(shown, headers=poll_headers)


class PlanCardDraftSerializer(serializers.Serializer[None]):
    """What the owner has done on an open Ideas card so far, which the card that replaces it
    keeps: ticks, own-idea words, typed answers, tapped choices and the questions answered."""

    ideas = serializers.ListField(
        child=serializers.IntegerField(min_value=0), required=False, default=list, max_length=3
    )
    idea = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=plan_card.MOST_IDEA_CHARACTERS
    )
    answers = serializers.DictField(
        child=serializers.CharField(
            allow_blank=True, trim_whitespace=False, max_length=plan_card.MOST_IDEA_CHARACTERS
        ),
        required=False,
        default=dict,
    )
    # The choice shown as chosen under each later question, the keys of the questions
    # answered, and whether the ticks are the owner's own; the card that comes back keeps them.
    # Bad keys and indexes are dropped by plan_card.ask_changes, not refused.
    choices = serializers.DictField(child=serializers.IntegerField(), required=False, default=dict)
    answered = serializers.ListField(
        child=serializers.CharField(max_length=64), required=False, default=list, max_length=50
    )
    own_ticks = serializers.BooleanField(required=False, allow_null=True, default=None)


class PlanCardChangesSerializer(PlanCardDraftSerializer):
    """The owner's notes on named ideas, by the idea's zero-based index, with their draft."""

    notes = serializers.DictField(
        child=serializers.CharField(allow_blank=True, max_length=plan_card.MOST_IDEA_CHARACTERS)
    )


@api_view(["PUT"])
@staff_take_over
def plan_card_draft(request: Request, session_id: str, card_id: int) -> Response:
    """Keep what the owner has done on an open Ideas card before their chat message is sent,
    so a card that replaces it keeps their answers. Posts nothing, wakes nobody, starts
    nothing. A closed card is refused."""
    found = _session_for_view(request, session_id)
    card = get_object_or_404(PlanCard, pk=card_id, session=found)
    draft = PlanCardDraftSerializer(data=request.data)
    draft.is_valid(raise_exception=True)
    try:
        plan_card.keep_draft(
            card,
            draft.validated_data["ideas"],
            draft.validated_data["idea"],
            draft.validated_data["answers"],
            choices=draft.validated_data["choices"],
            answered=draft.validated_data["answered"],
            own_ticks=draft.validated_data["own_ticks"],
        )
    except plan_card.Replaced:
        # The owner never sees this save, so no notice: their message still goes.
        return Response({"detail": plan_card.ANSWER_THE_NEWEST}, status=status.HTTP_409_CONFLICT)
    except plan_card.NotOpen:
        return Response(
            {"detail": "This card was already answered."}, status=status.HTTP_409_CONFLICT
        )
    except plan_card.NotAChoice as wrong:
        return Response({"detail": str(wrong)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(["POST"])
@staff_take_over
def change_plan_card(request: Request, session_id: str, card_id: int) -> Response:
    """Send the owner's notes on named ideas of an open Ideas card as their message. The
    Producer rewrites only those ideas; nothing is made. A closed card is refused."""
    found = _session_for_view(request, session_id)
    if (refused := _paused_refusal(request, found)) is not None:
        return refused
    card = get_object_or_404(PlanCard, pk=card_id, session=found)
    changing = PlanCardChangesSerializer(data=request.data)
    changing.is_valid(raise_exception=True)
    try:
        notes = {int(index): note for index, note in changing.validated_data["notes"].items()}
    except ValueError:
        return Response(
            {"detail": "Name each idea by its place."}, status=status.HTTP_400_BAD_REQUEST
        )
    with transaction.atomic():
        hold_one_at_a_time_lock()
        found = _session_for_view(request, session_id)
        if another_session_is_busy(found):
            return Response({"detail": ANOTHER_SESSION_IS_BUSY}, status=status.HTTP_409_CONFLICT)
        if (refused := _too_many_chats_refusal(found, signed_in(request))) is not None:
            return refused
        try:
            message = plan_card.ask_changes(
                card,
                notes,
                changing.validated_data["ideas"],
                changing.validated_data["idea"],
                changing.validated_data["answers"],
                choices=changing.validated_data["choices"],
                answered=changing.validated_data["answered"],
                own_ticks=changing.validated_data["own_ticks"],
                sent_by=signed_in(request),
            )
        except plan_card.Replaced:
            post_notice(
                notices.product_for(found),
                notices.PLAN_CARD_REPLACED,
                plan_card.ANSWER_THE_NEWEST,
                Message.Level.INFO,
            )
            return Response(
                {"detail": plan_card.ANSWER_THE_NEWEST}, status=status.HTTP_409_CONFLICT
            )
        except plan_card.NotOpen:
            return Response(
                {"detail": "This card was already answered."}, status=status.HTTP_409_CONFLICT
            )
        except plan_card.NotAChoice as wrong:
            return Response({"detail": str(wrong)}, status=status.HTTP_400_BAD_REQUEST)
        pause.clear(found, message)
        wake_producer(str(found.pk))
    found.refresh_from_db(fields=["name", "paused_at"])
    return Response(
        {
            "session": SessionSerializer(found).data,
            "message": MessageSerializer(message, context={"request": request}).data,
        },
        status=status.HTTP_201_CREATED,
    )


class EditMessageSerializer(serializers.Serializer[None]):
    text = serializers.CharField(max_length=2 * MAX_PASTED_PAGE_CHARACTERS, allow_blank=True)


@api_view(["PATCH", "DELETE"])
@staff_take_over
def session_message(request: Request, session_id: str, seq: int) -> Response:
    with transaction.atomic():
        locked = _session_for_view(request, session_id, lock=True)
        message = get_object_or_404(locked.messages, role=Message.Role.USER, seq=seq)
        if not waiting_messages.can_change(message, locked):
            return Response(
                {"detail": waiting_messages.ALREADY_READ}, status=status.HTTP_409_CONFLICT
            )
        if request.method == "DELETE":
            waiting_messages.withdraw(message, locked)
            return Response(status=status.HTTP_204_NO_CONTENT)
        if message.passages.exists():
            return Response(
                {"detail": waiting_messages.PASSAGE_NOT_EDITABLE},
                status=status.HTTP_409_CONFLICT,
            )
        if getattr(message, "marked_video", None) is not None:
            return Response(
                {"detail": waiting_messages.FIXES_NOT_EDITABLE},
                status=status.HTTP_409_CONFLICT,
            )
        edited = EditMessageSerializer(data=request.data)
        edited.is_valid(raise_exception=True)
        words = str(edited.validated_data["text"]).replace("\r\n", "\n")
        limit = MAX_PASTED_PAGE_CHARACTERS if message.pasted_page else MAX_TEXT_CHARACTERS
        if len(words) > limit:
            return Response(
                {"detail": f"Keep the message to {limit:,} characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not words and (message.pasted_page or not message.attachments.exists()):
            return Response(
                {"detail": "Type something, or remove the message."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not words and message.attachments.filter(note_scene__isnull=False).exists():
            return Response(
                {"detail": "Say in the scene note what to take from its files."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        waiting_messages.edit(message, locked, words)
        return Response(MessageSerializer(message, context={"request": request}).data)


# Send now refused because the agent stopped on a safety block: only a new message starts it.
SEND_A_NEW_MESSAGE = (
    "The agent stopped and waits for a new message from you. Send a new message to carry on."
)


@api_view(["POST"])
@staff_take_over
def send_message_now(request: Request, session_id: str, seq: int) -> Response:
    """Send now on a waiting message: the producer reads it at once (agents/send_now.py).
    Its turn in flight is cut; work being made keeps running. During a pause it lets the
    producer run and read it, as a message sent does. Like a message sent, it never lets a
    chat start while another chat works."""
    with transaction.atomic():
        hold_one_at_a_time_lock()
        locked = _session_for_view(request, session_id, lock=True)
        if (refused := _paused_refusal(request, locked)) is not None:
            return refused
        if (refused := _too_many_chats_refusal(locked, signed_in(request))) is not None:
            return refused
        message = get_object_or_404(locked.messages, role=Message.Role.USER, seq=seq)
        if not send_now.is_waiting(message, locked):
            return Response(
                {"detail": waiting_messages.ALREADY_READ}, status=status.HTTP_409_CONFLICT
            )
        if another_session_is_busy(locked):
            return Response({"detail": ANOTHER_SESSION_IS_BUSY}, status=status.HTTP_409_CONFLICT)
        if waits_for_a_new_message(locked):
            return Response({"detail": SEND_A_NEW_MESSAGE}, status=status.HTTP_409_CONFLICT)
        send_now.send_now(locked, message)
        pause.clear(locked, message)
        wake_producer(str(locked.pk))
    message.refresh_from_db()
    return Response(MessageSerializer(message, context={"request": request}).data)


@api_view(["POST"])
@staff_take_over
def open_other_product(request: Request, session_id: str, other_id: int) -> Response:
    """Open the chat of another product this one showed, or of a full chat's own product, and
    say which chat it is. Pressed again it gives the same chat."""
    found = _session_for_view(request, session_id)
    get_object_or_404(found.other_products, pk=other_id)
    try:
        opened = own_chats.open_chat(found, other_id, pressed_by=signed_in(request))
    except own_chats.NotOpened as refused:
        return Response(refused.body, status=status.HTTP_409_CONFLICT)
    return Response({"session": str(opened)}, status=status.HTTP_201_CREATED)


def _scene_plan_revisions(session: Session) -> dict[int, int]:
    """The latest saved replan checkpoint for each ad, even if still wrapping up."""
    rows = (
        session.tool_calls.filter(asked_about=REPLAN_GO, answer="made")
        .values_list("job__number")
        .annotate(revision=Max("pk"))
        .order_by("job__number")
    )
    revisions: dict[int, int] = {}
    for number, revision in rows:
        ad = number or 1
        revisions[ad] = max(revisions.get(ad, 0), revision)
    return revisions


def _scene_plan_headers(revisions: dict[int, int]) -> dict[str, str]:
    return {
        SCENE_PLAN_HEADER: str(max(revisions.values(), default=0)),
        SCENE_PLANS_HEADER: json.dumps(revisions, separators=(",", ":")),
    }


def _send(session: Session, sending: SendSerializer, actor: User) -> Response:
    """Take the user's message, and start the producer's worker on it unless it is already
    working. Every message is the producer's.
    An interrupt is stored and acknowledged straight away rather than refused, and the
    working producer reads it next. Only one session works at a time, so a message to a
    session while another is busy is refused, and not kept."""
    sending.is_valid(raise_exception=True)
    photos: list[UploadedFile[bytes]] = sending.validated_data["photos"]
    videos: list[UploadedFile[bytes]] = sending.validated_data["videos"]
    # Looked at, kept and started under one lock, so no other message can start a
    # session between the look and the start.
    with transaction.atomic():
        hold_one_at_a_time_lock()
        session = get_object_or_404(
            Session.objects.select_for_update(), pk=session.pk, deleted_at__isnull=True
        )
        if another_session_is_busy(session):
            return Response({"detail": ANOTHER_SESSION_IS_BUSY}, status=status.HTTP_409_CONFLICT)
        if (too_many := _too_many_chats_refusal(session, actor)) is not None:
            return too_many
        pasted = sending.validated_data["pasted_page"]
        if (
            pasted
            and (refused_paste := _refuse_paste(session, photos, sending.validated_data["text"]))
            is not None
        ):
            return Response({"detail": refused_paste}, status=status.HTTP_400_BAD_REQUEST)
        kept = []
        ad = sending.validated_data.get("ad") if not pasted else None
        if ad is not None and not session.jobs.filter(number=ad).exists():
            return Response(
                {"ad": f"This chat has no ad {ad}."}, status=status.HTTP_400_BAD_REQUEST
            )
        try:
            passages = _checked_passages(session, sending.validated_data.get("passages", []))
            text = sending.validated_data["text"]
            if passages and len(messages.text_with_comments(text, passages)) > MAX_TEXT_CHARACTERS:
                raise serializers.ValidationError(
                    {"text": [f"Keep the whole message to {MAX_TEXT_CHARACTERS:,} characters."]}
                )
            selected = sending.validated_data.get("fixes")
            checked = (
                marked_fixes.prepare(session, selected, sending.validated_data["photo_fixes"])
                if selected is not None
                else None
            )
            scenes = _scenes_noted(
                session,
                sending.validated_data["photo_scenes"],
                sending.validated_data["photo_ads"],
                len(photos),
                "photo_scenes",
                ad=ad or 1,
            )
            video_scenes = _scenes_noted(
                session,
                sending.validated_data["video_scenes"],
                sending.validated_data["video_ads"],
                len(videos),
                "video_scenes",
                ad=ad or 1,
            )
        except serializers.ValidationError as refused:
            return Response(refused.detail, status=status.HTTP_400_BAD_REQUEST)
        if checked is not None:
            text = checked.text()
            ad = checked.video.ad
            scenes = [fix.scene_ref for fix in checked.photo_fixes]
        for photo, scene in zip(photos, scenes, strict=True):
            extension = mimetypes.guess_extension(photo.content_type or "") or ""
            key = file_store.save(
                f"sessions/{session.pk}/photos/{uuid.uuid4()}{extension}", photo.read()
            )
            kept.append(messages.AttachedFile(Attachment.Kind.PICTURE, key, note_for=scene))
        for video, scene in zip(videos, video_scenes, strict=True):
            # Copied in chunks: a video may be MOST_VIDEO_BYTES. Stored smaller once kept.
            key = file_store.save_upload(
                f"sessions/{session.pk}/videos/{uuid.uuid4()}"
                f"{VIDEO_TYPES[video.content_type or '']}",
                video,
            )
            transaction.on_commit(
                partial(shrink_owner_video.delay, str(session.pk), key), robust=True
            )
            kept.append(messages.AttachedFile(Attachment.Kind.VIDEO, key, note_for=scene))
        message = messages.add(
            session,
            role=Message.Role.USER,
            text=text,
            carrying=kept,
            replying_to=passages,
            ad=ad,
            pasted_page=pasted,
            sent_by=actor,
        )
        if checked is not None:
            checked.save(message)
        if sending.validated_data["send_now"] and not pasted:
            send_now.send_now(session, message)
        elif not pasted:
            send_now.read_at_once(session, message)
        # Whatever they sent, their message ends the pause: the producer reads it first.
        pause.clear(session, message)
        producer_summary.tell_owner_if_summarizing(session)
        # Only once the message is saved: a producer about to stop either finds it, or has
        # already stopped, and one is started here.
        wake_producer(str(session.pk))
    # The first message may just have named the session.
    session.refresh_from_db(fields=["name", "paused_at"])
    return Response(
        {
            "session": SessionSerializer(session).data,
            "message": MessageSerializer(message, context={"viewer": actor}).data,
        },
        status=status.HTTP_201_CREATED,
    )


class NotSent(Exception):
    """What was sent for a chat's owner was refused; the message says why."""


def start_session(
    owner: User, text: str, *, name: str = "", folder: Folder | None = None
) -> Session:
    """A new session of `owner` whose first message is `text`, sent exactly as if they had
    typed it. Without a `name` it gets one as any other does. Call it in a transaction, which
    NotSent should undo."""
    session = Session(owner=owner, folder=folder)
    if name:
        session.name, session.name_source = name, Session.NameSource.FIXED
    session.save()
    say(session, owner, text)
    return session


def say(session: Session, owner: User, text: str) -> None:
    """Send `text` in the owner's session, exactly as if they had typed it, or NotSent."""
    _went(_send(session, SendSerializer(data={"text": text}), owner))


def answer_with_the_picks(session: Session, owner: User, card: PlanCard) -> None:
    """Answer the session's Ideas card with the agent's own picks, exactly as if its owner had
    pressed it, or NotSent. Before it, plan_card.prepare_for_answer outside a transaction."""
    answering = PlanCardAnswerSerializer(data={"use_picks": True})
    answering.is_valid(raise_exception=True)
    _went(_answer(session, card, answering, owner))


def _went(sent: Response) -> None:
    if sent.status_code != status.HTTP_201_CREATED:
        raise NotSent(str(sent.data.get("detail", "")))


def _checked_passages(session: Session, selected: list[PassageInput]) -> list[Passage]:
    if not selected:
        return []
    sources = {
        source.seq: source
        for source in session.messages.filter(
            seq__in=[passage.message for passage in selected], role=Message.Role.AGENT
        ).select_related("plan_card")
    }
    passages = []
    for position, passage in enumerate(selected, start=1):
        source = sources.get(passage.message)
        if source is None:
            raise serializers.ValidationError(
                {"passages": [f"Message {passage.message} isn't an agent message in this chat."]}
            )
        text = " ".join(passage.text.split())
        on_card = text not in " ".join(source.text.split())
        if on_card and not any(text in " ".join(words.split()) for words in _card_texts(source)):
            raise serializers.ValidationError(
                {"passages": [f"The selected text isn't in message {passage.message} or its card."]}
            )
        passages.append(
            Passage(
                position=position,
                source=source,
                source_number=source.seq,
                on_card=on_card,
                text=passage.text,
                comment=passage.comment,
            )
        )
    return passages


def _card_texts(source: Message) -> list[str]:
    """Each text shown on a card, separately, so a selection cannot cross two of them."""
    if source.plan_card is None:
        return []
    card = source.plan_card.card
    texts = [card.get(field, "") for field in ("opening", "buy", "pick_why")]
    for question in card["questions"]:
        texts.append(question["asks"])
        for choice in question["choices"]:
            if isinstance(choice, str):
                texts.append(choice)
            else:
                texts.extend(
                    choice.get(field, "")
                    for field in (
                        "kind",
                        "title",
                        "built_on",
                        "opens",
                        "why",
                        "different_from_video",
                    )
                )
    return texts


def _scenes_noted(
    session: Session, numbers: list[int], ads: list[int], files: int, field: str, *, ad: int
) -> list[Scene | None]:
    """The scene of the note each file was sent with, from the scene numbers the scene cards
    sent and, beside them, each file's ad: none for each file sent in the chat box. Without
    `ads` every file's scene is in `ad`. Raises ValidationError for an ad the chat doesn't
    have, or a scene its plan doesn't have."""
    if not numbers:
        return [None] * files
    notes = list(zip(ads, numbers, strict=True)) if ads else [(ad, number) for number in numbers]
    planned = {
        (scene.job.number, scene.number): scene
        for scene in Scene.objects.filter(
            job__session=session,
            job__dropped_at__isnull=True,
            job__number__in={each for each, _ in notes},
            number__in=numbers,
        ).select_related("job")
    }
    for each, number in notes:
        if (each, number) in planned:
            continue
        if not ads:
            raise serializers.ValidationError(
                {field: f"The ad has no scene {number}: send the note again."}
            )
        if not session.jobs.filter(number=each).exists():
            raise serializers.ValidationError(
                {field: f"This chat has no ad {each}: send the note again."}
            )
        raise serializers.ValidationError(
            {field: f"Ad {each} has no scene {number}: send the note again."}
        )
    return [planned[note] for note in notes]


@api_view(["POST"])
@staff_take_over
def pause_session(request: Request, session_id: str) -> Response:
    """The pause button: cut the producer's turn in flight and start nothing new until the
    shop owner writes. Steps waiting for the worker are cancelled, steps it took finish and
    are kept, and the producer is told which on its next run (agents/pause.py). Pressing it
    again while paused does nothing more."""
    found = _session_for_view(request, session_id)
    pause.pause(found)
    return Response({"paused": True})


@api_view(["POST"])
def copy_session(request: Request, session_id: str) -> Response:
    """The Make a copy button (#566): a new session holding everything this one does, to try
    notes on while this one stays as it is. Refused, with the reason in plain words, while
    anything in it is still being made."""
    with transaction.atomic():
        # A copy inherits its folder, so it also takes the filing lock.
        hold_one_at_a_time_lock()
        found = _session_for_view(request, session_id)
        try:
            made = session_copy.copy(found, owner=signed_in(request))
        except session_copy.StillWorking as working:
            return Response({"detail": str(working)}, status=status.HTTP_409_CONFLICT)
    return Response(
        SessionSerializer(made, context={"request": request}).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET"])
def scenes(request: Request, session_id: str) -> Response:
    """Each scene card's saved pictures and clips, including work that has yet to land in
    chat. The clip versions still carry the starting pictures they were filmed from."""
    found = _session_for_view(request, session_id)
    revisions = _scene_plan_revisions(found)
    shown = (
        Scene.objects.filter(job__session=found)
        .select_related("job", "job__product")
        .order_by("job__number", "number")
    )
    cards = []
    for scene in shown:
        versions = work.versions(scene)
        gave_up = _scene_give_up(scene)
        if versions or gave_up:
            cards.append(_scene_card(scene, versions, gave_up=gave_up))
    # A replan committed during this read can invalidate some of these card numbers.
    current = _scene_plan_revisions(found)
    headers = _scene_plan_headers(current)
    if revisions != current:
        headers[SCENE_PLAN_STALE_HEADER] = "true"
        return Response([], headers=headers)
    return Response(cards, headers=headers)


def _scene_give_up(scene: Scene) -> dict[str, str | bool] | None:
    latest_run = SceneAgentRun.objects.filter(
        agent_fix__step__scene=scene, agent_fix__step__kind__in=one_agent_scenes.MAKING_STEPS
    ).order_by("-created_at", "-pk")
    decision = (
        ToolCall.objects.filter(
            tool="give_up",
            agent="producer",
            answer="made",
            scene_run_id=Subquery(latest_run.values("pk")[:1]),
            scene_run__finished_at__isnull=False,
        )
        .exclude(scene_run__agent_fix__gave_up="")
        .values_list(
            "arguments",
            "scene_run_id",
            "scene_run__agent_fix__step_id",
            "scene_run__agent_fix__kept_id",
        )
        .last()
    )
    if decision is None:
        return None
    arguments, run, anchor, kept = decision
    current = stale.current_clip(scene) if scene.status == Scene.Status.FINISHED else None
    kept_earlier = current is not None and current.pk == kept
    if scene.status == Scene.Status.FINISHED and not kept_earlier:
        return None
    latest_step = (
        scene.steps.filter(
            Q(pk=anchor) | Q(tool_call__scene_run_id=run), kind__in=one_agent_scenes.MAKING_STEPS
        )
        .order_by("-pk")
        .values_list("pk", flat=True)
        .first()
    )
    if not kept_earlier and (
        latest_step is None
        or not scene.steps.filter(pk=latest_step, **SceneStep.made_for(scene)).exists()
    ):
        return None
    return {
        "reason": arguments["reason"].strip(),
        "alternative": arguments["alternative"].strip(),
        **({"kept_earlier": True} if kept_earlier else {}),
    }


def _scene_card(
    scene: Scene, versions: list[work.Version], *, gave_up: dict[str, str | bool] | None
) -> dict[str, object]:
    clips = card_versions.shown(scene, made=versions)
    current = versions[-1].picture if versions else None
    pictures = _kept_pictures(scene, clips)
    return {
        "ad": scene.job.number,
        "scene": scene.number,
        "versions": [_card_version(each) for each in clips],
        **({"gave_up": gave_up} if gave_up else {}),
        **({"pictures": pictures} if pictures else {}),
        **({"picture": file_store.url(current.file)} if current is not None else {}),
    }


def _kept_pictures(scene: Scene, clips: list[card_versions.CardVersion]) -> list[dict[str, object]]:
    """Put each end picture beside its own starting picture, with the clips that used each.

    Open runs keep pictures before filming. Those pictures are visible on the card without
    becoming restorable clip versions or changing an existing clip's poster.
    """
    made = list(
        scene.produced.filter(
            scene_pictures.SAVED_PICTURE_STEP,
            kind__in=[ProducedItem.Kind.STARTING_PICTURE, ProducedItem.Kind.END_PICTURE],
            step__kind__in=scene_pictures.DRAWING_STEPS,
        )
        .exclude(file="")
        .select_related("made_from")
        .order_by("-created_at", "-pk")
    )
    groups: dict[int, tuple[ProducedItem, list[ProducedItem]]] = {}
    for picture in made:
        if picture.kind == ProducedItem.Kind.STARTING_PICTURE:
            if picture.back_to is None:
                groups.setdefault(picture.pk, (picture, []))
            continue
        start = picture.made_from
        if start is not None and start.scene_id == scene.pk:
            groups.setdefault(start.pk, (start, []))[1].append(picture)

    filmed_from: dict[int, list[int]] = defaultdict(list)
    filmed_to: dict[tuple[int, str], list[int]] = defaultdict(list)
    for version in clips:
        clip = version.clip
        if clip.picture_id is not None:
            filmed_from[clip.picture_id].append(version.number)
            if end_file := ((clip.sent or {}).get("end_picture") or {}).get("file"):
                filmed_to[clip.picture_id, end_file].append(version.number)

    return [
        {
            "number": start.version,
            "url": file_store.url(start.file),
            "clips": filmed_from[start.pk],
            "ends": [
                {
                    "number": end.version,
                    "url": file_store.url(end.file),
                    "clips": filmed_to[start.pk, end.file],
                }
                for end in ends
            ],
        }
        for start, ends in groups.values()
    ]


def _card_version(version: card_versions.CardVersion) -> dict[str, object]:
    picture = version.clip.picture
    return {
        "number": version.number,
        "clip": version.clip.pk,
        "label": version.label,
        "url": file_store.url(version.clip.file),
        "captions": [asdict(caption) for caption in card_versions.captions(version)],
        # Its first frame, for its thumbnail; null for a clip made from no starting picture.
        "picture": file_store.url(picture.file) if picture is not None else None,
        "verdict": (
            "unsure"
            if (
                version.verdict == "not_checked"
                and version.status != "checking"
                and owner_checks.asked_to_watch(version.clip)
            )
            else version.verdict
        ),
        "owner_check": owner_checks.choice(version.clip),
        "problem": version.problem,
        **({"still_wrong": version.still_wrong} if version.still_wrong else {}),
        "status": version.status,
        "in_ad": version.in_ad,
        "free": version.free,
        "line": version.line,
        "shows": version.shows,
        "refilm": version.refilm,
        # What it was sent, for the card to show under it.
        "sent": sent_lists.shown(version.clip),
    }


class UseVersionSerializer(serializers.Serializer[None]):
    version = serializers.IntegerField(min_value=1, help_text="The version to use: 2 for v2.")


class SceneAdSerializer(serializers.Serializer[None]):
    ad = serializers.IntegerField(min_value=1, default=1)


def _ad_number(request: Request) -> int:
    query = SceneAdSerializer(data=request.query_params)
    query.is_valid(raise_exception=True)
    return int(query.validated_data["ad"])


@api_view(["POST"])
@staff_take_over
def use_version(request: Request, session_id: str, scene: int) -> Response:
    """A tap of "Use this in the ad" on a scene's card: the version is swapped in by code, for
    nothing, the producer is told and woken, and the ad is assembled again once one was shown
    (agents/card_picks.py). Gives the scene's clips as they stand now. Refused, saying why, as
    the swap can't be done, and while another session works, as a message is."""
    found = _session_for_view(request, session_id)
    if (refused := _paused_refusal(request, found)) is not None:
        return refused
    using = UseVersionSerializer(data=request.data)
    using.is_valid(raise_exception=True)
    ad = _ad_number(request)
    with transaction.atomic():
        hold_one_at_a_time_lock()
        found = _session_for_view(request, session_id)
        if another_session_is_busy(found):
            return Response({"detail": ANOTHER_SESSION_IS_BUSY}, status=status.HTTP_409_CONFLICT)
        if (refused := _too_many_chats_refusal(found, signed_in(request))) is not None:
            return refused
        try:
            used = card_picks.use(found, scene, using.validated_data["version"], ad=ad)
        except card_versions.CantUse as refused:
            return Response({"detail": str(refused)}, status=status.HTTP_409_CONFLICT)
    return Response(
        {
            "ad": ad,
            "scene": scene,
            "versions": [_card_version(each) for each in card_versions.shown(used)],
        }
    )


def _refuse_paste(session: Session, photos: list[UploadedFile[bytes]], text: str) -> str | None:
    """Why the page panel's message in `session` is refused, or None to keep it: the chat
    must be waiting for the page to be pasted, with no pasted page still being checked, and
    the page must come with a photo, unless the paste is only a link, whose page has its own. A
    page with no photo can't be made into an ad until the
    whole product can be drawn from text."""
    if not messages.page_panel_wanted(session):
        return PAGE_PANEL_NOT_WANTED
    if page_panel.unlooked_at(session).exists():
        return PASTE_BEING_CHECKED
    if not photos and not page_panel.is_only_a_link(text):
        return ATTACH_A_PHOTO
    return None


class CheckClipSerializer(serializers.Serializer[None]):
    clip = serializers.IntegerField(min_value=1)
    choice = serializers.ChoiceField(choices=["right", "wrong"])
    note = serializers.CharField(
        required=False, default="", allow_blank=True, max_length=MAX_TEXT_CHARACTERS
    )


@api_view(["POST"])
@staff_take_over
def check_clip(request: Request, session_id: str, scene: int) -> Response:
    """Record an optional owner check; a wrong clip goes through the ordinary producer note."""
    session = _session_for_view(request, session_id)
    if (refused := _paused_refusal(request, session)) is not None:
        return refused
    checking = CheckClipSerializer(data=request.data)
    checking.is_valid(raise_exception=True)
    data = checking.validated_data
    ad = _ad_number(request)
    with transaction.atomic():
        hold_one_at_a_time_lock()
        session = _session_for_view(request, session_id)
        clip = get_object_or_404(
            ProducedItem.objects.select_for_update(),
            pk=data["clip"],
            kind=ProducedItem.Kind.CLIP,
            scene__number=scene,
            scene__removed_at__isnull=True,
            job__session=session,
            job__dropped_at__isnull=True,
            job__number=ad,
        )
        assert clip.scene is not None
        previous = owner_checks.choice(clip)
        if previous is not None and previous != data["choice"]:
            return Response(
                {"detail": "This clip has already been checked."}, status=status.HTTP_409_CONFLICT
            )
        if previous is None:
            if not owner_checks.can_check(clip):
                return Response(
                    {"detail": "Only a clip the check couldn't tell about needs this check."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            sent = None
            if data["choice"] == "wrong":
                response = _send(
                    session,
                    SendSerializer(data={"text": owner_checks.note(clip, data["note"]), "ad": ad}),
                    signed_in(request),
                )
                if response.status_code != status.HTTP_201_CREATED:
                    return response
                sent = response.data
            owner_checks.record(
                clip,
                data["choice"],
                data["note"],
                message_id=Message.objects.get(session=session, seq=sent["message"]["seq"]).pk
                if sent
                else None,
            )
        else:
            sent = None
    return Response(
        {
            "ad": ad,
            "scene": scene,
            "versions": [_card_version(one) for one in card_versions.shown(clip.scene)],
            "sent": sent,
        }
    )


class PlanCardAnswerSerializer(serializers.Serializer[None]):
    """The agent's picks, selected ideas by index, or the shop owner's own idea.

    Other answers use a zero-based choice index by question key. A missing answer keeps
    the agent's pick. The original choice keyed `plan` still accepts a single index.
    """

    use_picks = serializers.BooleanField(required=False, default=False)
    choices = serializers.DictField(
        child=serializers.IntegerField(min_value=0), required=False, default=dict
    )
    ideas = serializers.ListField(
        child=serializers.IntegerField(min_value=0), required=False, min_length=1, max_length=3
    )
    idea = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        max_length=2 * plan_card.MOST_IDEA_CHARACTERS,
        help_text="What the shop owner typed in the card's box instead of picking a plan.",
    )
    answers = serializers.DictField(
        child=serializers.CharField(
            allow_blank=True, trim_whitespace=False, max_length=plan_card.MOST_IDEA_CHARACTERS
        ),
        required=False,
        default=dict,
        help_text="What the shop owner typed under a question instead of ticking a choice.",
    )


@api_view(["POST", "DELETE"])
@staff_take_over
def plan_card_gift_box(request: Request, session_id: str, card_id: int) -> Response:
    """Link an owner's library photo to an open Ideas card, or clear its link."""
    from jobs.library_items import add_owner_photo

    found = _session_for_view(request, session_id)
    # Reading the photo is a paid model call; clearing the link is not.
    if request.method == "POST" and (refused := _paused_refusal(request, found)) is not None:
        return refused
    card = get_object_or_404(PlanCard, pk=card_id, session=found)
    if card.answered_at or card.replaced_at:
        return Response({"detail": "This card is closed."}, status=status.HTTP_409_CONFLICT)
    job = found.jobs.order_by("number").first()
    if job is None:
        return Response({"detail": "This card has no ad."}, status=status.HTTP_400_BAD_REQUEST)

    box = None
    if request.method == "POST":
        photo = request.FILES.get("photo")
        if photo is None or photo.content_type not in IMAGE_TYPES:
            return Response({"detail": "Add a photo."}, status=status.HTTP_400_BAD_REQUEST)
        if (photo.size or 0) > MAX_PHOTO_BYTES:
            return Response(
                {"detail": "That photo is too large."}, status=status.HTTP_400_BAD_REQUEST
            )
        extension = mimetypes.guess_extension(photo.content_type) or ""
        key = file_store.save(f"sessions/{found.pk}/photos/{uuid.uuid4()}{extension}", photo.read())
        item = add_owner_photo(job, key, key, "the shop's own gift box")
        if item is None:
            return Response(
                {"detail": "That photo couldn't be read. Try another."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        box = {"file": key, "library": item.number}

    # The go and card replacement hold the session lock first too. Labelling stays outside
    # the lock, so the owner can still give their go while the photo is being read.
    with transaction.atomic():
        found = _session_for_view(request, session_id, lock=True)
        card = get_object_or_404(PlanCard.objects.select_for_update(), pk=card_id, session=found)
        if card.answered_at or card.replaced_at:
            return Response({"detail": "This card is closed."}, status=status.HTTP_409_CONFLICT)
        if box is None:
            card.card.pop(plan_card.GIFT_BOX, None)
        else:
            card.card[plan_card.GIFT_BOX] = box
        card.save(update_fields=["card"])
        found.messages.filter(plan_card=card).update(change=messages.next_change(found))
    return Response({"card": plan_card.shown(card)})


@api_view(["POST"])
@staff_take_over
def answer_plan_card(request: Request, session_id: str, card_id: int) -> Response:
    """Answer the session's plan card: keeps the shop owner's choices, posts their message
    saying what was chosen, and starts the producer on it. A card answered or replaced
    already is refused."""
    found = _session_for_view(request, session_id)
    if (refused := _paused_refusal(request, found)) is not None:
        return refused
    card = get_object_or_404(PlanCard, pk=card_id, session=found)
    answering = PlanCardAnswerSerializer(data=request.data)
    answering.is_valid(raise_exception=True)
    plan_card.prepare_for_answer(found)
    return _answer(found, card, answering, signed_in(request))


def _answer(
    found: Session, card: PlanCard, answering: PlanCardAnswerSerializer, actor: User
) -> Response:
    choices = None if answering.validated_data["use_picks"] else answering.validated_data["choices"]
    with transaction.atomic():
        hold_one_at_a_time_lock()
        found = get_object_or_404(Session, pk=found.pk, deleted_at__isnull=True)
        if another_session_is_busy(found):
            return Response({"detail": ANOTHER_SESSION_IS_BUSY}, status=status.HTTP_409_CONFLICT)
        if (refused := _too_many_chats_refusal(found, actor)) is not None:
            return refused
        try:
            message = plan_card.answer(
                card,
                choices,
                answering.validated_data["idea"],
                ideas=answering.validated_data.get("ideas"),
                answers=answering.validated_data["answers"],
                sent_by=actor,
            )
        except ad_limit.LimitReached as reached:
            return Response(reached.response_body(), status=status.HTTP_409_CONFLICT)
        except plan_card.Replaced:
            post_notice(
                notices.product_for(found),
                notices.PLAN_CARD_REPLACED,
                plan_card.ANSWER_THE_NEWEST,
                Message.Level.INFO,
            )
            return Response(
                {"detail": plan_card.ANSWER_THE_NEWEST}, status=status.HTTP_409_CONFLICT
            )
        except plan_card.NotOpen:
            return Response(
                {"detail": "This card was already answered."},
                status=status.HTTP_409_CONFLICT,
            )
        except plan_card.NotAChoice as wrong:
            return Response({"detail": str(wrong)}, status=status.HTTP_400_BAD_REQUEST)
        pause.clear(found, message)
        wake_producer(str(found.pk))
    found.refresh_from_db(fields=["name", "paused_at"])
    return Response(
        {
            "session": SessionSerializer(found).data,
            "message": MessageSerializer(message, context={"viewer": actor}).data,
        },
        status=status.HTTP_201_CREATED,
    )
