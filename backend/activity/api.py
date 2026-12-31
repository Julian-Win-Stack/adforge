"""The page's reports of what a person did (spec #1766, "Write API"), and staff's reading
of them ("Read API"). The write addresses hold none of the words privacy blockers match, or
a shop running one would send nothing, and answer 204 whatever was stored: recording never
changes what the person sees. The read endpoints are staff's, and the machine key's."""

import uuid
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_datetime
from rest_framework import permissions, status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import BaseParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts import payments
from accounts.api import check_csrf
from accounts.auth import signed_in
from chat.models import Session
from chat.sharing import watch_link, working_link

from . import (
    answer_mail,
    fix_pointer,
    in_the_app,
    post_question,
    ready_mail,
    recording,
    screens,
    sent_days,
    shared_download,
    shared_question,
    shop_chats,
    shops,
    staff_looks,
    timeline,
    touches,
)
from .lines import ALL_SHARED
from .models import FixPointerEnd, PostAnswer, Row, ScreenPart, SharedAnswer


def _user_agent(request: Request) -> str:
    return str(request.headers.get("User-Agent", ""))


class Seen(APIView):
    """POST /api/seen/: a ping from the app's page saying it is open (or hidden), with the
    rows it queued. Any signed-in account; 120 calls a minute each."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "seen"

    def post(self, request: Request) -> Response:
        network = staff_looks.network(request._request)
        recording.page_report(request.user, request.data, _user_agent(request), network)
        return Response(status=status.HTTP_204_NO_CONTENT)


class _Bytes(BaseParser):
    """The body as it came, up to one byte past the biggest part: enough to know it is too big."""

    media_type = "application/octet-stream"

    def parse(
        self, stream: Any, media_type: Any = None, parser_context: Any = None
    ) -> dict[str, bytes]:
        return {"bytes": stream.read(screens.BIGGEST_PART + 1)}


class ScreenSeen(APIView):
    """POST /api/seen/screen/?page=<page load>&number=<n>: the next few seconds of the screen
    recording of the app's page, its events as JSON, gzipped where the browser can. Answers
    204 whatever was kept (activity/screens.py:keep)."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "seen-screen"
    parser_classes = [_Bytes]

    def post(self, request: Request) -> Response:
        page, number = (request.query_params.get(key, "") for key in ("page", "number"))
        data = request.data.get("bytes", b"") if isinstance(request.data, dict) else b""
        screens.keep(request.user, page, number, data)
        return Response(status=status.HTTP_204_NO_CONTENT)


class Touched(APIView):
    """POST /api/touch/ {"page"}: someone just clicked, scrolled, tapped or typed on any page,
    signed in or not, so a deploy waits (activity/touches.py). No CSRF: all it can do is note
    that the browser's own account is here. 60 calls a minute per IP address."""

    authentication_classes: list[type] = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "touch"

    def post(self, request: Request) -> Response:
        said = request.data if isinstance(request.data, dict) else {}
        touches.touched(get_user(request._request), said.get("page"))
        return Response(status=status.HTTP_204_NO_CONTENT)


