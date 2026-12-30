"""The moments when the one agent gets advice, and how long it stays in view."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from django.db.models import Q, QuerySet

from chat.models import Attachment, Message, Session
from gateway.types import Happened, StepFinished, ToolUse
from jobs import ad_words, end_card_example
from jobs.models import PlanCard, ProducedItem, Scene
from jobs.picture_rules import (
    BEFORE_IDEAS,
    CLOTHES_BEFORE_IDEAS,
    DEC29_CLOTHES_BEFORE_IDEAS,
    OLD_BEFORE_IDEAS_ALL,
    split_picture_answer,
)

from . import one_agent_note, plan_card, playbooks, try_on
from .loop import NO_WHY
from .models import ProducerSummary, SystemNote, ToolCall
from .plan_words import planned_lines

PAGE_TOOLS = frozenset(("read_page", "use_photos", "see_page"))
PLAN_TOOLS = frozenset(("write_plan", "edit_scene", "add_scene", "remove_scene"))
SCENE_END_TOOLS = frozenset(("keep_clip", "give_up", "reuse_clip", "use_owner_footage"))
TIP_TOOLS = PAGE_TOOLS | PLAN_TOOLS | SCENE_END_TOOLS | {"show_plan_card", "change_ideas"}
_ADVICE_HEADING = "\n\nAdvice for the step starting now\n\n"
EARLY_SCENE_ADVICE: tuple[playbooks.Playbook, ...] = ("product-shot", "setting-the-scene")

SCENE_KINDS: tuple[playbooks.Playbook, ...] = ("people", "talking-scene")
PAGE: tuple[playbooks.Playbook, ...] = (
    "planning",
    "starting-guide",
    "ad-types",
    "choosing-the-person",
    *EARLY_SCENE_ADVICE,
    *SCENE_KINDS,
    # Last, so it is the advice nearest the ideas.
    "story",
)
PLANNED: tuple[playbooks.Playbook, ...] = ("checking",)
EDITING: tuple[playbooks.Playbook, ...] = ("edit", "sound")
_RESTORABLE = frozenset((*EARLY_SCENE_ADVICE, *SCENE_KINDS, *EDITING))


def _card_ideas(card: PlanCard | None) -> list[dict[str, Any]]:
    if card is None:
        return []
    ideas: list[dict[str, Any]] = next(
        (question["choices"] for question in card.card["questions"] if question["key"] == "plan"),
        [],
    )
    return ideas


def _ideas_tips(ideas: list[dict[str, Any]]) -> tuple[playbooks.Playbook, ...]:
    names: list[playbooks.Playbook] = []
    if any(plan_card.face_kind(idea) not in (None, "no_one") for idea in ideas):
        names.append("people")
    if any(idea.get("spoken_lines", 0) > 0 for idea in ideas):
        names.append("talking-scene")
    return tuple(names)


def _plan_tips(scenes: list[Scene]) -> list[playbooks.Playbook]:
    filmed = [scene for scene in scenes if scene.kind != Scene.Kind.TEXT]
    people = [scene for scene in filmed if one_agent_note.shows_person(scene)]
    names: list[playbooks.Playbook] = []
    if people:
        names.append("people")
    if any(scene.line for scene in filmed):
        names.append("talking-scene")
    return names


def _at_this_step(call: ToolCall) -> tuple[playbooks.Playbook, ...]:
    if call.tool in PAGE_TOOLS:
        from .page_for_producer import PAGE_HEADING

        return PAGE if f"\n\n{PAGE_HEADING}" in call.result else ()
    if call.tool in ("show_plan_card", "change_ideas"):
        card = PlanCard.objects.filter(tool_call=call).first()
        return (*_ideas_tips(_card_ideas(card)), "sound")
    if call.job is None:
        return ()
    scenes = list(call.job.scenes.order_by("number"))
    ready = bool(scenes) and all(one_agent_note.scene_settled(scene) for scene in scenes)
    if call.tool in PLAN_TOOLS:
        starting = PLANNED if call.tool == "write_plan" else ()
        return (*starting, *_plan_tips(scenes), *(EDITING if ready else ()))
    return EDITING if call.tool in SCENE_END_TOOLS and ready else ()


def append_to(call: ToolCall) -> str:
    """Add the as-yet unseen advice to this answer before its finished row is committed.

    The caller holds the session row lock, so two completions cannot hand out the same file.
    Return any final guidance that goes after all other text on the answer.
    """
    # The plan committed its people guidance with the new scenes. Move that saved block
    # after the advice and any loop details, even when another worker finishes this call.
    closing = ""
    if call.tool in PLAN_TOOLS:
        call.result, closing = split_picture_answer(call.result)
    wanted = _at_this_step(call)
    if not wanted:
        return closing
    already = _in_view(call.session)
    first_page = wanted == PAGE and not _gave_page_advice(call.session)
    if first_page:
        # Old summaries could restore planning tips before the first full page was given.
        already.discard("planning")
    fresh = [name for name in wanted if name not in already]
    if (
        "edit" in wanted
        and call.job is not None
        # An ad whose words page was written before the app placed its card was told then.
        and ad_words.card_by_app(call.job)
        and not call.job.tool_calls.filter(
            tool__in=TIP_TOOLS,
            finished_at__isnull=False,
            result__contains=end_card_example.CARD_HEADING,
        ).exists()
    ):
        card = end_card_example.app_card(call.job)
        call.result += f"\n\n{end_card_example.told(card, call.job.end_card_changes)}"
        # write_plan may have saved the detail on a different instance of this ad.
        call.job.refresh_from_db(fields=["chosen_plan"])
        if lines := planned_lines(call.job):
            call.result += f"\n\n{lines}"
    if fresh:
        call.result += _ADVICE_HEADING + "\n\n".join(playbooks.read(name) for name in fresh)
        call.tip_files = fresh
    return _before_ideas(call.session) if first_page else closing


def _before_ideas(session: Session) -> str:
    """The note before the ideas, with the clothes ad when the page sells clothes a person wears."""
    if not try_on.sells_clothes(session):
        return BEFORE_IDEAS
    # A summary took the note away after the card was made: the card's idea keeps its own words.
    if try_on.holds_older_clothes_ad(_card_ideas(session.plan_cards.last())):
        return DEC29_CLOTHES_BEFORE_IDEAS
    return CLOTHES_BEFORE_IDEAS


def _gave_page_advice(session: Session) -> bool:
    return (
        session.tool_calls.filter(tool__in=PAGE_TOOLS, finished_at__isnull=False)
        .exclude(tip_files=[])
        .exists()
    )


def has_early_scene_advice(call: ToolCall) -> bool:
    return any(name in EARLY_SCENE_ADVICE for name in call.tip_files)


def has_restorable_advice(call: ToolCall) -> bool:
    return not _RESTORABLE.isdisjoint(call.tip_files)


def _saved_advice(call: ToolCall, names: frozenset[playbooks.Playbook]) -> str:
    """Keep only the original files that the current ad work needs in a folded answer."""
    result, _ = split_picture_answer(call.result)
    _, separator, appendix = result.removesuffix(f"\n{NO_WHY}").rpartition(_ADVICE_HEADING)
    if not separator:
        return ""
    books = [piece.strip() for piece in re.split(r"(?m)(?=^# )", appendix) if piece.strip()]
    if len(books) != len(call.tip_files):
        return ""
    return "\n\n".join(
        book for name, book in zip(call.tip_files, books, strict=True) if name in names
    )


@dataclass(frozen=True)
class TipStep:
    """The parts of ad work that determine which advice applies now."""

    planning: bool
    making_scenes: bool
    scene_advice: frozenset[playbooks.Playbook]
    ads_to_show: bool
    product_shots: bool

    def restore(self, call: ToolCall) -> str:
        """Recover applicable advice from an older call already saved with a fold."""
        names = self.scene_advice
        if self.planning or self.making_scenes:
            names = names.union(EARLY_SCENE_ADVICE, ("sound",))
        if self.ads_to_show:
            names = names.union(EDITING)
        return "" if names.isdisjoint(call.tip_files) else _saved_advice(call, names)


def pages_after_summary(step: TipStep) -> list[playbooks.Playbook]:
    """Pick the full pages the Producer needs to carry on at the current step."""
    pages: list[playbooks.Playbook] = []
    if step.planning:
        pages.extend(PAGE)
    if step.planning or step.making_scenes:
        pages.extend((*EARLY_SCENE_ADVICE, "sound"))
    if step.making_scenes:
        pages.extend(PLANNED)
    pages.extend(sorted(step.scene_advice))
    if step.ads_to_show:
        pages.extend(EDITING)
    return list(dict.fromkeys(pages))


def for_summary(
    session: Session, kept: Sequence[Happened]
) -> tuple[list[playbooks.Playbook], list[playbooks.Playbook], str]:
    """Pick missing advice, remembering the pages in older notes that stay in view."""
    retained_notes = {
        int(item.source_id.removeprefix("note:")): item.text
        for item in kept
        if isinstance(item, StepFinished) and item.source_id and item.source_id.startswith("note:")
    }
    recovery_texts = [
        retained_notes[pk]
        for pk in session.system_notes.filter(
            kind=SystemNote.Kind.SUMMARY_RECOVERY, pk__in=retained_notes
        ).values_list("pk", flat=True)
    ]
    recovery_pages = [
        page
        for page in playbooks.names()
        if any(playbooks.read(page) in text for text in recovery_texts)
    ]
    step = current_step(session)
    wanted = pages_after_summary(step)
    restoring_page = step.planning and _gave_page_advice(session)
    if step.planning and not restoring_page:
        wanted = [page for page in wanted if page not in PAGE]
    if not wanted:
        return [], recovery_pages, ""
    tool_texts = [item.result for item in kept if isinstance(item, ToolUse)]
    already = _pages_in(tool_texts, wanted)
    pages = [page for page in wanted if page not in already and page not in recovery_pages]
    final_guidance = ""
    if restoring_page and not any(
        closing in words
        for words in (*tool_texts, *recovery_texts)
        for closing in (BEFORE_IDEAS, *OLD_BEFORE_IDEAS_ALL)
    ):
        final_guidance = _before_ideas(session)
    return pages, recovery_pages, final_guidance


def _in_view(session: Session) -> set[str]:
    calls = session.tool_calls.all()
    latest = (
        session.producer_summaries.filter(outcome=ProducerSummary.Outcome.SAVED)
        .order_by("saved_at", "pk")
        .last()
    )
    if latest is None:
        return _tips_in(calls)
    if (pk := latest.cut_source.get("tool")) is not None:
        cut = calls.get(pk=pk)
        calls = calls.filter(
            Q(created_at__gt=cut.created_at) | Q(created_at=cut.created_at, pk__gte=pk)
        )
    else:
        first_message = session.messages.get(pk=latest.cut_source["message"])
        calls = calls.filter(created_at__gte=first_message.created_at)
    full = calls.filter(fold_line="")
    visible = set(latest.tip_files) | _tips_in(full)
    legacy_reads = full.filter(
        tool="read_earlier_call", tip_files=[], result__contains=_ADVICE_HEADING
    )
    visible |= _pages_in(legacy_reads.values_list("result", flat=True), playbooks.names())
    folded = set(calls.exclude(fold_line="").exclude(tip_files=[]).values_list("pk", flat=True))
    if folded:
        # Older chats can still have folded results, of which only part of the advice is sent.
        from .loop import _conversation
        from .producer import PRODUCER

        history, _, _, _ = _conversation(PRODUCER, session)
        sources = {f"tool:{pk}" for pk in folded}
        visible |= _pages_in(
            (
                item.result
                for item in history
                if isinstance(item, ToolUse) and item.source_id in sources
            ),
            playbooks.names(),
        )
    return visible


def _pages_in(texts: Iterable[str], pages: Sequence[playbooks.Playbook]) -> set[playbooks.Playbook]:
    remaining = set(pages)
    for text in texts:
        remaining.difference_update(
            page for page in tuple(remaining) if playbooks.read(page) in text
        )
        if not remaining:
            break
    return set(pages) - remaining


def _tips_in(calls: QuerySet[ToolCall]) -> set[str]:
    return {
        name
        for files in calls.exclude(tip_files=[]).values_list("tip_files", flat=True)
        for name in files
    }


def current_step(session: Session) -> TipStep:
    from .plan_card import open_card

    jobs = session.jobs.all()
    started = jobs.filter(~Q(idea="") | Q(scenes__removed_at__isnull=True, scenes__isnull=False))
    planning = not started.exists()
    scenes = list(Scene.objects.filter(job__session=session))
    filmed = [scene for scene in scenes if scene.kind != Scene.Kind.TEXT]
    making = any(not one_agent_note.scene_settled(scene) for scene in filmed)
    if planning or making:
        scene_advice = frozenset(SCENE_KINDS)
    else:
        selected = (
            jobs.filter(idea="", chosen_plan__isnull=False)
            .exclude(id__in={scene.job_id for scene in scenes})
            .values_list("chosen_plan__idea", flat=True)
        )
        ideas = [*_card_ideas(open_card(session)), *(idea for idea in selected if idea)]
        scene_advice = frozenset(_ideas_tips(ideas))
    product_shots = any(one_agent_note.shows_product_only(scene) for scene in filmed)
    ads = dict(
        ProducedItem.objects.filter(
            job__session=session, kind=ProducedItem.Kind.FINISHED_AD
        ).values_list("file", "job_id")
    )
    shown_ads = {
        ads[file]
        for file in Attachment.objects.filter(
            message__session=session, message__role=Message.Role.AGENT, file__in=ads
        ).values_list("file", flat=True)
    }
    ads_to_show = any(scene.job_id not in shown_ads for scene in scenes)
    return TipStep(
        planning=planning,
        making_scenes=making,
        scene_advice=scene_advice,
        ads_to_show=ads_to_show,
        product_shots=product_shots,
    )
