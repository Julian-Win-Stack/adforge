"""The moments when the one agent gets advice, and how long it stays in view."""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db.models import Q

from chat.models import Attachment, Message, Session
from jobs.end_card_example import EXAMPLE_HEADING, working_card
from jobs.models import PlanCard, ProducedItem, Scene

from . import one_agent_note, plan_card, playbooks
from .loop import NO_WHY
from .models import ToolCall
from .plan_words import planned_lines

PAGE_TOOLS = frozenset(("read_page", "use_photos", "see_page"))
PLAN_TOOLS = frozenset(("write_plan", "edit_scene", "add_scene", "remove_scene"))
SCENE_END_TOOLS = frozenset(("keep_clip", "give_up", "reuse_clip"))
TIP_TOOLS = PAGE_TOOLS | PLAN_TOOLS | SCENE_END_TOOLS | {"show_plan_card"}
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
    if call.tool == "show_plan_card":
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


def append_to(call: ToolCall) -> None:
    """Add the as-yet unseen advice to this answer before its finished row is committed.

    The caller holds the session row lock, so two completions cannot hand out the same file.
    """
    wanted = _at_this_step(call)
    if not wanted:
        return
    given = call.session.tool_calls.exclude(tip_files=[])
    noted: list[str] = []
    from django.conf import settings

    if settings.KEEP_EVERYTHING:
        # Prototype: after a summary, the "already given" list starts fresh at the cut,
        # with the pages the app's note gave.
        from gateway import keep_render

        saved = keep_render.state(str(call.session_id))
        if saved.get("tips_fresh_from"):
            given = given.filter(created_at__gte=saved["tips_fresh_from"])
            noted = list(saved.get("tips_given", []))
    already = {name for files in given.values_list("tip_files", flat=True) for name in files} | set(
        noted
    )
    fresh = [name for name in wanted if name not in already]
    if (
        "edit" in wanted
        and call.job is not None
        and not call.job.tool_calls.filter(
            tool__in=TIP_TOOLS, finished_at__isnull=False, result__contains=EXAMPLE_HEADING
        ).exists()
    ):
        call.result += (
            f"\n\n{EXAMPLE_HEADING}. Change it freely or discard it. "
            "It is drawn only if you put it in the words page.\n\n"
            f"```html\n{working_card(call.job)}\n```"
        )
        # write_plan may have saved the detail on a different instance of this ad.
        call.job.refresh_from_db(fields=["chosen_plan"])
        if lines := planned_lines(call.job):
            call.result += f"\n\n{lines}"
    if fresh:
        call.result += _ADVICE_HEADING + "\n\n".join(playbooks.read(name) for name in fresh)
        call.tip_files = fresh


def has_early_scene_advice(call: ToolCall) -> bool:
    return any(name in EARLY_SCENE_ADVICE for name in call.tip_files)


def has_advice_or_example(call: ToolCall) -> bool:
    return bool(call.tip_files) or EXAMPLE_HEADING in call.result


def has_restorable_advice(call: ToolCall) -> bool:
    return not _RESTORABLE.isdisjoint(call.tip_files)


def _saved_advice(call: ToolCall, names: frozenset[playbooks.Playbook]) -> str:
    """Keep only the original files that the current ad work needs in a folded answer."""
    _, separator, appendix = call.result.removesuffix(f"\n{NO_WHY}").rpartition(_ADVICE_HEADING)
    if not separator:
        return ""
    books = [piece.strip() for piece in re.split(r"(?m)(?=^# )", appendix) if piece.strip()]
    if len(books) != len(call.tip_files):
        return ""
    return "\n\n".join(
        book for name, book in zip(call.tip_files, books, strict=True) if name in names
    )


@dataclass(frozen=True)
class FoldProtection:
    """The work whose advice still needs the full answer in the conversation."""

    planning: bool
    making_scenes: bool
    scene_advice: frozenset[playbooks.Playbook]
    ads_to_show: bool
    product_shots: bool
    shown_ads: dict[UUID, datetime]

    def protects(self, call: ToolCall) -> bool:
        files = set(call.tip_files)
        shown = self.shown_ads.get(call.job_id) if call.job_id is not None else None
        has_pending_example = EXAMPLE_HEADING in call.result and (
            shown is None or shown < call.created_at
        )
        return bool(
            (self.planning and files.intersection(PAGE))
            or (self.making_scenes and files.intersection(PLANNED))
            or files.intersection(self.scene_advice)
            or ((self.planning or self.making_scenes) and "sound" in files)
            or (self.ads_to_show and files.intersection(EDITING))
            or has_pending_example
        )

    def restore(self, call: ToolCall) -> str:
        names = self.scene_advice
        if self.planning or self.making_scenes:
            names = names.union(EARLY_SCENE_ADVICE, ("sound",))
        if self.ads_to_show:
            names = names.union(EDITING)
        return "" if names.isdisjoint(call.tip_files) else _saved_advice(call, names)


def fold_protection(session: Session) -> FoldProtection:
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
        ads[file]: at
        for file, at in Attachment.objects.filter(
            message__session=session, message__role=Message.Role.AGENT, file__in=ads
        )
        .order_by("message__created_at")
        .values_list("file", "message__created_at")
    }
    ads_to_show = any(scene.job_id not in shown_ads for scene in scenes)
    return FoldProtection(
        planning=planning,
        making_scenes=making,
        scene_advice=scene_advice,
        ads_to_show=ads_to_show,
        product_shots=product_shots,
        shown_ads=shown_ads,
    )
