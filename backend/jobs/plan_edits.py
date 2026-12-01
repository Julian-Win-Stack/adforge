"""Edits of the plan (spec #247 point 5): any field of any scene, a scene added, removed or
moved, as the producer decides. Each edit keeps the plan whole by the planner's rules for a
scene (its B-roll labels as its kind needs, an overlay a few words, a different action in
each B-roll scene), puts a changed line or what a scene shows through the planning checks
again (`fact_checked` cleared, as a new plan's lines are), and says which steps it made
stale (jobs.stale). Nothing is made here: the producer makes what it decides to with the
scene tools. Scenes are numbered 1, 2, 3... in the order they play, one scene per number,
and the chat's scene cards follow their scene to its new number."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Self

from django.db import transaction
from django.db.models import Case, PositiveSmallIntegerField, Q, Value, When
from django.db.models.functions import Cast
from django.utils import timezone
from pydantic import Field, ValidationError, field_validator, model_validator

from agents.owner_quotes import checked_owner_lines
from chat.models import Attachment, Message

from . import notices, product_card, stale
from .library import ScenePicture, library_of
from .models import (
    BROLL_FIELDS,
    PLANNED_FOR_THE_ACTION,
    QUALITY_FIELDS,
    AgentFix,
    Job,
    Scene,
    SceneStep,
)
from .notices import post_notice
from .owner_direction import (
    is_owner_line,
    keeps_exact_line,
    remember_line,
    tell_line_change,
    words_to_keep,
)
from .plan_checks import CheckedPlan, check_plan, new_scene, scene_fields, speech_problem
from .plan_form import PlanForm, SavedPerson, ScenePlan
from .plan_rules import WOULD_BREAK, PlanScene, a_scene_change_breaks, newly_broken
from .scene_details import (
    MOST_OVERLAY_CHARACTERS,
    OwnerPart,
    Part,
    ScenePiece,
    ScriptScene,
    overlay_of_a_few_words,
)
from .scene_rules import ACTION_IN_NO_OTHER_SCENE
from .script_words import brand_dropped
from .work import face_kept


class CantEdit(Exception):
    """The edit would break the plan, or what it edits is busy, and nothing was changed.
    Says why, for the producer."""


# What a scene's edit can change, each None to leave as it is. `shows` blank makes the
# person say the line to camera; `usage`, `result` and `overlay` blank are none.
EDITABLE = (
    "kind",
    "kind_why",
    "line",
    "shows",
    "broll_kind",
    "person_shown",
    "usage",
    "result",
    "part",
    "overlay",
    *QUALITY_FIELDS,
)
# What the planning checks check: a change to any of them has the scene checked again.
CHECKED = (
    "kind",
    "kind_why",
    "line",
    "shows",
    "broll_kind",
    "person_shown",
    "usage",
    "result",
    "overlay",
)
# The fields an edit saves.
_SAVED = [
    "kind",
    "kind_why",
    "line",
    "shortened_from",
    "owner_words",
    "shows",
    *BROLL_FIELDS,
    *PLANNED_FOR_THE_ACTION,
    "part",
    "overlay",
    *QUALITY_FIELDS,
    "second_state",
    "status",
    "fact_checked",
    "fact_check_input",
    "fact_problems",
]


@dataclass
class Edited:
    """What an edit did, for the tool's answer: the fields it changed in each scene, what it
    made stale, and anything else code changed to keep the plan whole."""

    changed: dict[int, list[str]] = field(default_factory=dict)
    stale: list[str] = field(default_factory=list)
    to_check: list[int] = field(default_factory=list)
    also: list[str] = field(default_factory=list)


def edit_form_scene(
    job: Job,
    number: int,
    replacement: ScenePlan | None,
    overlay: str | None,
    *,
    line_change_reason: str,
    person: SavedPerson | None,
    voice: str | None,
    through: int | None = None,
) -> Edited:
    """Validate the whole plan with the replacement, then update just that scene."""
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job.pk)
        scenes = list(job.scenes.select_for_update().order_by("number"))
        index = _scene_index(scenes, number)
        scene = scenes[index]
        candidate = [scene_plan(each) for each in scenes]
        if replacement is not None:
            candidate[index] = replacement
        checked = _check_form(job, candidate, person=person, voice=voice, through=through)
        fields = scene_fields(replacement, checked.paths[index]) if replacement is not None else {}
        if overlay is not None:
            fields["overlay"] = " ".join(overlay.split())
        changed = [name for name in fields if getattr(scene, name) != fields[name]]
        filmed = set(changed) - {"overlay"}
        if filmed and scene.steps.filter(status=SceneStep.Status.RUNNING).exists():
            raise CantEdit(
                f"scene {number} is still being made. Pass the agent a note or edit it when done."
            )
        old_line = scene.line
        remember_line(scene, through=through)
        checked_words = words_to_keep(scene, through=through)
        new_line = candidate[index].line or ""
        new_owner_line = new_line != old_line and is_owner_line(scene, new_line, through=through)
        if (
            new_line != old_line
            and scene.owner_words
            and not new_owner_line
            and not line_change_reason.strip()
        ):
            raise CantEdit(
                "keep the owner's exact script, or give line_change_reason naming the "
                "unsupported fact or video-model maximum that requires changing it."
            )
        was_text = scene.kind == Scene.Kind.TEXT
        for name in changed:
            setattr(scene, name, fields[name])
        saved = [*changed, "owner_words"]
        text_only = scene.kind == Scene.Kind.TEXT
        if was_text != text_only:
            scene.status = Scene.Status.FINISHED if text_only else Scene.Status.PLANNED
            scene.fact_check_input = ""
            saved.extend(("status", "fact_check_input"))
        if new_owner_line:
            remember_line(scene, replace=True, through=through)
        if "line" in filmed:
            scene.shortened_from = []
            saved.append("shortened_from")
        if {"shows", "kind", "on_screen", "starts_from", "start_photo"} & filmed:
            scene.scene_pictures = []
            scene.piece = None
            saved.extend(("scene_pictures", "piece"))
        if was_text != text_only or (
            not text_only
            and (filmed - {"seconds", "silent"} or ("overlay" in changed and scene.fact_problems))
        ):
            scene.fact_checked = text_only
            scene.fact_problems = []
            saved.extend(("fact_checked", "fact_problems"))
        scene.save(update_fields=saved)
        _save_form_choices(job, person, voice)
        if "line" in changed and not new_owner_line and line_change_reason.strip():
            tell_line_change(
                scene, old_line, new_line or None, line_change_reason.strip(), checked_words
            )
        edited = Edited(changed={number: changed} if changed else {})
        if changed and not text_only:
            _told(edited, scene)
        return edited


def add_form_scene(
    job: Job,
    at: int,
    new: ScenePlan,
    overlay: str | None,
    *,
    person: SavedPerson | None,
    voice: str | None,
    through: int | None = None,
) -> Edited:
    """Insert a checked scene without replacing or rechecking its neighbours."""
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job.pk)
        scenes = list(job.scenes.select_for_update().order_by("number"))
        if not 1 <= at <= len(scenes) + 1:
            raise CantEdit(f"a new scene goes at 1 to {len(scenes) + 1}, so there is no {at}.")
        candidate = [scene_plan(scene) for scene in scenes]
        candidate.insert(at - 1, new)
        checked = _check_form(job, candidate, person=person, voice=voice, through=through)
        added = new_scene(
            job,
            len(scenes) + 1,
            new,
            checked.paths[at - 1],
            overlay=" ".join((overlay or "").split()),
        )
        remember_line(added, replace=True, through=through)
        added.save()
        _save_form_choices(job, person, voice)
        scenes.insert(at - 1, added)
        renumber(job, scenes)
        return Edited(changed={at: ["added"]}, to_check=[] if added.fact_checked else [at])


def _scene_index(scenes: Sequence[Scene], number: int) -> int:
    for index, scene in enumerate(scenes):
        if scene.number == number:
            return index
    raise CantEdit(f"the ad has no scene {number}: its scenes are 1 to {len(scenes)}.")


def scene_plan(scene: Scene) -> ScenePlan:
    """The checked form for a scene already in the plan."""
    return ScenePlan.model_validate(
        {
            "on_screen": scene.on_screen,
            "starts_from": scene.starts_from,
            "sound": scene.sound,
            "seconds": scene.seconds,
            "shows": scene.shows,
            "saved_person_in_shot": scene.saved_person_in_shot,
            "line": scene.line or None,
            "start_photo": scene.start_photo,
        }
    )


def _check_form(
    job: Job,
    scenes: list[ScenePlan],
    *,
    person: SavedPerson | None = None,
    voice: str | None = None,
    through: int | None = None,
) -> CheckedPlan:
    saved_person = (
        SavedPerson(looks=job.person_looks, gender="man" if job.person_gender == "man" else "woman")
        if job.person_looks and job.person_gender in ("man", "woman")
        else None
    )
    saved_voice = job.person_voice or None
    candidate = PlanForm(
        scenes=scenes,
        person=person
        or (saved_person if any(scene.saved_person_in_shot for scene in scenes) else None),
        voice=voice or (saved_voice if any(scene.sound != "music" for scene in scenes) else None),
        music_mood=job.music_mood,
        product_option=job.product_option or None,
        product_colour=job.product_colour or None,
        product_photos=job.product_photos,
    )
    checked = check_plan(
        candidate,
        library_of(job),
        listed_options=job.product_options,
        owner_option=(job.chosen_plan or {}).get("product_option"),
        exact_owner_lines=(
            checked_owner_lines(
                session, (scene.line for scene in scenes if scene.line), through=through
            )
            if (session := job.session) is not None
            else ()
        ),
    )
    if person is not None and saved_person is not None and saved_person != person:
        checked.problems.append("The ad already has a saved person. Change it with remake_person.")
    if voice and saved_voice and voice.strip() != saved_voice:
        checked.problems.append(
            "The ad already has a voice. Use the voice-change tools to change it."
        )
    if checked.problems:
        raise CantEdit("the plan has problems:\n- " + "\n- ".join(checked.problems))
    return checked


def _save_form_choices(job: Job, person: SavedPerson | None, voice: str | None) -> None:
    changes: list[str] = []
    if person is not None and not job.person_looks:
        job.person_looks, job.person_gender = person.looks, person.gender
        changes.extend(("person_looks", "person_gender"))
    if voice and not job.person_voice:
        job.person_voice = voice.strip()
        changes.append("person_voice")
    if changes:
        job.save(update_fields=changes)


def edit_scene(
    scene: Scene,
    changes: dict[str, Any],
    *,
    owner_asked: bool = False,
    line_change_reason: str = "",
) -> Edited:
    """Change the fields of `scene` named in `changes` (EDITABLE; None leaves a field as it
    is). CantEdit, with nothing changed, when the scene that results breaks the plan, or
    while the fixing agent films the scene again: it changes the scene itself, and would
    overwrite the edit."""
    changes = {key: value for key, value in changes.items() if value is not None}
    with transaction.atomic():
        # The whole plan is locked, as a scene agent's change_scene locks it, so two changes
        # at once can't each keep the rules and together break them.
        Job.objects.select_for_update().get(pk=scene.job_id)
        scene = Scene.objects.select_for_update().get(pk=scene.pk)
        if (
            set(changes) - {"overlay"}
            and scene.steps.filter(
                kind=SceneStep.Kind.SCENE_AGENT, status=SceneStep.Status.RUNNING
            ).exists()
        ):
            raise CantEdit(
                f"scene {scene.number}'s agent is working; pass_note sends it the owner's change."
            )
        if (
            set(changes) - {"overlay"}
            and AgentFix.objects.filter(
                step__scene=scene,
                step__status=SceneStep.Status.RUNNING,
                finished_at__isnull=True,
            ).exists()
        ):
            raise CantEdit(
                f"the fixing agent is filming scene {scene.number} again. You'll be told when "
                "it's done; edit the scene then."
            )
        before = Before.of(scene.job)
        old_line = scene.line
        old_kind = scene.kind
        remember_line(scene)
        checked_words = words_to_keep(scene)
        new_line = " ".join(str(changes.get("line", old_line)).split())
        new_owner_script = "line" in changes and keeps_exact_line(scene, new_line)
        if (
            new_line != old_line
            and scene.owner_words
            and not new_owner_script
            and not line_change_reason.strip()
        ):
            raise CantEdit(
                "keep the owner's exact script, or give line_change_reason naming the "
                "unsupported fact or video-model maximum that requires changing it."
            )
        changed = _apply(scene, changes)
        if new_owner_script:
            remember_line(scene, replace=True)
        edited = Edited()
        if not changed:
            if "line" in changes:
                scene.save(update_fields=["owner_words"])
            return edited
        edited.changed[scene.number] = changed
        if scene.second_state and (scene.kind == Scene.Kind.TALKING or not scene.shows):
            scene.second_state = False
        _check(scene, owner_asked=owner_asked, previous_kind=old_kind)
        scene.save(update_fields=_SAVED)
        edited.also += keep_second_states(scene.job)
        _check_the_actions(scene.job)
        broken = _check_the_scene_change(scene.job, before, owner_asked=owner_asked)
        _told(edited, scene)
        let_through(scene.job, scene.number, "The producer's edit_scene", broken)
        if not new_owner_script and "line" in changed and line_change_reason.strip():
            tell_line_change(scene, old_line, scene.line, line_change_reason.strip(), checked_words)
    return edited


def add_scene(job: Job, at: int, fields: dict[str, Any], *, owner_asked: bool = False) -> Edited:
    """Add a scene to the plan as scene `at` (1 to one past the last), the scenes from there
    on moved one later. CantEdit, with nothing changed, when it breaks the plan."""
    with transaction.atomic():
        scenes = list(Job.objects.select_for_update().get(pk=job.pk).scenes.order_by("number"))
        before = Before.of(job)
        if not 1 <= at <= len(scenes) + 1:
            raise CantEdit(f"a new scene goes at 1 to {len(scenes) + 1}, so there is no {at}.")
        line = " ".join(str(fields.get("line") or "").split())
        scene = Scene(job=job, number=0, line=line)
        _apply(scene, {key: value for key, value in fields.items() if value is not None})
        if owner_asked:
            remember_line(scene, replace=True)
        _check(scene, owner_asked=owner_asked)
        # Its number is given once the others have moved, so two never share one.
        scene.number = len(scenes) + 1
        scene.save()
        renumber(job, [*scenes[: at - 1], scene, *scenes[at - 1 :]], owner_asked=owner_asked)
        scene.refresh_from_db()
        edited = Edited(changed={scene.number: ["added"]}, to_check=[scene.number])
        edited.also += keep_second_states(job)
        _check_the_actions(job)
        _check_the_plan(job, before, owner_asked=owner_asked)
    return edited


def remove_scene(scene: Scene, *, owner_asked: bool = False, through: int | None = None) -> Edited:
    """Take `scene` out of the plan, the scenes after it moved one earlier. What was made and
    paid for it is kept. CantEdit while one of its steps is being made, or when it is the
    plan's only scene."""
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=scene.job_id)
        scene = Scene.objects.get(pk=scene.pk)
        if job.scenes.count() == 1:
            raise CantEdit("it is the ad's only scene, and an ad has at least one.")
        running = scene.steps.filter(status=SceneStep.Status.RUNNING).first()
        if running is not None:
            step_name = stale.STEP_NAMES.get(SceneStep.Kind(running.kind), "scene work")
            raise CantEdit(
                f"scene {scene.number}'s {step_name} is "
                "still being made. You'll be told when it's ready; remove the scene then."
            )
        number = scene.number
        if scene.on_screen:
            remaining = list(job.scenes.exclude(pk=scene.pk).order_by("number"))
            _check_form(job, [scene_plan(each) for each in remaining], through=through)
            take_out(job, [scene])
            renumber(job, remaining)
            return Edited(changed={number: ["removed"]})
        before = Before.of(job)
        take_out(job, [scene])
        renumber(job, list(job.scenes.order_by("number")), owner_asked=owner_asked)
        edited = Edited(changed={number: ["removed"]})
        edited.also += keep_second_states(job)
        _check_the_plan(job, before, owner_asked=owner_asked)
    return edited


