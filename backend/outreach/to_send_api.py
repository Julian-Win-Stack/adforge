"""Staff's To send page (ticket #2020), and the shop a chat's ads are for in the chat's top bar.
Every address is staff's only."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db.models import Max, Q, QuerySet
from django.db.models.functions import Lower
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import permissions, serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.auth import MACHINE_USERNAME, signed_in
from activity import timeline
from adforge import file_store
from chat.models import Session
from jobs.models import ProducedItem

from . import (
    chats,
    connections,
    drafts,
    link_owners,
    notes,
    silence,
    sorting,
    tasks,
    wrong_links,
)
from .models import (
    AutomaticAd,
    Draft,
    Mailbox,
    OutreachMessage,
    OutreachSettings,
    OutreachThread,
    ShopChat,
    ShopLink,
    WritingRules,
    WrongLink,
)
from .newest_words import newest_words
from .shop_records import ShopRecords

# How many shops the picker lists at once; typing narrows them.
_SHOPS_LISTED = 40


class _StaffView(APIView):
    permission_classes = [permissions.IsAdminUser]

    def handle_exception(self, exc: Exception) -> Response:
        if isinstance(exc, drafts.Refused):
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return super().handle_exception(exc)


def goes_out_on(thread: OutreachThread) -> str:
    box = thread.mailbox
    return "Instantly" if box.kind == Mailbox.Kind.INSTANTLY else f"Gmail, {box.address}"


def _shop(thread: OutreachThread) -> dict[str, Any]:
    return {
        "thread": thread.pk,
        "shop": str(thread),
        "open_url": thread.open_url,
        "goes_out_on": goes_out_on(thread),
    }


def _said(reply: OutreachMessage | None) -> dict[str, Any] | None:
    if reply is None:
        return None
    return {"id": reply.pk, "pile": reply.pile, "at": reply.at, "text": newest_words(reply.text)}


def _chat(session: Session, videos: Iterable[tuple[int, str, Any]]) -> dict[str, Any]:
    return {
        "session": str(session.pk),
        "name": session.name,
        "made_at": session.created_at,
        "videos": [
            {"number": number, "video": file_store.url(file), "finished_at": finished_at}
            for number, file, finished_at in videos
        ],
    }


def _draft_rows() -> list[dict[str, Any]]:
    waiting = list(
        Draft.objects.filter(state=Draft.State.WAITING)
        .select_related("thread__mailbox", "last_message")
        .prefetch_related("sessions")
        .order_by("-made_at", "-pk")
    )
    replies = sorting.shown_replies([draft.thread for draft in waiting])
    files = {video["file"] for draft in waiting for video in draft.videos}
    made = {
        (item.job.session_id, item.file): item
        for item in ProducedItem.objects.filter(
            file__in=files, kind=ProducedItem.Kind.FINISHED_AD
        ).select_related("job")
    }
    pages = silence.product_pages(
        [draft.thread for draft in waiting if draft.kind in Draft.WORDLESS]
    )
    changing = drafts.being_changed(waiting)
    changed = dict(WritingRules.objects.values_list("kind", "changed_at"))
    hours = OutreachSettings.current().late_after_hours
    wrong = link_owners.problems([(draft.thread, draft.text) for draft in waiting])
    records = ShopRecords(draft.thread for draft in waiting)
    rows = []
    for draft, wrong_link in zip(waiting, wrong, strict=True):
        found = []
        for session in sorted(draft.sessions.all(), key=lambda one: one.created_at, reverse=True):
            items = [made.get((session.pk, video["file"])) for video in draft.videos]
            found.append(
                _chat(
                    session,
                    [(one.job.number, one.file, one.created_at) for one in items if one],
                )
            )
        # The row leads to the ad already started for the shop, and not to a second one.
        if draft.kind in Draft.WORDLESS and (begun := silence.ad_begun(draft, records)):
            found.append(_chat(begun, []))
        since = None if draft.kind in Draft.WORDLESS else silence.waits_since(draft, records)
        rows.append(
            {
                **_shop(draft.thread),
                "id": f"draft-{draft.pk}",
                "draft": draft.pk,
                "kind": draft.kind,
                "said": _said(replies.get(draft.thread_id)),
                "text": draft.text,
                "writing": draft.write_due_since is not None,
                "edited": draft.edited_at is not None,
                "basis": drafts.basis_of(draft),
                "may_edit": drafts.may_edit(draft, records.newest_email(draft.thread)),
                "waited": silence.waited_words(since) if since else None,
                "old_words": _old_words(draft, changed.get(draft.kind), since, hours),
                "notes": _notes(draft, records),
                "problem": draft.problem or wrong_link,
                "being_changed": drafts.BEING_CHANGED if draft.pk in changing else "",
                "sending": draft.send_began_at is not None and not draft.send_problem,
                "send_problem": draft.send_problem,
                "may_have_gone": draft.send_began_at is not None and bool(draft.send_problem),
                "chats": found,
                "known": _known(draft, records),
                "page": _page(pages.get(draft.thread_id)),
            }
        )
    return rows


def _old_words(
    draft: Draft, rules_changed: datetime | None, since: datetime | None, hours: int
) -> list[str]:
    """What changed since Julian put this draft in his own words, a line each. He can send it
    all the same."""
    if not draft.edited_at:
        return []
    said = []
    if rules_changed and draft.written_at and draft.written_at < rules_changed:
        said.append("Written before you changed your rules.")
    if not draft.written_late and silence.is_too_long(since, hours):
        said.append(silence.crossed_words(hours))
    return said


def _notes(draft: Draft, records: ShopRecords) -> list[dict[str, Any]]:
    """What Julian told AdForge about the shop, oldest first. `older`: for an earlier email."""
    if draft.kind in Draft.WORDLESS:
        return []
    found = notes.of_draft(draft, records)
    older = {one.pk for one in found.older}
    return [
        {"id": one.pk, "text": one.text, "at": one.at, "older": one.pk in older}
        for one in sorted([*found.older, *found.for_this_email], key=lambda one: (one.at, one.pk))
    ]


def _known(draft: Draft, records: ShopRecords) -> dict[str, str] | None:
    """What AdForge knows of a silent shop, and the end of it that stands out."""
    if draft.kind == Draft.Kind.VIDEO_OWED:
        words, end = silence.owed_words(draft.thread, records)
        return {"words": words, "end": end}
    if draft.kind == Draft.Kind.FOLLOW_UP and (
        video := silence.unanswered_video(draft.thread, silence.quiet_for(draft), records=records)
    ):
        return {"words": silence.watched_words(video, records), "end": "No reply, no tap."}
    return None


def _page(found: tuple[str, str] | None) -> dict[str, Any] | None:
    if found is None:
        return None
    return {"url": found[0], "words": found[1], "shared": chats.on_shared_site(found[0])}


def _pick_rows() -> list[dict[str, Any]]:
    asked = drafts.to_ask(chats.Shops())
    replies = sorting.shown_replies([thread for thread, _ in asked])
    return [
        {
            **_shop(thread),
            "id": f"pick-{thread.pk}",
            "kind": "pick",
            "said": _said(replies.get(thread.pk)),
            "chats": [
                _chat(one.session, [(ad.ad, ad.file, ad.finished_at) for ad in one.videos])
                for one in found
            ],
        }
        for thread, found in asked
    ]


# The kinds of an automatic ad's rows. One being made is nothing to do for Julian.
_BEING_MADE, _NEEDS_YOU = "being_made", "needs_you"


def _automatic_ads() -> QuerySet[AutomaticAd]:
    """The ads AdForge makes by itself that have a row: not a shop's that said no since."""
    emails = OutreachThread.objects.filter(never_write=True).values(email=Lower("shop_email"))
    return AutomaticAd.under_way().exclude(shop_email__in=emails)


