"""The ad AdForge makes by itself for a shop that wants its video and hasn't started its own
(ADR 0058). The model only says that the shop wants it (sorting.py); whether an ad starts is
decided here, in code. The ad is made in a staff chat, as Julian makes one by hand, and AdForge
answers that chat's questions for him. Nothing goes to the shop from here: the finished ad waits
on To send."""

import logging
import re
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from itertools import islice

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Max, Q, QuerySet, Sum
from django.utils import timezone

from activity import stuck_alerts, touches
from adforge import monitoring
from chat import owner_waiting
from chat.models import Folder, Message, Session
from gateway.models import ModelCall
from jobs.models import Job, PlanCard, ProducedItem
from jobs.product_page_finder import FoundProduct, product_named_at

from . import chats, mailboxes, shop_links, silence
from .models import AutomaticAd, Draft, OutreachMessage, OutreachSettings, OutreachThread, ShopLink
from .newest_words import newest_words

logger = logging.getLogger(__name__)

Pile = OutreachThread.Pile

# How long a shop has to start its own ad.
WAITS = timedelta(minutes=10)
# How long the product search may take, from when it was first asked for, before the shop's
# product counts as not found.
SEARCHED_FOR = timedelta(hours=1)
# How long the shop's ad waits for a Gmail account that is read for the first time.
READ_WITHIN = timedelta(hours=1)
# How many may be made at once: shops using the app must not be slowed.
AT_ONCE = 4

ASK = "Please make 1 ad. Make the best ad you can for this product."
OWN_PICK = "Go with your own pick."
# How long a typed question waits, so that whatever the agent still does comes first.
ANSWERS_AFTER = timedelta(seconds=30)
MOST_QUESTIONS = 5
MOST_CARDS = 6
MOST_COST = Decimal(20)
MADE_WITHIN = timedelta(hours=2)

_LINK = re.compile(r"(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}/[^\s<>()\[\]\"']+", re.IGNORECASE)
# How many links in the shop's emails are opened to find its product.
MOST_LINKS = 3


# --- Starting one ---


def due() -> QuerySet[OutreachMessage]:
    """The replies that want the video and have neither an ad nor a reason against one yet."""
    return OutreachMessage.objects.filter(ad_due_since__isnull=False)


def start_due() -> list[int]:
    """Start the ads whose ten minutes are over, the shop that waits longest first. Returns the
    links whose product must be searched for first. Call it from one worker at a time."""
    to_search = []
    for message in due().select_related("thread").order_by("ad_due_since", "pk"):
        try:
            if link := _start(message):
                to_search.append(link.pk)
        except Exception as error:  # One shop's trouble never holds up the others.
            logger.exception("No ad could be started for outreach message %s", message.pk)
            monitoring.failed(
                "automatic_ad_not_started", type(error).__name__, outreach_message=message.pk
            )
    return to_search


def _start(message: OutreachMessage) -> ShopLink | None:
    """Start this shop's ad, let the shop go, or leave it for the next look."""
    shops = chats.Shops()
    threads = _of_shop(message.thread, shops)
    if why := _turned_down(message, threads, shops):
        _let_go(message, why)
        return None
    if _waits(message, threads):
        return None
    link = shop_links.for_thread(message.thread, sent=False)
    if not link.product_page and link.product_search == ShopLink.Search.LOOKING:
        if message.ad_search_since is None:
            message.ad_search_since = timezone.now()
            message.save(update_fields=["ad_search_since"])
        if timezone.now() < message.ad_search_since + SEARCHED_FOR:
            return link
    # A shop with no page gets its row at once: only an ad waits for a place or a deploy.
    if link.product_page and (touches.deploy_waits() or _being_made() >= AT_ONCE):
        return None
    if named := _named_by_shop(threads, message.thread):
        shop_links.use_product(link, named)
    _begin(message, link)
    return None


def _of_shop(thread: OutreachThread, shops: chats.Shops) -> QuerySet[OutreachThread]:
    return OutreachThread.objects.filter(pk__in=shops.same_shop(thread))