def take_out(job: Job, scenes: Sequence[Scene]) -> None:
    """Take scenes out of the plan, within the caller's job lock, and detach their cards."""
    Scene.objects.filter(pk__in=[scene.pk for scene in scenes], job=job).update(
        removed_at=timezone.now()
    )
    _move_chat_scenes(job, dict.fromkeys(scene.number for scene in scenes))


def reorder(
    job: Job, order: Sequence[int], *, owner_asked: bool = False, through: int | None = None
) -> Edited:
    """Play the scenes in `order`, each scene by its number now: every scene once."""
    with transaction.atomic():
        scenes = {
            scene.number: scene
            for scene in Job.objects.select_for_update().get(pk=job.pk).scenes.all()
        }
        if sorted(order) != sorted(scenes):
            raise CantEdit(
                f"the new order names each scene once: the ad's scenes are 1 to {len(scenes)}, "
                f"and the order given was {', '.join(str(number) for number in order)}."
            )
        moved = [number for position, number in enumerate(order, start=1) if position != number]
        in_order = [scenes[number] for number in order]
        if in_order and in_order[0].on_screen:
            _check_form(job, [scene_plan(each) for each in in_order], through=through)
            renumber(job, in_order)
            return Edited(changed={number: ["moved"] for number in moved})
        before = Before.of(job)
        renumber(job, in_order, owner_asked=owner_asked)
        edited = Edited(changed={number: ["moved"] for number in moved})
        edited.also += keep_second_states(job)
        _check_the_plan(job, before, owner_asked=owner_asked)
    return edited