def _automatic_ad_rows() -> list[dict[str, Any]]:
    ads = list(
        _automatic_ads().select_related("thread__mailbox", "session").order_by("-started_at")
    )
    replies = sorting.shown_replies([ad.thread for ad in ads])
    return [
        {
            **_shop(ad.thread),
            "id": f"automatic-{ad.pk}",
            "kind": _NEEDS_YOU if ad.needs else _BEING_MADE,
            "said": _said(replies.get(ad.thread_id)),
            "reason": ad.needs,
            "chats": [_chat(ad.session, [])],
        }
        for ad in ads
        if ad.session is not None
    ]


def _place(row: dict[str, Any]) -> int:
    if _is_ready_video(row):
        return 0
    return 2 if row["kind"] == _BEING_MADE else 1


def _is_ready_video(row: dict[str, Any]) -> bool:
    """Also while it is sent, and when a Send failed: the row stays where he pressed. One that
    is only written again keeps its place too, as it is ready again within seconds."""
    is_video = row["kind"] == Draft.Kind.VIDEO_READY
    return is_video and bool(row["text"]) and not (row["problem"] or row["being_changed"])


class ToSend(_StaffView):
    """GET /api/outreach/to-send/: every row. The video emails Julian can send now come first,
    together (his ask, Dec 22 2026), then the questions for him, then the rest. The ads that
    AdForge is making by itself, which need nothing from him, come last. `wrong_links` are the
    lines above them all: one shop's link in his email to another."""

    def get(self, request: Request) -> Response:
        rows = [*_pick_rows(), *_automatic_ad_rows(), *_draft_rows()]
        lines = [_wrong_link(one) for one in wrong_links.shown()]
        return Response({"rows": sorted(rows, key=_place), "wrong_links": lines})


