"""Facts that change with no tool call of the Producer's, told once and again when they change
(#1423, spec #1419).

Before a Producer turn, each fact's text is worked out from the database. When the
conversation, as it will be shown, does not hold that text as the fact's latest telling, a
system note with it is added at the end. A note stays where it was added (ADR 0026): a changed
fact is a new note that says it replaces the earlier one. A fact whose telling a summary cut
away is told again by the same check. A tool answer or another note that holds the fact's
exact text after its last note counts as its telling: the Product card in the correction's
answer, the dropped ads in drop_ad's and bring_back_ad's answers, the page's short facts in
the page read's answer.

Left out, told elsewhere at the moment it changes: the hold (the shop owner's Pause note,
`loop._note_the_hold`'s on-hold line, and the resume answer).

A chat picture whose number no text in the conversation gives (posted by a tool that does not
hand it over, or arrived before #1424) is named once with its number. A chat begun while the
Producer was given the status note (removed by #1426) is told once, on its first turn without
it, each ad's scene state (`tell_the_ads_once_after_the_status_note`)."""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

from chat.models import Message, Session
from gateway.models import ModelCall
from gateway.types import Happened, Said, StepFinished, ToolUse
from jobs import ad_words, library_items, product_card, product_look, product_options, tiny_product
from jobs.models import Job, Product

from . import beat_note, dropped_ads, free_ads
from .models import SystemNote

# How a changed fact begins, so the Producer reads the earlier note as replaced.
REPLACES = "This replaces what you were told of it before:"

# How the changed pictures of the on-screen list begin, when only they are told.
SCREEN_CHANGED = (
    "Library pictures on screen, changed since the list you were given (picture-N is library "
    "item N; every other picture stays as that list said):"
)

IDEAS_SIZE_FACT = (
    "No real size was found for this product on the page, in the listing or in the photos. "
    "The app's guess is about {size} at its longest, rough. When you write a new Ideas card, "
    "ask the owner one size question with the guess as your pick. Leave the question out for "
    "a soft product that takes its size from the body wearing it, such as clothing."
)
IDEAS_SIZE_KNOWN = (
    "The owner gave the product's size. The Ideas card no longer needs a size question."
)


@dataclass(frozen=True)
class Fact:
    key: str
    # What there is to tell now; "" when nothing.
    text: str
    # Told once when a fact the Producer was told has nothing to say any more.
    gone: str
    # For the on-screen list: each picture's state and the logo, to tell only what changed.
    screen: dict[str, Any] | None = field(default=None)
    # Words that begin any telling of it, in a tool answer too: an earlier telling with other
    # words is replaced, not repeated bare.
    marker: str = ""


def tell_changes(session: Session, conversation: Sequence[Happened], read_up_to: int) -> bool:
    """Add a note for each fact the Producer's conversation, as it will be shown, does not
    hold as it is now. Says whether a note was added."""
    from .producer_summary import with_summaries

    shown = with_summaries(session, conversation)
    notes = {
        f"note:{note.pk}": note
        for note in session.system_notes.filter(kind=SystemNote.Kind.CHANGING_FACT)
    }
    added = False
    for fact in facts_now(session, read_up_to):
        if (note := _note_for(fact, shown, notes)) is not None:
            SystemNote.objects.create(
                session=session, kind=SystemNote.Kind.CHANGING_FACT, text=note[0], fact=note[1]
            )
            added = True
    added = beat_note.tell(session, shown) or added
    added = _tell_more_ads(session, shown) or added
    added = _tell_unsaid_chat_pictures(session, shown, read_up_to) or added
    return tell_the_ads_once_after_the_status_note(session, read_up_to, notes.values()) or added


# The saved fact of the note telling a risen count of the ads this chat can start (#1607).
ADS_LEFT = "ads_left"


def _tell_more_ads(session: Session, shown: Sequence[Happened]) -> bool:
    """Add a note when staff changed the account's free ads since the conversation last told
    the count, up or down, or it can now start more ads in this chat than last told (a card was
    saved or paid). A count never told gets no note. Says whether one was added."""
    told = (_text(item) for item in shown if not isinstance(item, Said))
    if not (now := free_ads.now_line(session, told)):
        return False
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.CHANGING_FACT,
        text=f"{REPLACES}\n{now}",
        fact={"key": ADS_LEFT, "told": now},
    )
    return True


# The saved fact of the note naming chat pictures no text in the conversation numbers.
CHAT_PICTURES = "chat_pictures"


