"""Change scene fields and order, and tell the Producer which work is out of date.

Edits keep stored media and its scene's chat history. A new action or line is reviewed
again. The Producer chooses what to make after an edit.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from django.db import transaction
from django.db.models import Case, PositiveSmallIntegerField, Q, Value, When
from django.db.models.functions import Cast
from django.utils import timezone

from chat.models import Attachment, Message

from . import notices, product_options, stale
from .cast import members
from .library import library_of
from .models import (
    BROLL_FIELDS,
    PLANNED_FOR_THE_ACTION,
    QUALITY_FIELDS,
    AgentFix,
    Job,
    Scene,
    SceneStep,
)
from .owner_direction import (
    is_owner_line,
    keeps_exact_line,
    remember_line,
    tell_line_change,
    words_to_keep,
)
from .plan_checks import CheckedPlan, check_plan, new_scene, scene_fields, speech_problem
from .plan_form import PlanForm, SavedPerson, ScenePlan, SceneWithPurpose
from .work import person_shown_for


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
    warnings: list[str] = field(default_factory=list)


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
    recovery_fallback: bool = False,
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
        checked = _check_form(job, candidate, person=person, voice=voice)
        fields = scene_fields(replacement, checked.paths[index]) if replacement is not None else {}
        if overlay is not None:
            fields["overlay"] = " ".join(overlay.split())
        changed = [name for name in fields if getattr(scene, name) != fields[name]]
        filmed = set(changed) - {"overlay", "purpose"}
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
            and not recovery_fallback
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
        if {"shows", "kind", "on_screen", "starts_from", "start_photo", "people"} & filmed:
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
        if recovery_fallback and not was_text:
            notices.post_notice(
                job,
                notices.SCENE_RECOVERED_WITH_WORDS,
                f"Scene {number} became a shop-photo cut with moving words after filming failed.",
                Message.Level.INFO,
                scene=number,
            )
        elif "line" in changed and not new_owner_line and line_change_reason.strip():
            tell_line_change(
                scene, old_line, new_line or None, line_change_reason.strip(), checked_words
            )
        edited = Edited(changed={number: changed} if changed else {}, warnings=checked.warnings)
        if set(changed) - {"purpose"} and not text_only:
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
        checked = _check_form(job, candidate, person=person, voice=voice)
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
        return Edited(
            changed={at: ["added"]},
            to_check=[] if added.fact_checked else [at],
            warnings=checked.warnings,
        )


def _scene_index(scenes: Sequence[Scene], number: int) -> int:
    for index, scene in enumerate(scenes):
        if scene.number == number:
            return index
    raise CantEdit(f"the ad has no scene {number}: its scenes are 1 to {len(scenes)}.")


def scene_plan(scene: Scene) -> ScenePlan:
    """The checked form for a scene already in the plan."""
    fields = {
        "on_screen": scene.on_screen,
        "starts_from": scene.starts_from,
        "sound": scene.sound,
        "seconds": scene.seconds,
        "shows": scene.shows,
        "saved_person_in_shot": scene.saved_person_in_shot,
        "line": scene.line or None,
        "start_photo": scene.start_photo,
    }
    if scene.people is not None:
        return SceneWithPurpose.model_validate(
            fields | {"people": scene.people, "speaker": scene.speaker}
        )
    return ScenePlan.model_validate(fields)


def _check_form(
    job: Job,
    scenes: list[ScenePlan],
    *,
    person: SavedPerson | None = None,
    voice: str | None = None,
) -> CheckedPlan:
    free_scenes = job.session is not None and job.session.one_agent
    saved_person = (
        SavedPerson(looks=job.person_looks, gender="man" if job.person_gender == "man" else "woman")
        if job.person_looks and job.person_gender in ("man", "woman")
        else None
    )
    saved_voice = job.person_voice or None
    candidate = PlanForm(
        scenes=scenes,
        person=person
        or (
            saved_person
            if free_scenes or any(scene.saved_person_in_shot for scene in scenes)
            else None
        ),
        voice=voice
        or (
            saved_voice if free_scenes or any(scene.sound != "music" for scene in scenes) else None
        ),
        music_mood=job.music_mood,
        product_option=job.product_option or None,
        product_colour=job.product_colour or None,
        product_photos=job.product_photos,
    )
    checked = check_plan(
        candidate,
        library_of(job),
        listed_options=job.product.product_options,
        owner_option=product_options.owner_choice(job),
        suggested_option=(job.chosen_plan or {}).get("product_option"),
        listed_colours=job.product.colours if free_scenes else [],
        target_seconds=job.target_seconds if free_scenes else None,
        free_scenes=free_scenes,
        cast=members(job) if free_scenes else None,
    )
    findings = checked.warnings if free_scenes else checked.problems
    if person is not None and saved_person is not None and saved_person != person:
        findings.append("The ad already has a saved person. Change it with remake_person.")
    if voice and saved_voice and voice.strip() != saved_voice:
        findings.append("The ad already has a voice. Use the voice-change tools to change it.")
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
    line_change_reason: str = "",
) -> Edited:
    """Change the fields of `scene` named in `changes` (EDITABLE; None leaves a field as it
    is). CantEdit, with nothing changed, when the scene that results breaks the plan, or
    while the fixing agent films the scene again: it changes the scene itself, and would
    overwrite the edit."""
    changes = {key: value for key, value in changes.items() if value is not None}
    with transaction.atomic():
        # Use the scene agent's ad lock so edits and scene work agree on the scene's fields.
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
        old_line = scene.line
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
        _check(scene, packaging_photo=changes.get("packaging_photo"))
        scene.save(update_fields=_SAVED)
        _told(edited, scene)
        if not new_owner_script and "line" in changed and line_change_reason.strip():
            tell_line_change(scene, old_line, scene.line, line_change_reason.strip(), checked_words)
    return edited


def add_scene(job: Job, at: int, fields: dict[str, Any], *, owner_asked: bool = False) -> Edited:
    """Add a scene to the plan as scene `at` (1 to one past the last), the scenes from there
    on moved one later. CantEdit, with nothing changed, when it breaks the plan."""
    with transaction.atomic():
        scenes = list(Job.objects.select_for_update().get(pk=job.pk).scenes.order_by("number"))
        if not 1 <= at <= len(scenes) + 1:
            raise CantEdit(f"a new scene goes at 1 to {len(scenes) + 1}, so there is no {at}.")
        line = " ".join(str(fields.get("line") or "").split())
        scene = Scene(job=job, number=0, line=line)
        _apply(scene, {key: value for key, value in fields.items() if value is not None})
        if owner_asked:
            remember_line(scene, replace=True)
        _check(scene, packaging_photo=fields.get("packaging_photo"))
        # Its number is given once the others have moved, so two never share one.
        scene.number = len(scenes) + 1
        scene.save()
        renumber(job, [*scenes[: at - 1], scene, *scenes[at - 1 :]])
        scene.refresh_from_db()
        edited = Edited(changed={scene.number: ["added"]}, to_check=[scene.number])
    return edited


def remove_scene(scene: Scene) -> Edited:
    """Take `scene` out of the plan, the scenes after it moved one earlier. What was made and
    paid for it is kept. CantEdit while one of its steps is being made, or when it is the
    plan's only scene."""
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=scene.job_id)
        scene = Scene.objects.get(pk=scene.pk)
        if job.scenes.count() == 1 and not (job.session and job.session.one_agent):
            raise CantEdit("it is the ad's only scene, and an ad has at least one.")
        running = scene.steps.filter(status=SceneStep.Status.RUNNING).first()
        if running is not None:
            step_name = stale.STEP_NAMES.get(SceneStep.Kind(running.kind), "scene work")
            raise CantEdit(
                f"scene {scene.number}'s {step_name} is "
                "still being made. You'll be told when it's ready; remove the scene then."
            )
        number = scene.number
        remaining = list(job.scenes.exclude(pk=scene.pk).order_by("number"))
        warnings: list[str] = []
        if scene.on_screen:
            warnings = _check_form(job, [scene_plan(each) for each in remaining]).warnings
        if remaining and job.key_moment_id == scene.pk and job.session and job.session.one_agent:
            warnings.append(
                "The removed scene was the key moment. Choose a new key moment with write_plan."
            )
        take_out(job, [scene])
        renumber(job, remaining)
        return Edited(changed={number: ["removed"]}, warnings=warnings)