def _wrong_link(wrong: WrongLink) -> dict[str, Any]:
    thread = wrong.message.thread
    return {
        "id": wrong.pk,
        "words": wrong_links.words(wrong),
        "shop": str(thread),
        "open_url": thread.open_url,
        "at": wrong.message.at,
        "can_lock": wrong.shop_link is not None,
        "locked": wrong.shop_link is not None and wrong.shop_link.locked_at is not None,
    }


class WrongLinkButton(_StaffView):
    """POST /api/outreach/wrong-links/<id>/<lock|unlock|write|dismiss>/: what Julian decides
    about one shop's link in his email to another."""

    def post(self, request: Request, wrong_id: int, button: str) -> Response:
        wrong = get_object_or_404(WrongLink.objects.select_related("message"), pk=wrong_id)
        if button == "lock":
            wrong_links.lock(wrong)
        elif button == "unlock":
            wrong_links.unlock(wrong)
        elif button == "dismiss":
            wrong_links.dismiss(wrong)
        elif button == "write":
            wrong_links.write_the_right_one(wrong, signed_in(request))
            tasks.keep_drafts.delay()
        else:
            raise Http404
        return Response(status=status.HTTP_204_NO_CONTENT)


class Summary(_StaffView):
    """GET /api/outreach/summary/: how many rows of To send wait for Julian, with the lines about
    a wrong link, and the mailboxes that are not read. Staff's page asks every minute, so it calls
    nothing outside. A deploy doesn't wait for it: only a click, scroll, tap or key counts as
    someone using the app (activity/touches.py)."""

    def get(self, request: Request) -> Response:
        waiting = Draft.objects.filter(state=Draft.State.WAITING).count()
        asked = len(drafts.to_ask(chats.Shops()))
        needs_him = _automatic_ads().exclude(needs="").count()
        return Response(
            {
                "to_send": waiting + asked + needs_him + wrong_links.undecided(),
                "not_read": connections.not_read(),
            }
        )


class DraftText(_StaffView):
    """PUT /api/outreach/drafts/<id>/ {"text", "shown", "problem", "basis"}: the email in Julian's
    own words, and the text, the line under it and the row's `basis` he started from. Answers with
    the new `basis`. A page from before there was a `basis` gives none, and a script's, with the
    machine key, is not looked at: with it only Julian's words go over ones put in meanwhile."""

    def put(self, request: Request, draft_id: int) -> Response:
        text, shown, problem = (_text(request, name) for name in ("text", "shown", "problem"))
        basis = None
        if "basis" in request.data and signed_in(request).username != MACHINE_USERNAME:
            basis = _text(request, "basis")
        now = drafts.edit(draft_id, text, shown=shown, problem=problem, basis=basis)
        return Response({"basis": now})


def _text(request: Request, name: str = "text") -> str:
    text = request.data.get(name) if isinstance(request.data, dict) else None
    if not isinstance(text, str):
        raise serializers.ValidationError({"detail": "Give the text."})
    return text