def renumber(
    job: Job,
    in_order: Sequence[Scene],
    *,
    owner_asked: bool = False,
    checked_form: bool = False,
) -> None:
    """Number the plan's scenes 1, 2, 3... in the order `in_order` gives them, one scene per
    number, and move each scene's chat files to its new number."""
    if in_order and not in_order[0].on_screen and not checked_form and not owner_asked:
        try:
            check_opening_kind(1, in_order[0].kind)
        except ValueError as error:
            raise CantEdit(str(error)) from None
    old = {scene.pk: scene.number for scene in in_order}
    new = {scene.pk: position for position, scene in enumerate(in_order, start=1)}
    if old == new:
        return
    # Out of the way first, so no two scenes share a number on the way.
    offset = max([*old.values(), len(in_order)]) + 1
    for pk, number in new.items():
        Scene.objects.filter(pk=pk).update(number=offset + number)
    for pk, number in new.items():
        Scene.objects.filter(pk=pk).update(number=number)
    _move_chat_scenes(job, {old[pk]: new[pk] for pk in new if old[pk] != new[pk]})


def _apply(scene: Scene, changes: dict[str, Any]) -> list[str]:
    """Set `changes` on the unsaved scene; the names of the fields that changed."""
    before = {name: getattr(scene, name) for name in EDITABLE}
    line = " ".join(str(changes.get("line", scene.line)).split())
    shows = " ".join(str(changes["shows"]).split()) if "shows" in changes else None
    broll: dict[str, Any] = {
        name: str(changes[name]).strip()
        for name in ("broll_kind", "person_shown", "usage", "result")
        if name in changes
    }
    scene.change_line(line, shows, broll=broll)
    for name in ("kind", "kind_why"):
        if name in changes:
            setattr(scene, name, str(changes[name]).strip())
    if scene.kind == Scene.Kind.TALKING:
        scene.kind_why = ""
    if "kind" in changes:
        asked = str(changes.get("person_shown", before["person_shown"]))
        scene.person_shown = face_kept(before["kind"], before["person_shown"], scene.kind, asked)
    if "part" in changes:
        scene.part = str(changes["part"])
    if "overlay" in changes:
        scene.overlay = " ".join(str(changes["overlay"]).split())
    for name in ("talking_style", "product_state"):
        if name in changes:
            setattr(scene, name, " ".join(str(changes[name]).split()))
    if "shows_to_lens" in changes:
        scene.shows_to_lens = bool(changes["shows_to_lens"])
    if "packaging_photo" in changes:
        scene.packaging_photo = changes["packaging_photo"]
    if scene.kind == Scene.Kind.BROLL:
        # A B-roll scene has no talking style, product state or packaging photo, so a scene
        # turned into B-roll keeps none of its talking ones.
        scene.clear_talking_fields()
    changed = [name for name in EDITABLE if getattr(scene, name) != before[name]]
    if any(name in CHECKED for name in changed):
        scene.fact_checked = False
        scene.fact_check_input = ""
        scene.fact_problems = []
    return changed