def _tell_unsaid_chat_pictures(
    session: Session, shown: Sequence[Happened], read_up_to: int
) -> bool:
    """Add a note naming each chat picture whose number no text in the conversation gives:
    one posted by a tool that does not hand it to the Producer, such as a portrait, a place or
    a drawn owner part, or one that arrived before pictures said their numbers (#1424). Its
    number is what make_picture takes. Says whether a note was added."""
    from .snapshot import unsaid_chat_pictures

    if not (text := unsaid_chat_pictures(session, read_up_to, said=chat_pictures_said(shown))):
        return False
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.CHANGING_FACT,
        text=text,
        fact={"key": CHAT_PICTURES, "told": text},
    )
    return True


# The saved fact of the note a chat begun with the status note is given once (#1426).
STATUS_NOTE_GONE = "status_note_gone"

_CHAT_PICTURES = re.compile(r"chat pictures? (\d+(?:(?:, | and )\d+)*)", re.IGNORECASE)


def tell_the_ads_once_after_the_status_note(
    session: Session, read_up_to: int, notes: Collection[SystemNote]
) -> bool:
    """On the first turn without the status note of a chat whose last turn was given one, add
    a note, once, with each ad's scene state, which only the status note said there when its
    answers came before #1422. Says whether one was added."""
    from .snapshot import ads_once_after_the_status_note

    if any((note.fact or {}).get("key") == STATUS_NOTE_GONE for note in notes):
        return False
    last = (
        ModelCall.objects.filter(
            session=session, purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED
        )
        .order_by("-id")
        .values_list("pk", flat=True)
        .first()
    )
    # Only whether it had one: the handoff holds the whole conversation.
    if last is None or not ModelCall.objects.filter(pk=last, handoff__has_key="snapshot").exists():
        return False
    # Asked again only until a turn without the status note succeeds.
    if not (text := ads_once_after_the_status_note(session, read_up_to)):
        return False
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.CHANGING_FACT,
        text=text,
        fact={"key": STATUS_NOTE_GONE, "told": text},
    )
    return True


def chat_pictures_said(conversation: Sequence[Happened]) -> set[int]:
    """The chat picture numbers some text in `conversation` gives, other than the Producer's
    own words: an owner message's files note, a tool answer, a step note or a picture's
    label."""
    said: set[int] = set()
    for item in conversation:
        if isinstance(item, Said) and item.by == "agent":
            continue
        texts = [_text(item), *(picture.label for picture in item.pictures)]
        for text in texts:
            for found in _CHAT_PICTURES.finditer(text):
                said.update(int(number) for number in re.findall(r"\d+", found.group(1)))
    return said


def _note_for(
    fact: Fact, shown: Sequence[Happened], notes: dict[str, SystemNote]
) -> tuple[str, dict[str, Any]] | None:
    """The note's text and saved fact, or None when the conversation holds the fact as it is."""
    last, at = None, -1
    for index, item in enumerate(shown):
        note = notes.get(item.source_id or "")
        if note is not None and (note.fact or {}).get("key") == fact.key:
            last, at = note, index
    told = (last.fact or {}).get("told") if last is not None else None
    since = [_text(item) for item in shown[at + 1 :] if (item.source_id or "") not in notes]
    if not fact.text:
        if not fact.gone or not told or any(fact.gone in text for text in since):
            return None
        return fact.gone, {"key": fact.key, "told": ""}
    if told == fact.text or any(fact.text in text for text in since):
        return None
    saved: dict[str, Any] = {"key": fact.key, "told": fact.text}
    if fact.screen is not None:
        saved |= fact.screen
    if last is None:
        told_before = bool(fact.marker) and any(fact.marker in text for text in since)
        return (f"{REPLACES}\n{fact.text}" if told_before else fact.text), saved
    if fact.screen is not None and told and "pictures" in (last.fact or {}):
        changed = _screen_changes(last.fact or {}, fact.screen)
        if changed and len(changed) < len(fact.text):
            return changed, saved
    return f"{REPLACES}\n{fact.text}", saved


def _text(item: Happened) -> str:
    if isinstance(item, ToolUse):
        return item.result
    if isinstance(item, Said | StepFinished):
        return item.text
    return ""


def facts_now(session: Session, read_up_to: int) -> list[Fact]:
    """Every fact as it stands now."""
    from .snapshot import ads_waiting_after_filter

    today = timezone.localdate()
    jobs = list(session.jobs.select_related("product").order_by("number"))
    product = jobs[0].product if jobs else Product.objects.filter(session=session).first()
    found = [Fact("date", f"Today: {today.isoformat()}.", "")]
    if product is not None:
        found += _product_facts(product)
    waiting = ads_waiting_after_filter(session, jobs, read_up_to)
    for job in jobs:
        found += _ad_facts(job, waits=job.number in waiting)
    found += [
        Fact(
            "dropped",
            dropped_ads.dropped_line(session),
            dropped_ads.NONE_DROPPED,
            marker=dropped_ads.DROPPED_AT,
        ),
        GIFT_NOTE_GONE,
    ]
    if product is not None:
        found.append(_ideas_size_fact(product, session, read_up_to))
    return found