class DraftButton(_StaffView):
    """POST /api/outreach/drafts/<id>/<send|skip|unskip|write-again>/. Send takes {"text"},
    the email as the page shows it, and sends that or nothing. {"again": true} says Julian was
    asked about an email that may have gone already."""

    def post(self, request: Request, draft_id: int, button: str) -> Response:
        if button == "send":
            again = isinstance(request.data, dict) and request.data.get("again") is True
            drafts.send(draft_id, _text(request), signed_in(request), again=again)
        elif button == "skip":
            drafts.skip(draft_id)
        elif button == "unskip":
            drafts.unskip(draft_id)
        elif button == "write-again":
            drafts.write_again(draft_id)
        else:
            raise Http404
        tasks.keep_drafts.delay()
        return Response(status=status.HTTP_204_NO_CONTENT)


class DraftNotes(_StaffView):
    """POST /api/outreach/drafts/<id>/notes/ {"text"}: Julian tells AdForge something about this
    draft's shop, and the draft is changed by it."""

    def post(self, request: Request, draft_id: int) -> Response:
        drafts.add_note(draft_id, _text(request), signed_in(request))
        tasks.keep_drafts.delay()
        return Response(status=status.HTTP_204_NO_CONTENT)


class DraftNote(_StaffView):
    """DELETE /api/outreach/drafts/<id>/notes/<note>/: the note goes, and the draft is written
    again without it."""

    def delete(self, request: Request, draft_id: int, note_id: int) -> Response:
        drafts.remove_note(draft_id, note_id)
        tasks.keep_drafts.delay()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AskForEmail(_StaffView):
    """POST /api/outreach/threads/<id>/ask/ {"text"}: what an email to this shop should do, from
    its panel on the Shops page. Its draft waits on To send."""

    def post(self, request: Request, thread_id: int) -> Response:
        get_object_or_404(OutreachThread, pk=thread_id)
        drafts.ask_for(thread_id, _text(request), signed_in(request))
        tasks.keep_drafts.delay()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ShownSerializer(serializers.Serializer[None]):
    shown = serializers.ListField(child=serializers.UUIDField())


class PickSerializer(ShownSerializer):
    chosen = serializers.ListField(child=serializers.UUIDField())


class PickChats(_StaffView):
    """POST /api/outreach/threads/<id>/pick/ {"chosen", "shown"}: whose ads go in the shop's
    email, of the chats the page showed. None chosen: no email."""

    def post(self, request: Request, thread_id: int) -> Response:
        given = PickSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        drafts.pick(thread_id, given.validated_data["chosen"], given.validated_data["shown"])
        tasks.keep_drafts.delay()
        return Response(status=status.HTTP_204_NO_CONTENT)


class UnskipPick(_StaffView):
    """POST /api/outreach/threads/<id>/unskip/ {"shown"}: undo a Skip of "Which ads go in the
    email?", for the chats that row showed."""

    def post(self, request: Request, thread_id: int) -> Response:
        given = ShownSerializer(data=request.data)
        given.is_valid(raise_exception=True)
        drafts.unskip_pick(thread_id, given.validated_data["shown"])
        tasks.keep_drafts.delay()
        return Response(status=status.HTTP_204_NO_CONTENT)


def _choice(thread: OutreachThread) -> dict[str, Any]:
    return {**_shop(thread), "email": thread.shop_email}


class ShopChoices(_StaffView):
    """GET /api/outreach/shops/?q=: the shops a chat can be for, the newest emails first."""

    def get(self, request: Request) -> Response:
        threads = OutreachThread.objects.filter(never_write=False).select_related("mailbox")
        for word in request.query_params.get("q", "").replace("\x00", "").split()[:5]:
            threads = threads.filter(
                Q(shop_name__icontains=word)
                | Q(shop_email__icontains=word)
                | Q(website__icontains=word)
                | Q(product_name__icontains=word)
            )
        newest = threads.annotate(newest=Max("messages__at")).order_by("-newest", "-pk")
        return Response({"shops": [_choice(one) for one in newest[:_SHOPS_LISTED]]})