def packaging_missing(scene: Scene, *, number: int | None = None) -> str | None:
    """Why the scene's packaging photo isn't a picture its ad's library holds, or None."""
    if number is None and scene.kind != Scene.Kind.BROLL:
        number = scene.packaging_photo
    if number is None or scene.job.library.filter(number=number).exists():
        return None
    return (
        f"scene {scene.number or 'new'} names picture {number} as its packaging "
        "photo: the library has no such picture."
    )


def _check(scene: Scene, *, owner_asked: bool = False, previous_kind: str | None = None) -> None:
    """Validate the scene fields and a newly selected opening kind."""
    if scene.kind == Scene.Kind.SILENT and scene.sound == "voice_over":
        if not scene.line:
            raise CantEdit("Give the scene its spoken line.")
        problem = speech_problem(scene.line, scene.seconds, owner_exact=keeps_exact_line(scene))
        if problem:
            raise CantEdit(problem)
        return
    missing = packaging_missing(scene)
    if missing is not None:
        raise CantEdit(missing)
    try:
        if scene.kind != previous_kind and not owner_asked:
            check_opening_kind(scene.number, scene.kind)
        _LegacySceneEdit.model_validate(
            {
                "kind": scene.kind,
                "kind_why": scene.kind_why,
                "line": scene.line,
                "shows": scene.shows or None,
                "broll_kind": scene.broll_kind or None,
                "person_shown": scene.person_shown or None,
                "usage": scene.usage or None,
                "result": scene.result or None,
                "needs": scene.needs,
                "part": scene.part or None,
                "second_state": scene.second_state,
                "overlay": scene.overlay or None,
                "owner_part": scene.owner_part,
                "scene_pictures": scene.scene_pictures,
                "piece": scene.piece,
                "talking_style": scene.talking_style or None,
                "product_state": scene.product_state or None,
                "shows_to_lens": scene.shows_to_lens,
                "packaging_photo": scene.packaging_photo,
            }
        )
    except ValidationError as error:
        raise CantEdit(
            f"scene {scene.number or 'new'} wouldn't be a scene the plan can hold: "
            + " ".join(_reason(each) for each in error.errors())
        ) from None

    except ValueError as error:
        raise CantEdit(str(error)) from None