def _turned_down(
    message: OutreachMessage, threads: QuerySet[OutreachThread], shops: chats.Shops
) -> str:
    """The rule that says this shop gets no ad by itself, or ""."""
    switch = OutreachSettings.current()
    if switch.automatic_ads_on_since is None or _maker(switch) is None:
        return "it is switched off"
    if message.at <= switch.automatic_ads_on_since:
        return "the reply came before it was switched on"
    if message.pile not in (Pile.YES, Pile.OTHER):
        return "the reply is a no or a machine's"
    if threads.filter(never_write=True).exists():
        return "the shop said no"
    # One that wants the video too is due itself. Any other waits on To send for Julian.
    newer = OutreachMessage.objects.filter(thread__in=threads, at__gt=message.at, pile=Pile.OTHER)
    if newer.filter(ad_due_since=None).exists():
        return "the shop wrote something else since"
    if AutomaticAd.objects.filter(
        Q(thread__in=threads) | Q(shop_email__iexact=message.thread.shop_email)
    ).exists():
        return "the shop already had one"
    if _signed_up(threads):
        return "the shop signed up"
    if silence.video_was_emailed(threads):
        return "a video was emailed to the shop"
    if chats.for_shop(threads.select_related("mailbox"), shops) is not None:
        return "staff have a chat for the shop"
    return ""


def _maker(switch: OutreachSettings) -> User | None:
    """The staff account the ads are made in."""
    by = switch.automatic_ads_by
    return by if by is not None and by.is_active and by.is_staff else None


def _signed_up(threads: QuerySet[OutreachThread]) -> bool:
    if silence.made_its_own(threads):
        return True
    its = Q()
    for email in {email.lower() for email in threads.values_list("shop_email", flat=True)}:
        its |= Q(username__iexact=email) | Q(email__iexact=email)
    return User.objects.filter(its).exists() or chats.of_shops_own(threads) is not None


def _waits(message: OutreachMessage, threads: QuerySet[OutreachThread]) -> bool:
    """Whether it is too early: an email of the shop may still be a no, its automatic reply is
    on its way, or it has time left to start its own ad."""
    emails = OutreachMessage.objects.filter(thread__in=threads, sender=OutreachMessage.Sender.SHOP)
    if emails.filter(Q(pile=Pile.NOT_SORTED) | Q(answer_due_since__isnull=False)).exists():
        return True
    replied = threads.aggregate(at=Max("auto_replied_at"))["at"]
    since = max(at for at in (message.ad_due_since, replied) if at is not None)
    waited = timezone.now() - since
    # A no can be in a mailbox still read for the first time. One that never ends holds up no ad.
    unread = mailboxes.connected_gmail().filter(all_searched_at=None).exists()
    return waited < WAITS or (unread and waited < WAITS + READ_WITHIN)


def _being_made() -> int:
    """How many take up the machine now. One that waits for a person takes none of it."""
    from agents.tasks import working_chats  # agents reads this app.

    ads = unfinished().filter(session__isnull=False, session__deleted_at=None)
    working = working_chats(Session.objects.filter(automatic_ad__in=ads))
    return ads.filter(Q(needs="") | Q(session__in=working)).count()


def _named_by_shop(
    threads: QuerySet[OutreachThread], thread: OutreachThread
) -> FoundProduct | None:
    """The product whose page on its own site the shop wrote in its newest email that has one."""
    for link in islice(_links_of_shop(threads, thread), MOST_LINKS):
        if product := product_named_at(link):
            return product
    return None


def _links_of_shop(threads: QuerySet[OutreachThread], thread: OutreachThread) -> Iterator[str]:
    said = OutreachMessage.objects.filter(
        thread__in=threads, sender=OutreachMessage.Sender.SHOP
    ).exclude(pile=Pile.MACHINE)
    for text in said.order_by("-at", "-pk").values_list("text", flat=True):
        for found in _LINK.findall(newest_words(text)):
            link = found.rstrip(".,;:!?*")
            if chats.is_own_page(thread, link):
                yield link if "://" in link else f"https://{link}"