class ChatShop(_StaffView):
    """GET /api/outreach/chats/<session>/: the shop this chat's ads are for, and where its email
    stands. `chat` is null for a chat that isn't ready to send, or a shop's own. `about` is the
    shop of any chat, null when none is known.
    PUT {"thread"}: staff pick the shop."""

    def get(self, request: Request, session_id: UUID) -> Response:
        found = chats.one(session_id, chats.Shops())
        if found is None:
            return Response({"chat": None, "about": _own_chat(session_id)})
        chat, match = found
        threads = OutreachThread.objects.select_related("mailbox", "shop_link").filter(
            pk__in=match.threads
        )
        thread = threads.first() if match.thread else None
        about = _about(thread) if thread else None
        if not chat.ready:
            return Response({"chat": None, "about": about})
        return Response(
            {
                "chat": {
                    "shop": _choice(thread) if thread else None,
                    "may_be": [] if thread else [_choice(one) for one in threads],
                    **_stands(chat, match, thread),
                },
                "about": about,
            }
        )

    def put(self, request: Request, session_id: UUID) -> Response:
        session = get_object_or_404(chats.made_by_staff(), pk=session_id)
        given = request.data.get("thread") if isinstance(request.data, dict) else None
        if not isinstance(given, int) or isinstance(given, bool):
            raise serializers.ValidationError({"detail": "Give the shop."})
        chats.pick_shop(session, get_object_or_404(OutreachThread, pk=given))
        tasks.keep_drafts.delay()
        return self.get(request, session_id)


def _about(thread: OutreachThread) -> dict[str, Any]:
    """The shop a chat staff made is for."""
    link: ShopLink | None = getattr(thread, "shop_link", None)
    return {
        "shop": str(thread),
        "email": thread.shop_email,
        "open_url": thread.open_url,
        "person": link.account_id if link else None,
        "own": False,
    }


def _own_chat(session_id: UUID) -> dict[str, Any] | None:
    """The shop whose own chat this is. `shop` is blank for one that signed up without a link
    of its own."""
    session = (
        Session.objects.filter(pk=session_id, deleted_at=None, owner__in=timeline.shops())
        .select_related("owner__shop_link__thread")
        .first()
    )
    if session is None or session.owner is None:
        return None
    link: ShopLink | None = getattr(session.owner, "shop_link", None)
    return {
        "shop": link.shop_name if link else "",
        "email": session.owner.email or session.owner.username,
        "open_url": link.thread.open_url if link and link.thread else "",
        "person": session.owner.pk,
        "own": True,
    }


def _stands(chat: chats.Chat, match: chats.Match, thread: OutreachThread | None) -> dict[str, Any]:
    """Why the chat has no email, or that it waits on To send, in plain words. `newer` is the
    chat that keeps it from going."""
    if thread is None:
        if len(match.threads) > 1:
            return {"state": "no_shop", "why": f"{len(match.threads)} shops fit. Pick one."}
        if match.named:
            why = "AdForge hasn't read the email thread in this chat's name. Pick the shop."
            return {"state": "no_shop", "why": why}
        return {"state": "no_shop", "why": "Pick the shop to get its email written."}
    if drafts.said_no(thread):
        return _held(drafts.SAID_NO)
    if chat.left_out == ShopChat.LeftOut.NOT_PICKED:
        return _held("Left out of this shop's email: you picked another chat.")
    if chat.left_out == ShopChat.LeftOut.SKIPPED:
        return _held("You skipped this shop's email.")
    if not chat.videos and chat.emailed:
        return _held("This shop already got the ads of this chat.")
    if not chat.videos:
        return _held("No email yet: this chat has no finished ad.")
    waiting = Draft.objects.filter(
        thread=thread, kind=Draft.Kind.VIDEO_READY, state=Draft.State.WAITING
    )
    if waiting.filter(sessions=chat.session).exists():
        return {"state": "waiting", "why": drafts.EMAIL_WAITS}
    found = chats.of_thread(thread, chats.Shops())
    counting = [one for one in found if one.counts]
    if len(counting) > 1:
        return {"state": "waiting", "why": "This shop has more chats ready. Pick the ads."}
    mine = next((one for one in found if one.session == chat.session), None)
    newer = drafts.newer_holding(found, mine) if mine else None
    if newer is not None:
        why = "with no finished ad" if newer.ready else "that isn't Ready to send"
        return {
            **_held(f"No email yet: this shop has a newer chat {why}."),
            "newer": str(newer.session.pk),
        }
    return {"state": "waiting", "why": "Its email is being written."}


def _held(why: str) -> dict[str, Any]:
    return {"state": "held", "why": why}