def _reason(error: Any) -> str:
    """One of pydantic's errors as the producer is told it."""
    message = str(error["msg"]).removeprefix("Value error, ")
    where = ".".join(str(part) for part in error["loc"])
    message = message if message.endswith(".") else f"{message}."
    return f"{where}: {message}" if where else message


def plan_scenes(job: Job) -> list[PlanScene]:
    """The job's scenes as the whole-plan rules read them (jobs.plan_rules)."""
    return [scene.plan_scene() for scene in job.scenes.order_by("number")]


def last_line(job: Job) -> str:
    """The line of the job's last scene, or blank for a plan with no scenes."""
    last = job.scenes.order_by("number").last()
    return last.line if last is not None else ""


@dataclass(frozen=True)
class Before:
    """What an edit's checks compare the plan with: its scenes and its last line before it."""

    scenes: list[PlanScene]
    last_line: str

    @staticmethod
    def of(job: Job) -> Before:
        return Before(plan_scenes(job), last_line(job))


def _check_the_plan(job: Job, before: Before, *, owner_asked: bool = False) -> None:
    """CantEdit when the plan now breaks a whole-plan rule it kept before the edit, as the
    planner is refused, or its last line no longer says the brand it said."""
    if owner_asked:
        broken = _check_the_scene_change(job, before, owner_asked=True)
        let_through(job, None, "The producer’s plan edit", broken)
        return
    broken = newly_broken(before.scenes, plan_scenes(job))
    if broken is not None:
        raise CantEdit(f"{WOULD_BREAK} {broken}")
    _check_the_brand(job, before)


