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
`loop._note_the_hold`'s on-hold line, and the resume answer)."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

from chat.models import Session
from gateway.types import Happened, Said, StepFinished, ToolUse
from jobs import ad_words, library_items, product_card, product_options
from jobs.models import Job, Product

from . import dropped_ads, gift_season
from .models import SystemNote

# How a changed fact begins, so the Producer reads the earlier note as replaced.
REPLACES = "This replaces what you were told of it before:"

# How the changed pictures of the on-screen list begin, when only they are told.
SCREEN_CHANGED = (
    "Library pictures on screen, changed since the list you were given (picture-N is library "
    "item N; every other picture stays as that list said):"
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
    return added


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
    """Every fact as it stands, worded as the status note words it."""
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
        Fact(
            "gift_season",
            gift_season.note_for(today),
            "The gift season is over: the gift-idea note no longer applies.",
        ),
    ]
    return found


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
            product_card.for_producer(product),
            "There is no Product card now.",
            marker="Product card:\n",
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