def _begin(message: OutreachMessage, link: ShopLink) -> None:
    """The last look and the start, together: the shop's links are locked, so its own Make my
    ad comes before all of this or after it."""
    from agents.tasks import hold_one_at_a_time_lock
    from chat.api import NotSent, start_session  # chat.api loads this app.

    thread = message.thread
    try:
        with transaction.atomic():
            shops = chats.Shops()
            threads = _of_shop(thread, shops)
            links = ShopLink.objects.select_for_update().filter(
                Q(pk=link.pk) | Q(thread__in=threads)
            )
            link = next(one for one in links.order_by("pk") if one.pk == link.pk)
            message.refresh_from_db()
            if message.ad_due_since is None:
                return
            if why := _turned_down(message, threads, shops):
                _let_go(message, why)
                return
            if _waits(message, threads):
                return  # The shop wrote while its page was read.
            # Whatever comes of it, it answers the shop's other replies too.
            due().filter(thread__in=threads).update(ad_due_since=None)
            if not link.product_page:
                Draft.objects.get_or_create(
                    thread=thread, kind=Draft.Kind.NO_PAGE, state=Draft.State.WAITING
                )
                return
            maker = _maker(OutreachSettings.current())
            assert maker is not None
            hold_one_at_a_time_lock()
            session = start_session(
                maker,
                f"{link.product_page}\n\n{ASK}",
                name=str(link.shop_name)[:200],
                folder=_todays_folder(maker),
            )
            chats.pick_shop(session, thread)
            AutomaticAd.objects.create(
                thread=thread, shop_email=thread.shop_email.lower(), session=session
            )
    except NotSent as refused:
        logger.warning("The ad for outreach message %s waits: %s", message.pk, refused)


def _todays_folder(maker: User) -> Folder:
    name = f"{silence.day(timezone.now())} ads"
    found = Folder.objects.filter(owner=maker, parent=None, name__iexact=name).first()
    return found or Folder.objects.create(owner=maker, name=name)


def _let_go(message: OutreachMessage, why: str) -> None:
    logger.info("No ad by itself for outreach message %s: %s", message.pk, why)
    due().filter(pk=message.pk).update(ad_due_since=None)


# --- Making it ---


def unfinished() -> QuerySet[AutomaticAd]:
    return AutomaticAd.objects.filter(finished_at=None)


def look_after(ad_id: int) -> None:
    """Answer what the ad's chat asks, note when it needs a person, and set it Ready to send
    once its ad is finished. Call it from one worker at a time for each ad."""
    from agents import pause
    from agents.tasks import working_chats

    ad = unfinished().select_related("session").filter(pk=ad_id).first()
    if ad is None:
        return
    session = ad.session
    if session is None or session.deleted_at is not None:
        ad.finished_at = timezone.now()
        ad.save(update_fields=["finished_at"])
        return
    working = working_chats(Session.objects.filter(pk=session.pk)).exists()
    if not working and _is_finished(session):
        _finish(ad, session)
        return
    if ad.cost_paused_at is None and _cost(session) > MOST_COST:
        # Once: staff who go on with it are not paused again.
        with transaction.atomic():
            ad.cost_paused_at = timezone.now()
            ad.save(update_fields=["cost_paused_at"])
            pause.pause(session)
        session.refresh_from_db()
    needs = _needs(ad, session, working=working)
    if needs != ad.needs:
        ad.needs = needs
        ad.save(update_fields=["needs"])
    if session.paused_at is None and ad.taken_over_at is None:
        _answer(ad, session)


def _is_finished(session: Session) -> bool:
    ads = Job.objects.filter(session=session, dropped_at=None)
    unmade = ads.exclude(produced__kind=ProducedItem.Kind.FINISHED_AD)
    return ads.exists() and not unmade.exists()