def _check_the_scene_change(job: Job, before: Before, *, owner_asked: bool = False) -> str | None:
    """CantEdit when an edit of one scene has the plan newly break a whole-plan rule such a
    change is still refused for, or its last line no longer says the brand it said. The other
    rules it newly breaks, said, for `let_through`, or None."""
    breaks = a_scene_change_breaks(before.scenes, plan_scenes(job))
    if breaks.refused is not None:
        raise CantEdit(f"{WOULD_BREAK} {breaks.refused}")
    if not owner_asked:
        _check_the_brand(job, before)
    return breaks.let_through


def _check_the_brand(job: Job, before: Before) -> None:
    dropped = brand_dropped(before.last_line, last_line(job), product_card.card_of(job).brand)
    if dropped is not None:
        raise CantEdit(dropped)


def let_through(job: Job, number: int | None, by: str, broken: str | None) -> None:
    """Record, as a developer notice, the whole-plan rules `broken` that a kept change to
    scene `number`, made `by` a step such as "The scene agent", newly breaks, if any."""
    if broken is None:
        return
    changed = f"scene {number}" if number is not None else "the plan"
    allowed = (
        "a change to one scene isn't refused for it"
        if number is not None
        else "the owner’s request overrides presentation defaults"
    )
    post_notice(
        job,
        notices.PLAN_RULE_LET_THROUGH,
        f"{by} changed {changed} and it went ahead though the plan now breaks a rule, as "
        f"{allowed}: {broken}",
        Message.Level.PROBLEM,
        scene=number,
    )