def take_out(job: Job, scenes: Sequence[Scene]) -> None:
    """Take scenes out of the plan, within the caller's job lock, and detach their cards."""
    removed = [scene.pk for scene in scenes]
    Scene.objects.filter(pk__in=removed, job=job).update(removed_at=timezone.now())
    if job.key_moment_id in removed:
        job.key_moment_id = None
        job.save(update_fields=["key_moment"])
    _move_chat_scenes(job, dict.fromkeys(scene.number for scene in scenes))


def reorder(job: Job, order: Sequence[int]) -> Edited:
    """Play the scenes in `order`, each scene by its number now: every scene once."""
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job.pk)
        scenes = {scene.number: scene for scene in job.scenes.all()}
        if sorted(order) != sorted(scenes):
            raise CantEdit(
                f"the new order names each scene once: the ad's scenes are 1 to {len(scenes)}, "
                f"and the order given was {', '.join(str(number) for number in order)}."
            )
        moved = [number for position, number in enumerate(order, start=1) if position != number]
        in_order = [scenes[number] for number in order]
        if in_order and in_order[0].on_screen:
            checked = _check_form(job, [scene_plan(each) for each in in_order])
            renumber(job, in_order)
            return Edited(
                changed={number: ["moved"] for number in moved}, warnings=checked.warnings
            )
        renumber(job, in_order)
        edited = Edited(changed={number: ["moved"] for number in moved})
    return edited


def renumber(
    job: Job,
    in_order: Sequence[Scene],
) -> None:
    """Number the plan's scenes 1, 2, 3... in the order `in_order` gives them, one scene per
    number, and move each scene's chat files to its new number."""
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
    scene.change_line(line, shows, broll=broll, kind=changes.get("kind"))
    if "kind_why" in changes:
        scene.kind_why = str(changes["kind_why"]).strip()
    if "kind" in changes:
        asked = str(changes.get("person_shown", before["person_shown"]))
        scene.person_shown = person_shown_for(scene.kind, asked)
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
    if number is None or scene.job.product.library.filter(number=number).exists():
        return None
    return (
        f"scene {scene.number or 'new'} names picture {number} as its packaging "
        "photo: the library has no such picture."
    )


def _check(scene: Scene, *, packaging_photo: int | None) -> None:
    """Check the speech and any explicit packaging photo used by a legacy scene."""
    if not scene.line.strip():
        raise CantEdit("Give the scene its spoken line.")
    if scene.kind == Scene.Kind.SILENT and scene.sound == "voice_over":
        if problem := speech_problem(scene.line, scene.seconds):
            raise CantEdit(problem)
    if missing := packaging_missing(scene, number=packaging_photo):
        raise CantEdit(missing)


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