def _finish(ad: AutomaticAd, session: Session) -> None:
    from chat.notes import mark_ready

    with transaction.atomic():
        ad.finished_at, ad.needs = timezone.now(), ""
        ad.save(update_fields=["finished_at", "needs"])
        mark_ready(session)


def _cost(session: Session) -> Decimal:
    calls = ModelCall.objects.filter(session=session)
    return calls.aggregate(cost=Sum("cost_usd"))["cost"] or Decimal(0)


def _needs(ad: AutomaticAd, session: Session, *, working: bool) -> str:
    """Why this ad needs a person, in words for its row on To send, or ""."""
    if session.paused_at is not None:
        if ad.cost_paused_at is not None:
            return f"It has cost more than ${MOST_COST}, so AdForge paused it."
        return "Its chat is paused."
    if not working:
        if _is_stopped(session):
            return "Its chat stopped."
        if asks := owner_waiting.wants_more_than_words(session):
            return f"It asks for {asks}."
        if _agent_waits(session):
            if ad.taken_over_at is not None:
                return "It waits for your answer."
            if ad.questions_answered >= MOST_QUESTIONS:
                return f"It still asks after {MOST_QUESTIONS} answers."
            if ad.cards_answered >= MOST_CARDS and _open_card(session):
                return f"It asks for a new pick again, after {MOST_CARDS} of them."
    if timezone.now() > ad.started_at + MADE_WITHIN:
        return "It isn't finished after 2 hours."
    return ""


def _is_stopped(session: Session) -> bool:
    return bool(stuck_alerts.open_stops(session, timezone.now()))


def _open_card(session: Session) -> PlanCard | None:
    cards = PlanCard.objects.filter(session=session, answered_at=None, replaced_at=None)
    return cards.order_by("-pk").first()


def _last_said(session: Session) -> Message | None:
    talk = session.messages.filter(role__in=[Message.Role.USER, Message.Role.AGENT])
    return talk.order_by("-seq").first()


def _agent_waits(session: Session) -> bool:
    last = _last_said(session)
    spoke_last = last is not None and last.role == Message.Role.AGENT
    return spoke_last and owner_waiting.is_waiting(session)


def _is_still_ours(ad: AutomaticAd, session: Session) -> bool:
    """Whether AdForge may answer now. Call it in the transaction that answers: staff who write
    or press Pause at this moment were here before it and are found, or come after it."""
    now = AutomaticAd.objects.select_for_update(of=("self",)).get(pk=ad.pk)
    session.refresh_from_db()
    return now.taken_over_at is None and session.paused_at is None


def _answer(ad: AutomaticAd, session: Session) -> None:
    """Answer the chat as Julian would who trusts the agent: its own pick, every time."""
    from agents import plan_card
    from chat.api import NotSent, answer_with_the_picks, say

    owner = session.owner
    if owner is None:
        return
    try:
        if card := _open_card(session):
            if ad.cards_answered >= MOST_CARDS:
                return
            plan_card.prepare_for_answer(session)
            with transaction.atomic():
                if _is_still_ours(ad, session):
                    answer_with_the_picks(session, owner, card)
                    ad.cards_answered += 1
                    ad.save(update_fields=["cards_answered"])
            return
        if ad.questions_answered >= MOST_QUESTIONS or not _agent_waits(session):
            return
        if owner_waiting.wants_more_than_words(session) or _is_stopped(session):
            return
        with transaction.atomic():
            if not _is_still_ours(ad, session):
                return
            last = _last_said(session)
            if last is None or last.role != Message.Role.AGENT:
                return
            since = max(at for at in (last.created_at, session.producer_idle_since) if at)
            if timezone.now() < since + ANSWERS_AFTER:
                return
            say(session, owner, OWN_PICK)
            ad.questions_answered += 1
            ad.save(update_fields=["questions_answered"])
    except NotSent as refused:
        logger.warning("Automatic ad %s was not answered: %s", ad.pk, refused)