def _check_the_actions(job: Job) -> None:
    """CantEdit when a B-roll scene would have another scene's action, as the planner is
    refused."""
    repeated = repeated_action(
        (scene.number, scene.kind == Scene.Kind.BROLL, scene.shows)
        for scene in job.scenes.exclude(shows="").order_by("number")
    )
    if repeated is not None:
        first, again = repeated
        raise CantEdit(f"scenes {first} and {again} would {SAME_ACTION}")


def keep_second_states(job: Job) -> list[str]:
    """A scene showing a second state follows the B-roll scene showing the first: one that no
    longer does shows a state of its own from now on. What changed, said."""
    said: list[str] = []
    before: Scene | None = None
    for scene in job.scenes.order_by("number"):
        if scene.second_state and (
            scene.kind == Scene.Kind.TALKING
            or not scene.shows
            or before is None
            or before.kind == Scene.Kind.TALKING
            or not before.shows
            or before.second_state
        ):
            Scene.objects.filter(pk=scene.pk).update(second_state=False)
            scene.second_state = False
            said.append(
                f"Scene {scene.number} no longer follows the scene showing the first state of "
                "its claim, so it shows a state of its own."
            )
        before = scene
    return said


def _told(edited: Edited, scene: Scene) -> None:
    said = stale.after_edit(scene)
    if said:
        edited.stale.append(said)
    if not scene.fact_checked:
        edited.to_check.append(scene.number)


def _move_chat_scenes(job: Job, numbers: dict[int, int | None]) -> None:
    """Move the ad's chat messages and files to the new scene numbers, all at once.

    Older rows without an ad number belong to the first ad.
    """
    if not numbers:
        return

    def moved(field: str) -> Case:
        return Case(
            *[
                When(**{field: old}, then=Cast(Value(new), PositiveSmallIntegerField()))
                for old, new in numbers.items()
            ],
            output_field=PositiveSmallIntegerField(),
        )

    attachments = Q(ad=job.number)
    messages = Q(step_ad=job.number)
    if job.number == 1:
        attachments |= Q(ad__isnull=True)
        messages |= Q(step_ad__isnull=True)
    files = Attachment.objects.filter(attachments, message__session=job.session)
    chat = Message.objects.filter(messages, session=job.session)
    files.filter(scene__in=numbers).update(scene=moved("scene"))
    chat.filter(step_scene__in=numbers).update(step_scene=moved("step_scene"))
    chat.filter(suggested_note_scene__in=numbers).update(
        suggested_note_scene=moved("suggested_note_scene")
    )


# What edit_scene can change on a silent scene; these ads predate the checked scene form.
SILENT_EDITABLE = ("overlay", "shows")


def edit_silent_scene(scene: Scene, changes: dict[str, str]) -> list[str]:
    """Change a silent scene's overlay or what it shows; the fields that changed. A changed
    overlay is fact-checked again; a changed picture is out of date, so the scene is filmed
    again. CantEdit while the scene's agent works and what it shows would change."""
    with transaction.atomic():
        Job.objects.select_for_update().get(pk=scene.job_id)
        scene = Scene.objects.select_for_update().get(pk=scene.pk)
        new = {field: " ".join(changes[field].split()) for field in changes}
        changed = [
            field
            for field in SILENT_EDITABLE
            if field in new and new[field] != getattr(scene, field)
        ]
        if "shows" in changed and scene.steps.filter(status=SceneStep.Status.RUNNING).exists():
            raise CantEdit(
                f"scene {scene.number}'s agent is working; pass_note sends it the owner's change."
            )
        if not changed:
            return []
        for field in changed:
            setattr(scene, field, new[field])
        scene.fact_checked = False
        scene.fact_check_input = ""
        scene.fact_problems = []
        scene.save(update_fields=[*changed, "fact_checked", "fact_check_input", "fact_problems"])
    return changed