# Chats told the old gift-idea note (Nov 1 to Dec 24) hear once that it no longer applies
# (Julian, Dec 20 2026: the app stops pushing gift ideas). Chats never told it hear nothing.
GIFT_NOTE_GONE = Fact(
    "gift_season", "", "The gift-idea note you were given earlier no longer applies."
)


def _ideas_size_fact(product: Product, session: Session, read_up_to: int) -> Fact:
    text = _ideas_size(product)
    if text and (
        session.messages.filter(role=Message.Role.USER, seq__lte=read_up_to)
        .order_by("-seq")
        .values_list("answers_plan_card_id", flat=True)
        .first()
        is not None
    ):
        # An approval starts a plan. A size that arrived after this card belongs on a later card.
        text = ""
    gone = IDEAS_SIZE_KNOWN if product.longest_side_from == tiny_product.FROM_OWNER else ""
    return Fact("ideas_size", text, gone)


def _ideas_size(product: Product) -> str:
    """Give the card's suggested size from a completed read without waiting for one."""
    if product.longest_side_status == product_look.SIZE_PENDING:
        return ""
    if product.longest_side_from == tiny_product.FROM_OWNER:
        return ""
    mm = product.longest_side_mm
    if mm is not None and product.longest_side_from != tiny_product.FROM_BESIDE:
        return ""
    if mm is None:
        mm = product.longest_side_guess_mm
    if mm is None:
        return ""
    if mm >= 1000:
        size = f"{mm / 1000:g} m"
    elif mm >= 100:
        size = f"{mm / 10:g} cm"
    else:
        size = f"{mm:g} mm"
    return IDEAS_SIZE_FACT.format(size=size)


def _product_facts(product: Product) -> list[Fact]:
    from .page_for_producer import page_facts

    pictures, logo = ad_words.screen_states(product)
    return [
        Fact(
            "page_facts",
            "\n".join(page_facts(product)) if product.page_text else "",
            "",
            marker="Stock:\n",
        ),
        Fact(
            "product_card",
            product_card.for_producer(product, with_look=False),
            "There is no Product card now.",
            marker="Product card:\n",
        ),
        # The card's Look line is told on its own: it is written in the background and can
        # arrive after the card was first told, as a new fact at the end.
        Fact(
            "product_look",
            product_card.look_for_producer(product),
            "There is no look line now.",
            marker=product_card.LOOK_LINE.split("{", 1)[0],
        ),
        Fact(
            "photo_options",
            product_options.in_the_photos(product),
            "For an Ideas card, the photos no longer show a single page option apart.",
        ),
        Fact(
            "screen_pictures",
            ad_words.screen_pictures(product),
            "No library picture is left to show on screen.",
            screen={
                "pictures": {each.name: [each.state, each.reason] for each in pictures},
                "logo": logo,
            },
        ),
    ]


def _ad_facts(job: Job, *, waits: bool) -> list[Fact]:
    line = library_items.ad_library_line(job)
    return [
        Fact(
            f"ad_library:{job.number}",
            f"Ad {job.number}: {line}" if line else "",
            f"Ad {job.number}: its option leaves no library picture out now.",
        ),
        Fact(
            f"waits_after_filter:{job.number}",
            f"Ad {job.number} waits for the owner after a safety-filter stop." if waits else "",
            f"Ad {job.number} no longer waits: the owner wrote since the safety-filter stop.",
        ),
    ]


def _screen_changes(before: dict[str, Any], now: dict[str, Any]) -> str:
    """The pictures whose on-screen state changed since `before`, grouped by state."""
    old: dict[str, list[str]] = before.get("pictures") or {}
    new: dict[str, list[str]] = now["pictures"]
    by_state: dict[str, list[str]] = {}
    for name, (state, reason) in new.items():
        if old.get(name) != [state, reason]:
            named = ad_words.ScreenPicture(name, state, reason).named
            by_state.setdefault(state, []).append(named)
    parts = [
        f"{state[:1].upper()}{state[1:]}: {', '.join(names)}."
        for state in (ad_words.MAY_BE_SHOWN, ad_words.FAILED, ad_words.NOT_CHECKED)
        if (names := by_state.get(state))
    ]
    if gone := [name for name in old if name not in new]:
        parts.append(f"No longer in the library: {', '.join(gone)}.")
    if before.get("logo") != now["logo"]:
        parts.append(f"Shop logo: {now['logo']}." if now["logo"] else "No shop logo now.")
    return " ".join([SCREEN_CHANGED, *parts]) if parts else ""