class SharedSeen(APIView):
    """POST /api/shared/<token>/seen/: plays, downloads, presses, failed loads and how long
    it was on screen, for a shared video's page, with no sign-in and no CSRF, as the page's other
    call (chat/sharing.py:shared). A stopped or unknown link is not found. Nothing is kept
    when the look is staff's own (activity/staff_looks.py)."""

    authentication_classes: list[type] = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "shared-seen"

    def post(self, request: Request, token: str) -> Response:
        link = working_link(token)
        said = request.data if isinstance(request.data, dict) else {}
        if not staff_looks.is_staff_look(request._request, recording.viewer_id(said.get("viewer"))):
            recording.shared_report(link, request.data, _user_agent(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class DoorSeen(APIView):
    """POST /api/door/seen/: what a visitor did on a page before sign-in (a shop's own link, the
    sign-in and sign-up page, the Terms), in the body of POST /api/seen/ with the shop's own
    link's token as "link" when the page is one. No sign-in and no CSRF. Nothing is kept when the
    look is staff's own."""

    authentication_classes: list[type] = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "door-seen"

    def post(self, request: Request) -> Response:
        said = request.data if isinstance(request.data, dict) else {}
        if not staff_looks.is_staff_look(request._request, recording.viewer_id(said.get("viewer"))):
            recording.door_report(said, _user_agent(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class PaySeen(APIView):
    """POST /api/pay/seen/: looks at the offer's box on the pay link's page, signed in or not
    (activity/founder_video.py). Nothing is kept when the look is staff's own."""

    authentication_classes: list[type] = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "shared-seen"

    def post(self, request: Request) -> Response:
        said = request.data if isinstance(request.data, dict) else {}
        if not staff_looks.is_staff_look(request._request, recording.viewer_id(said.get("viewer"))):
            recording.pay_report(get_user(request._request), said, _user_agent(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class EmailedVideo(APIView):
    """POST /api/sessions/<id>/emailed-video/: someone signed out opened the address of a chat
    whose ready email had it on its button (ready_mail.py:emailed_video). Answers {"code"}, the
    watch page's code of its finished video, or not found. No sign-in, and nothing of the chat."""

    authentication_classes: list[type] = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "shop-link"

    def post(self, request: Request, session_id: str) -> Response:
        link = ready_mail.emailed_video(get_object_or_404(Session, pk=session_id))
        if link is None:
            raise Http404
        return Response({"code": link.token})


class SharedQuestion(APIView):
    """POST /api/shared/<token>/answer/ {"viewer", "answer", "text"?}: a viewer's answer to
    "Is it good enough to post?" under a shared video, or the text they sent after it or
    instead of picking one ("own_words"), with no sign-in (activity/shared_question.py). Blank
    text with a pick takes back the words sent with it; a null "answer" takes theirs off. With
    "page", "video_at" and "box" (the page load, how far into the video, and where the words were
    written) for the steps kept (activity/box_steps.py). Answers what is kept. A link that asks
    nothing is not found. Staff see what a shop would, and nothing they answer is kept or
    emailed."""

    authentication_classes: list[type] = []
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "shared-answer"

    def post(self, request: Request, token: str) -> Response:
        link = working_link(token)
        said = request.data if isinstance(request.data, dict) else {}
        answer, text = said.get("answer"), said.get("text")
        viewer = recording.viewer_id(said.get("viewer"))
        if not viewer:
            raise ValidationError({"viewer": "Give the viewer's id."})
        # A null answer takes theirs off; a missing one is a mistake.
        if not (answer is None and "answer" in said) and answer not in SharedAnswer.Answer.values:
            raise ValidationError({"answer": "Give one of the answers."})
        if text is not None and not isinstance(text, str):
            raise ValidationError({"text": "Give words."})
        if answer is not None and shared_question.says_nothing(answer, text):
            raise ValidationError({"text": "Give words."})
        if not shared_question.asks(link):
            return Response({"detail": "Nothing is asked here."}, status=404)
        account = get_user(request._request)
        if staff_looks.is_staff_look(request._request, viewer):
            return Response(shared_question.staff_state(link, account, answer, text))
        look = recording.box_look(said, _user_agent(request))
        if answer is None:
            shared_question.take_off(link, viewer, look)
        else:
            kept, new = shared_question.save(link, viewer, SharedAnswer.Answer(answer), text, look)
            if new:
                answer_mail.queue(kept)
        return Response(shared_question.state(link, viewer, account))


class SharedCardPage(APIView):
    """POST /api/shared/<token>/card/ {"viewer"}: opens the Stripe page for the shop this ad was
    sent to and answers {"url"} (activity/shared_download.py). It takes no email: the link says
    whose card it is. A link that asks for no card is not found."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "pay-link"

    def post(self, request: Request, token: str) -> Response:
        check_csrf(request)
        link = working_link(token)
        site = settings.PUBLIC_APP_URL or request.build_absolute_uri("/")
        said = request.data if isinstance(request.data, dict) else {}
        viewer = recording.viewer_id(said.get("viewer"))
        try:
            page = watch_link(site, link)
            url = shared_download.open_card_page(link, request.user, page, viewer)
        except payments.StripeFailed:
            detail = "Couldn't open the card page. Try again in a minute."
            return Response({"detail": detail}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        if url is None:
            raise Http404
        if not staff_looks.is_staff_look(request._request, viewer):
            recording.record(
                Row.Kind.SHARED_CARD,
                shared_video=link,
                user_agent=_user_agent(request),
                viewer=viewer,
            )
        return Response({"url": url}, status=status.HTTP_201_CREATED)


class Everyone(APIView):
    """GET /api/activity/: every shop with its twelve steps (staff and the machine key)."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(timeline.everyone())


class PersonTimeline(APIView):
    """GET /api/activity/<user id>/?before=&limit=: one shop's story: its videos, sittings and
    rows, oldest first. With `raw=1` every stored row by itself; with `as=text` as plain text, all
    of it unless a limit is given. A staff account or an unknown id is not found."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request, user_id: int) -> HttpResponse:
        person = get_object_or_404(timeline.shops(), pk=user_id)
        asked_before = request.query_params.get("before")
        before = parse_datetime(asked_before) if asked_before else None
        if asked_before and before is None:
            raise ValidationError({"before": "Give a time, as 2026-12-15T21:57:09Z."})
        asked_limit = request.query_params.get("limit", "")
        if asked_limit and not asked_limit.isdigit():
            raise ValidationError({"limit": "Give a whole number."})
        limit = int(asked_limit) if asked_limit else None
        raw = request.query_params.get("raw") == "1"
        if request.query_params.get("as") == "text":
            text = timeline.person_text(person, before=before, limit=limit, raw=raw)
            return HttpResponse(text, content_type="text/plain; charset=utf-8")
        return Response(
            timeline.person_timeline(
                person, before=before, limit=limit or timeline.DEFAULT_LIMIT, raw=raw
            )
        )


class Recording(APIView):
    """GET /api/activity/<user id>/recordings/<page>/: the parts of one screen recording, in
    order, each with its number and when it arrived."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request, user_id: int, page: str) -> Response:
        parts = screens.parts(user_id, page)
        if not parts:
            raise Http404
        return Response({"parts": parts})


class RecordingPart(APIView):
    """GET /api/activity/<user id>/recordings/<page>/<number>/: one part's events, as JSON."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request, user_id: int, page: str, number: int) -> HttpResponse:
        part = get_object_or_404(ScreenPart, user_id=user_id, page=page, number=number)
        return HttpResponse(
            bytes(part.data),
            content_type="application/json",
            headers={"Content-Encoding": "gzip", "Cache-Control": "private, max-age=3600"},
        )


class Links(APIView):
    """GET /api/activity/links/: sign-up links and shared videos, with their opens."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(timeline.links(settings.PUBLIC_APP_URL or request.build_absolute_uri("/")))


class Shops(APIView):
    """GET /api/activity/shops/: every shop with what it did with the videos it was sent, and
    how many shops got to each step (activity/shops.py)."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(shops.everything())


class InTheApp(APIView):
    """GET /api/activity/in-the-app/: every shop with an account, by when it last came, and what it
    did that day (activity/in_the_app.py)."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response(in_the_app.everything())


class SentDays(APIView):
    """GET /api/activity/shops/days/: every day a video was sent, with what each shop did with that
    day's videos (activity/sent_days.py)."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        base_url = settings.PUBLIC_APP_URL or request.build_absolute_uri("/")
        return Response(sent_days.by_day(base_url))


class OneShop(APIView):
    """GET /api/activity/shops/one/?key=: everything about one shop of that list. The key
    "account:<user id>" finds the shop whose account it is."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        base_url = settings.PUBLIC_APP_URL or request.build_absolute_uri("/")
        found = shops.one(request.query_params.get("key", ""), base_url)
        if found is None:
            raise Http404
        return Response(found)


class ShopChats(APIView):
    """GET /api/activity/chats/: every chat of a shop's account (activity/shop_chats.py)."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request) -> Response:
        return Response({"chats": shop_chats.every_chat()})


class ShopChat(APIView):
    """GET /api/activity/chats/<id>/: all that was written in one of them. A chat of staff's own is
    not found."""

    permission_classes = [permissions.IsAdminUser]

    def get(self, request: Request, session_id: uuid.UUID) -> Response:
        written = shop_chats.one_chat(session_id)
        if written is None:
            raise Http404
        return Response({"messages": written})


class OwnAccount(APIView):
    """POST /api/activity/accounts/<id>/own/ {"own": true|false}: This account is mine, or not any
    more: it moves that account under Yours on In the app and its chats on the Chats tab, and
    changes nothing else."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request, user_id: int) -> Response:
        account = get_object_or_404(timeline.shops(), pk=user_id)
        own = request.data.get("own") if isinstance(request.data, dict) else None
        if not isinstance(own, bool):
            raise ValidationError({"own": "Give true or false."})
        shop_chats.mark_own(account, own)
        return Response(status=status.HTTP_204_NO_CONTENT)


class Mine(APIView):
    """POST /api/activity/rows/<id>/mine/ {"mine": true|false}: This was me, or Undo, on one
    shared link's row (spec #1971, activity/staff_looks.py:hide). Staff only."""

    permission_classes = [permissions.IsAdminUser]

    def post(self, request: Request, row_id: int) -> Response:
        row = get_object_or_404(Row, pk=row_id, kind__in=ALL_SHARED)
        mine = request.data.get("mine") if isinstance(request.data, dict) else None
        if not isinstance(mine, bool):
            raise ValidationError({"mine": "Give true or false."})
        staff_looks.hide(row, signed_in(request), mine)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PostQuestion(APIView):
    """GET and POST /api/sessions/<id>/post-question/: the chat's ads still to be asked
    "Would you post this ad?" about, and the owner's answer (ticket #1774). Staff and other accounts
    are asked about nothing; an ad not asked about is not found, and one whose box was closed
    or whose answer was sent is a conflict."""

    def get(self, request: Request, session_id: str) -> Response:
        session = get_object_or_404(Session, pk=session_id)
        return Response({"ads": post_question.offered(request.user, session)})

    def post(self, request: Request, session_id: str) -> Response:
        session = get_object_or_404(Session, pk=session_id)
        said = request.data if isinstance(request.data, dict) else {}
        ad, answer, why = (said.get(key) for key in ("ad", "answer", "why"))
        if not isinstance(ad, int) or isinstance(ad, bool):
            raise ValidationError({"ad": "Give the ad's number."})
        if answer not in PostAnswer.Answer.values:
            raise ValidationError({"answer": "Give yes, not_yet or closed."})
        if why is not None and not isinstance(why, str):
            raise ValidationError({"why": "Give words."})
        try:
            post_question.save(request.user, session, ad, answer, why)
        except post_question.NotAsked:
            return Response({"detail": "This ad is not asked about."}, status=404)
        except post_question.AlreadyAnswered:
            return Response({"detail": "This ad was already answered."}, status=409)
        return Response(status=status.HTTP_204_NO_CONTENT)


class FixPointer(APIView):
    """GET and POST /api/sessions/<id>/fix-pointer/: the chat's finished ads that still show
    the pointer at Mark a fix (ticket #1807), and ending it for one ad. Staff and other
    accounts are shown nothing; an ad outside the owner's first batch is not found."""

    def get(self, request: Request, session_id: str) -> Response:
        session = get_object_or_404(Session, pk=session_id)
        return Response({"ads": fix_pointer.pointed(request.user, session)})

    def post(self, request: Request, session_id: str) -> Response:
        session = get_object_or_404(Session, pk=session_id)
        said = request.data if isinstance(request.data, dict) else {}
        ad, how = said.get("ad"), said.get("how")
        if not isinstance(ad, int) or isinstance(ad, bool):
            raise ValidationError({"ad": "Give the ad's number."})
        if how not in FixPointerEnd.How.values:
            raise ValidationError({"how": "Give marked_fix or closed."})
        try:
            fix_pointer.end(request.user, session, ad, how)
        except fix_pointer.NotPointed:
            return Response({"detail": "This ad shows no pointer."}, status=404)
        return Response(status=status.HTTP_204_NO_CONTENT)