class _LegacyScriptScene(ScriptScene):
    part: Part | None = Field(
        default=None,
        description='The part of the script this scene plays: "hook" for the first scene, '
        '"call to action" for the last, and one of the parts of the script\'s format between.',
    )
    second_state: bool = Field(
        default=False,
        description="True for a B-roll scene showing the second of two end states one claim "
        "needs, the first being the B-roll scene just before it; otherwise false.",
    )
    overlay: str | None = Field(
        default=None,
        description="A few words drawn along the top of the picture while this scene plays, "
        f"such as the price, {MOST_OVERLAY_CHARACTERS} characters at most, or null for none.",
    )
    owner_part: OwnerPart | None = Field(
        default=None,
        description="For a B-roll scene that shows something of the product no photo shows, "
        "from the owner's description or your ordinary invention: what it is, where its "
        "looks come from and how it looks. Null otherwise, and when a photo shows it.",
    )

    scene_pictures: list[ScenePicture] = Field(
        default_factory=list,
        description="For a B-roll scene, its scene pictures in the order they matter, each by "
        "library number with what it is for. Empty for a scene where the person talks to "
        "camera.",
    )
    piece: ScenePiece | None = Field(
        default=None,
        description="For a B-roll scene whose action a video moment shows, that moment by its "
        "video and moment number. Null otherwise.",
    )

    @field_validator("overlay")
    @classmethod
    def _a_few_words(cls, overlay: str | None) -> str | None:
        return overlay_of_a_few_words(overlay)

    @model_validator(mode="after")
    def _owner_part_is_filmed(self) -> Self:
        if self.owner_part is not None and self.shows is None:
            raise ValueError("A scene where the person talks to camera has no owner part.")
        return self

    @model_validator(mode="after")
    def _only_broll_is_sent_pictures(self) -> Self:
        if self.shows is None and (self.scene_pictures or self.piece is not None):
            raise ValueError(
                "A scene where the person talks to camera has no scene pictures or video piece."
            )
        return self


class _LegacySceneEdit(_LegacyScriptScene):
    kind: Literal["talking", "broll"] = Field(
        description="Talking: face in frame, speaking while showing, using or showing a "
        "result. B-roll: any part of her body with the product, never her face, voice off "
        "camera."
    )
    shows: str | None = Field(description="The one action the scene films, for either kind.")

    @model_validator(mode="after")
    def _kind_matches_the_shot(self) -> Self:
        if not self.shows:
            raise ValueError("Every scene needs its action with the product.")
        if self.kind == "broll":
            if not self.kind_why.strip():
                raise ValueError("A B-roll scene needs why it cannot be shown at arm's length.")
        return self


def same_action(shows: str) -> str:
    """What a B-roll scene films, as code compares two scenes: its words, whatever their
    case, punctuation or articles."""
    words = re.findall(r"[\w']+", shows.casefold())
    return " ".join(word for word in words if word not in {"a", "an", "the"})


SAME_ACTION = "have the same action: " + ACTION_IN_NO_OTHER_SCENE


def repeated_action(scenes: Iterable[tuple[int, bool, str]]) -> tuple[int, int] | None:
    """The first two of `scenes`, each its number, whether it is B-roll and its action, that
    have the same action when one of them is B-roll, or None."""
    seen: list[tuple[int, bool, str]] = []
    for number, broll, shows in scenes:
        action = same_action(shows)
        for first, first_broll, first_action in seen:
            if first_action == action and (broll or first_broll):
                return first, number
        seen.append((number, broll, action))
    return None


def check_opening_kind(number: int, kind: str) -> None:
    """The hook stays on camera when a scene is edited or moved."""
    if number == 1 and kind == "broll":
        raise ValueError("The first scene must stay talking to camera.")
