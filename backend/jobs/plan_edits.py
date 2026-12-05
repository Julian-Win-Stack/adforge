"""Change scene fields and order, and tell the Producer which work is out of date.

Edits keep stored media and its scene's chat history. A new action or line is reviewed
again. The Producer chooses what to make after an edit.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from django.db import transaction
from django.db.models import Case, PositiveSmallIntegerField, Q, Value, When
from django.db.models.functions import Cast
from django.utils import timezone

from chat.models import Attachment, Message

from . import pace, product_options, stale
from .cast import members
from .library import library_of
from .models import (
    BROLL_FIELDS,
    PLANNED_FOR_THE_ACTION,
    PRODUCT_FRAME_CHOICES,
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
from .plan_checks import (
    CheckedPlan,
    check_plan,
    new_scene,
    product_motion_warning,
    product_shot_problems,
    scene_fields,
    speech_problem,
    usable_shop_photos,
)
from .plan_form import PlanForm, SavedPerson, ScenePlan, SceneWithPurpose
from .work import _estimated_scene_seconds, person_shown_for


class CantEdit(Exception):
    """The edit would break the plan, or what it edits is busy, and nothing was changed.
    Says why, for the producer."""


def chosen_idea_kind(job: Job) -> Literal["people", "product"] | None:
    chosen = job.chosen_plan or {}
    idea = chosen.get("idea")
    if chosen.get("owner_idea") or not isinstance(idea, dict):
        return None
    who = idea.get("who_is_on_screen")
    if not isinstance(who, str) or not who.strip():
        return None
    return "product" if who.strip().casefold().startswith("no one") else "people"


def protected_moment(job: Job, scene: Scene) -> str | None:
    if chosen_idea_kind(job) != "people":
        return None
    if scene.pk == job.main_moment_id:
        return "main moment and key moment" if scene.pk == job.key_moment_id else "main moment"
    return "key moment" if scene.pk == job.key_moment_id else None


def protected_moment_refusal(job: Job, scene: Scene) -> str | None:
    if moment := protected_moment(job, scene):
        purpose = " ".join(scene.purpose.split())
        return (
            f"Scene {scene.number} is the ad's {moment}. It must show: {purpose} "
            "Keep the people, the product and what happens. Try a bigger product in the "
            "frame, another angle or framing, holding the product still while the camera "
            "moves, or a shorter clip. A shop photo or a shot without the person cannot "
            "stand in for this moment."
        )
    return None


def moment_edit_changes(
    job: Job, scene: Scene, replacement: ScenePlan | None
) -> tuple[bool, bool, bool, bool]:
    """Whether an edit would leave the moment text-only, from a photo, without cast or product."""
    if replacement is None or not protected_moment(job, scene):
        return False, False, False, False
    return (
        replacement.on_screen == "text",
        replacement.start_photo is not None,
        not isinstance(replacement, SceneWithPurpose) or not replacement.people,
        job.main_moment_id == scene.pk and replacement.product_motion in (None, "not shown"),
    )


def remember_video_scene_count(job: Job) -> None:
    """Save the plan's filmed-scene target while the caller holds the job lock."""
    job.planned_video_scene_count = job.scenes.exclude(kind=Scene.Kind.TEXT).count()
    job.save(update_fields=["planned_video_scene_count"])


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
    owner_allows_moment_change: bool = False,
) -> Edited:
    """Validate the whole plan with the replacement, then update just that scene."""
    with transaction.atomic():
        job = Job.with_dropped.select_for_update().get(pk=job.pk)
        scenes = list(job.scenes.select_for_update().order_by("number"))
        index = _scene_index(scenes, number)
        scene = scenes[index]
        if (
            not owner_allows_moment_change
            and any(moment_edit_changes(job, scene, replacement))
            and (refusal := protected_moment_refusal(job, scene))
        ):
            raise CantEdit(refusal)
        fields: dict[str, Any] = {}
        warnings: list[str] = []
        old_plan = scene_plan(scene)
        changed_view = replacement is not None and _changed_product_view(old_plan, replacement)
        legacy_view = not changed_view and not (
            scene.product_setting or scene.distance or scene.owner_shot_permissions
        )
        if replacement is not None or person is not None or voice is not None:
            if (
                isinstance(old_plan, SceneWithPurpose)
                and isinstance(replacement, SceneWithPurpose)
                and not changed_view
                and not replacement.owner_shot_permissions
            ):
                replacement = replacement.model_copy(
                    update={
                        "owner_shot_quote": old_plan.owner_shot_quote,
                        "owner_shot_permissions": old_plan.owner_shot_permissions,
                    }
                )
            candidate = [
                replacement if each == scene and replacement is not None else scene_plan(each)
                for each in scenes
            ]
            reused = tuple(
                each.number
                for each in scenes
                if each.reused_product_view and (each != scene or not changed_view)
            )
            checked = _check_form(
                job,
                candidate,
                person=person,
                voice=voice,
                product_checks=() if legacy_view or replacement is None else (number,),
                reused=reused,
                motion_warning_for=index + 1,
            )
            warnings = checked.warnings
            if replacement is not None:
                fields.update(scene_fields(replacement, checked.paths[index]))
                if changed_view:
                    fields["reused_product_view"] = False
        elif overlay is not None and scene.product_motion == "moved":
            photos = usable_shop_photos(library_of(job), product_options.chosen(job))
            if warning := product_motion_warning(old_plan, photos):
                warnings.append(f"Scene {number}: {warning}")
        if overlay is not None:
            fields["overlay"] = " ".join(overlay.split())
        changed = [name for name in fields if getattr(scene, name) != fields[name]]
        metadata = {
            "plain_photo_reason",
            "owner_shot_quote",
            "owner_shot_permissions",
            "product_motion",
            "reused_product_view",
        }
        filmed = set(changed) - {"overlay", "purpose", *metadata}
        if filmed and scene.steps.filter(status=SceneStep.Status.RUNNING).exists():
            raise CantEdit(
                f"scene {number} is still being made. File a requested change or edit it when done."
            )
        old_line = scene.line
        remember_line(scene, through=through)
        checked_words = words_to_keep(scene, through=through)
        new_line = (replacement.line or "") if replacement is not None else old_line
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
        if {"shows", "kind", "on_screen", "starts_from", "start_photo", "people"} & filmed:
            scene.scene_pictures = []
            scene.piece = None
            saved.extend(("scene_pictures", "piece"))
        if was_text != text_only or (
            not text_only
            and (
                filmed - {"seconds", "silent"}
                or ("overlay" in changed and (job.words_page is None or scene.fact_problems))
            )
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
        edited = Edited(changed={number: changed} if changed else {}, warnings=warnings)
        if set(changed) - {"purpose", *metadata} and not text_only:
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
        job = Job.with_dropped.select_for_update().get(pk=job.pk)
        scenes = list(job.scenes.select_for_update().order_by("number"))
        if not 1 <= at <= len(scenes) + 1:
            raise CantEdit(f"a new scene goes at 1 to {len(scenes) + 1}, so there is no {at}.")
        candidate = [scene_plan(scene) for scene in scenes]
        candidate.insert(at - 1, new)
        reused = tuple(
            index + (index >= at)
            for index, scene in enumerate(scenes, 1)
            if scene.reused_product_view
        )
        checked = _check_form(
            job,
            candidate,
            person=person,
            voice=voice,
            product_checks=(at,),
            reused=reused,
            motion_warning_for=at,
        )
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


def _changed_product_view(before: ScenePlan, after: ScenePlan) -> bool:
    fields = ("on_screen", "shows", "start_photo", "saved_person_in_shot", *PRODUCT_FRAME_CHOICES)
    return any(
        (getattr(before, field, None) or None) != (getattr(after, field, None) or None)
        for field in fields
    )


def scene_plan(scene: Scene) -> ScenePlan:
    """Read a plan without altering the saved inputs of unchanged scenes."""
    fields = {
        "on_screen": scene.on_screen,
        "starts_from": scene.starts_from,
        "sound": scene.sound,
        "seconds": scene.seconds,
        "shows": scene.shows,
        "saved_person_in_shot": scene.saved_person_in_shot,
        "line": scene.line or None,
        "start_photo": scene.start_photo,
        "product_motion": scene.product_motion or None,
    }
    if not scene.on_screen:
        retained = scene.silent or {}
        photo = retained.get("photo") if retained.get("start") == "real photo" else None
        has_person = scene.kind == Scene.Kind.TALKING or (
            scene.kind == Scene.Kind.BROLL and scene.person_shown == Scene.PersonShown.HAS_FACE
        )
        pictured: dict[str, str] = {Scene.Kind.TEXT: "text", Scene.Kind.TALKING: "talking"}
        fields.update(
            on_screen=pictured.get(scene.kind, "using" if has_person else "product"),
            starts_from="real_photo" if isinstance(photo, int) else "drawn",
            sound="speaking"
            if scene.kind == Scene.Kind.TALKING and scene.line
            else ("voice_over" if scene.line else "music"),
            shows=scene.shows or ("The presenter speaks to camera." if has_person else ""),
            seconds=_estimated_scene_seconds(scene),
            start_photo=photo if isinstance(photo, int) else None,
            saved_person_in_shot=has_person,
        )
    if scene.people is not None:
        return SceneWithPurpose.model_validate(
            fields
            | {
                "people": scene.people,
                "speaker": scene.speaker,
                "product_setting": scene.product_setting,
                "distance": scene.distance or None,
                "plain_photo_reason": scene.plain_photo_reason,
                "owner_shot_quote": scene.owner_shot_quote,
                "owner_shot_permissions": scene.owner_shot_permissions,
            }
        )
    return ScenePlan.model_validate(fields)


def _check_form(
    job: Job,
    scenes: list[ScenePlan],
    *,
    person: SavedPerson | None = None,
    voice: str | None = None,
    product_checks: tuple[int, ...] = (),
    reused: tuple[int, ...] = (),
    motion_warning_for: int | None = None,
) -> CheckedPlan:
    saved_person = (
        SavedPerson(looks=job.person_looks, gender="man" if job.person_gender == "man" else "woman")
        if job.person_looks and job.person_gender in ("man", "woman")
        else None
    )
    saved_voice = job.person_voice or None
    candidate = PlanForm(
        scenes=scenes,
        person=person or saved_person,
        voice=voice or saved_voice,
        music_mood=job.music_mood,
        product_option=job.product_option or None,
        product_colour=job.product_colour or None,
        product_photos=job.product_photos,
    )
    target, own_length_problem = _length_after_edit(job, scenes)
    library = library_of(job)
    checked = check_plan(
        candidate,
        library,
        listed_options=job.product.product_options,
        owner_option=product_options.owner_choice(job),
        suggested_option=(job.chosen_plan or {}).get("product_option"),
        listed_colours=job.product.colours,
        target_seconds=target,
        cast=members(job),
        motion_warnings_for=() if motion_warning_for is None else (motion_warning_for,),
    )
    if own_length_problem:
        checked.problems.append(own_length_problem)
    if product_checks:
        checked.problems.extend(
            product_shot_problems(scenes, library, checking=product_checks, reused=reused)
        )
    if person is not None and saved_person is not None and saved_person != person:
        checked.warnings.append("The ad already has a saved person. Change it with remake_person.")
    if voice and saved_voice and voice.strip() != saved_voice:
        checked.warnings.append(
            "The ad already has a voice. Use the voice-change tools to change it."
        )
    if checked.problems:
        raise CantEdit("the plan has problems:\n- " + "\n- ".join(checked.problems))
    if target != job.target_seconds:
        job.target_seconds = target
        job.save(update_fields=["target_seconds"])
    return checked


def _length_after_edit(job: Job, scenes: Sequence[ScenePlan]) -> tuple[int | None, str | None]:
    """The ad's target after an edit: an ad the owner gave no length keeps its own length."""
    cuts = [scene.seconds for scene in scenes]
    if (
        (job.chosen_plan or {}).get(pace.OWNER_LENGTH) is not False
        or any(seconds is None for seconds in cuts)
        or not cuts
    ):
        return job.target_seconds, None
    own = pace.own_ad_seconds(sum(seconds for seconds in cuts if seconds is not None))
    if problem := pace.length_problem(own, "The scenes and end card add up to"):
        return job.target_seconds, problem
    return own, None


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
        # Lock the ad so edits and scene work agree on the scene's fields.
        Job.with_dropped.select_for_update().get(pk=scene.job_id)
        scene = Scene.objects.select_for_update().get(pk=scene.pk)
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
        scenes = list(Job.with_dropped.select_for_update().get(pk=job.pk).scenes.order_by("number"))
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


def remove_scene(scene: Scene, *, owner_allows_moment_change: bool = False) -> Edited:
    """Take `scene` out of the plan, the scenes after it moved one earlier. What was made and
    paid for it is kept. CantEdit while one of its steps is being made, or when it is the
    plan's only scene."""
    with transaction.atomic():
        job = Job.with_dropped.select_for_update().get(pk=scene.job_id)
        scene = Scene.objects.get(pk=scene.pk)
        if not owner_allows_moment_change and (refusal := protected_moment_refusal(job, scene)):
            raise CantEdit(refusal)
        running = scene.steps.filter(status=SceneStep.Status.RUNNING).first()
        if running is not None:
            step_name = stale.STEP_NAMES.get(running.kind, "scene work")
            raise CantEdit(
                f"scene {scene.number}'s {step_name} is "
                "still being made. You'll be told when it's ready; remove the scene then."
            )
        number = scene.number
        remaining = list(job.scenes.exclude(pk=scene.pk).order_by("number"))
        warnings: list[str] = []
        if scene.on_screen:
            warnings = _check_form(job, [scene_plan(each) for each in remaining]).warnings
        if remaining and job.key_moment_id == scene.pk:
            warnings.append(
                "The removed scene was the key moment. Choose a new key moment with write_plan."
            )
        if remaining and job.main_moment_id == scene.pk:
            warnings.append(
                "The removed scene was the main moment. Choose a new main moment with write_plan."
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
        job.key_moment_face = ""
        job.save(update_fields=["key_moment", "key_moment_face"])
    if job.main_moment_id in removed:
        job.main_moment_id = None
        job.save(update_fields=["main_moment"])
    _move_chat_scenes(job, dict.fromkeys(scene.number for scene in scenes))


def reorder(job: Job, order: Sequence[int]) -> Edited:
    """Play the scenes in `order`, each scene by its number now: every scene once."""
    with transaction.atomic():
        job = Job.with_dropped.select_for_update().get(pk=job.pk)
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
