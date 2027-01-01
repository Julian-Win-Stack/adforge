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

from agents.models import PLAN_DETAIL, PLAN_SCENE_BOXES
from chat.models import Attachment, Message

from . import library_items, pace, product_options, stale
from .cast import members
from .library import available_library, library_of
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
    clothes_ad_shot_problems,
    new_scene,
    normalize_photo_this_way,
    photo_this_way_problem,
    product_motion_warning,
    product_shot_problems,
    real_photo_first_problems,
    scene_fields,
    speech_problem,
    usable_shop_photos,
    without_unasked_end_picture,
)
from .plan_form import (
    PlanForm,
    SavedPerson,
    ScenePlan,
    SceneWithPurpose,
    photo_showing_shot_saved,
    restoring_archived_plan,
)
from .plan_side_check import SideReview
from .work import _estimated_scene_seconds, person_shown_for


class CantEdit(Exception):
    """The edit would break the plan, or what it edits is busy, and nothing was changed.
    Says why, for the producer."""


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
PICTURE_CONTENT_FIELDS = frozenset(("shows", "kind", "on_screen", "people"))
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
]


@dataclass
class Edited:
    """What an edit did, for the tool's answer: the fields it changed in each scene, what it
    made stale, and anything else code changed to keep the plan whole."""

    changed: dict[int, list[str]] = field(default_factory=dict)
    stale: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    code_changes: list[str] = field(default_factory=list)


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
    saved_without_photo_this_way: bool = False,
    side_review: SideReview | None = None,
) -> Edited:
    """Validate the whole plan with the replacement, then update just that scene."""
    with transaction.atomic():
        job = Job.with_dropped.select_for_update().get(pk=job.pk)
        scenes = list(job.scenes.select_for_update().order_by("number"))
        index = _scene_index(scenes, number)
        scene = scenes[index]
        fields: dict[str, Any] = {}
        warnings: list[str] = []
        code_changes: list[str] = []
        old_plan = scene_plan(scene)
        if replacement is not None:
            replacement = without_unasked_end_picture(job, replacement)
        changed_view = replacement is not None and changed_product_view(old_plan, replacement)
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
            if (
                isinstance(old_plan, SceneWithPurpose)
                and isinstance(replacement, SceneWithPurpose)
                and not changed_view
                and replacement.photo_showing_shot is None
                and not replacement.draw_reason
            ):
                # The same view keeps the photo it named and why it is drawn.
                replacement = replacement.model_copy(
                    update={
                        "photo_showing_shot": old_plan.photo_showing_shot,
                        "draw_reason": old_plan.draw_reason,
                    }
                )
            if (
                isinstance(replacement, SceneWithPurpose)
                and not (replacement.owner_asked_for or "").strip()
            ):
                replacement = replacement.model_copy(
                    update={"owner_asked_for": scene.owner_asked_for}
                )
            keeps_photo_this_way = False
            saved_photo = photo_showing_shot_saved(scene.planned_product_photo)
            if (
                isinstance(replacement, SceneWithPurpose)
                and old_plan.product_motion != "not shown"
                and scene.owner_video is None
                and replacement.on_screen != "text"
                and replacement.product_motion != "not shown"
                and replacement.owner_video is None
                and replacement.photo_this_way is None
                and (saved_photo is not None or not changed_view)
            ):
                keeps_photo_this_way = True
                replacement = replacement.model_copy(update={"photo_this_way": saved_photo})
            if replacement is not None and not keeps_photo_this_way:
                replacement, note = _scene_photo_this_way(
                    job,
                    replacement,
                    number,
                    require_choice=not saved_without_photo_this_way,
                )
                if note:
                    code_changes.append(note)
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
                product_checks=(number,) if replacement is not None else (),
                photo_checks=(number,)
                if replacement is not None and needs_photo_check(old_plan, replacement)
                else (),
                clothes_ad_checks=(number,)
                if replacement is not None and needs_clothes_ad_boxes(old_plan, replacement)
                else (),
                reused=reused,
                motion_warning_for=index + 1,
            )
            warnings = checked.warnings
            if replacement is not None:
                fields.update(scene_fields(replacement, checked.paths[index]))
                if keeps_photo_this_way:
                    fields.pop("photo_this_way", None)
                elif "photo_this_way" in fields:
                    fields["plan_photo_this_way"] = None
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
            "photo_showing_shot",
            "photo_this_way",
            "plan_photo_this_way",
            "draw_reason",
            "owner_asked_for",
            "owner_shot_quote",
            "owner_shot_permissions",
            "product_motion",
            "ends_on_end_picture",
            "reused_product_view",
        }
        if isinstance(replacement, SceneWithPurpose) and scene.keeps_footage_at_any_distance(
            replacement.ends_on_end_picture, replacement.saved_person_in_shot
        ):
            metadata.add("distance")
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
        if replacement is not None and side_review is not None:
            _check_photo_side(
                job, number, replacement, side_review, current=scene, previous=old_plan
            )
        was_text = scene.kind == Scene.Kind.TEXT
        for name in changed:
            setattr(scene, name, fields[name])
        saved = [*changed, "owner_words"]
        if replacement is not None and set(changed) - {"overlay", "purpose"}:
            scene.last_shot_edit_at = timezone.now()
            saved.append("last_shot_edit_at")
        text_only = scene.kind == Scene.Kind.TEXT
        if was_text != text_only:
            scene.status = Scene.Status.FINISHED if text_only else Scene.Status.PLANNED
            saved.append("status")
        if new_owner_line:
            remember_line(scene, replace=True, through=through)
        if "line" in filmed:
            scene.shortened_from = []
            saved.append("shortened_from")
        changes_subject = bool(PICTURE_CONTENT_FIELDS & filmed)
        if changes_subject or {"starts_from", "start_photo"} & filmed:
            scene.scene_pictures = []
            scene.piece = None
            saved.extend(("scene_pictures", "piece"))
        scene.save(update_fields=saved)
        words_changed = (overlay is not None or changes_subject) and _plan_words_follow(
            job,
            len(scenes),
            range(1, len(scenes) + 1),
            {number: fields["overlay"]} if overlay is not None else None,
            clear_hands_at=number if changes_subject else None,
        )
        _save_form_choices(job, person, voice)
        if "line" in changed and not new_owner_line and line_change_reason.strip():
            tell_line_change(
                scene, old_line, new_line or None, line_change_reason.strip(), checked_words
            )
        edited = Edited(
            changed={number: changed} if changed else {},
            warnings=warnings,
            code_changes=code_changes,
        )
        if set(changed) - {"purpose", *metadata} and not text_only:
            _told(edited, scene)
        if words_changed and "overlay" not in changed:
            # The overlay already held these words, but the plan's words for the scene didn't.
            edited.changed.setdefault(number, []).append("planned words")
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
    saved_without_photo_this_way: bool = False,
    side_review: SideReview | None = None,
) -> Edited:
    """Insert a checked scene without replacing or rechecking its neighbours."""
    with transaction.atomic():
        job = Job.with_dropped.select_for_update().get(pk=job.pk)
        scenes = list(job.scenes.select_for_update().order_by("number"))
        position = min(max(at, 1), len(scenes) + 1)
        notes = []
        if position != at:
            notes.append(f"scene number {at} is outside the plan, so it is {position}.")
        at = position
        new = without_unasked_end_picture(job, new)
        new, note = _scene_photo_this_way(
            job, new, at, require_choice=not saved_without_photo_this_way
        )
        if note:
            notes.append(note)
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
            photo_checks=(at,),
            clothes_ad_checks=(at,),
            reused=reused,
            motion_warning_for=at,
        )
        if side_review is not None:
            _check_photo_side(job, at, new, side_review)
        words = " ".join((overlay or "").split())
        added = new_scene(job, len(scenes) + 1, new, checked.paths[at - 1], overlay=words)
        if isinstance(new, SceneWithPurpose) and not new.purpose and new.shows:
            notes.append(f"Scene {at} had no purpose, so its shows words are used.")
        remember_line(added, replace=True, through=through)
        added.save()
        _save_form_choices(job, person, voice)
        before = [scene.number for scene in scenes]
        _plan_words_follow(
            job, len(before), [*before[: at - 1], None, *before[at - 1 :]], {at: words}
        )
        scenes.insert(at - 1, added)
        renumber(job, scenes)
        return Edited(
            changed={at: ["added"]},
            warnings=checked.warnings,
            code_changes=notes,
        )


def _check_photo_side(
    job: Job,
    number: int,
    plan: ScenePlan,
    side_review: SideReview,
    *,
    current: Scene | None = None,
    previous: ScenePlan | None = None,
) -> None:
    if problems := side_review.problems(
        job, [(number, plan)], library_items.drawing_photos(job), current=current, previous=previous
    ):
        raise CantEdit("\n".join(problems))


def _scene_photo_this_way(
    job: Job, scene: ScenePlan, number: int, *, require_choice: bool
) -> tuple[ScenePlan, str]:
    if require_choice and not restoring_archived_plan():
        if problem := photo_this_way_problem(scene, number):
            raise CantEdit(problem)
    return normalize_photo_this_way(job, scene, number)


def _scene_index(scenes: Sequence[Scene], number: int) -> int:
    for index, scene in enumerate(scenes):
        if scene.number == number:
            return index
    raise CantEdit(f"the ad has no scene {number}: its scenes are 1 to {len(scenes)}.")


def needs_photo_check(before: ScenePlan | None, after: ScenePlan) -> bool:
    """A shot is asked which photo shows it when it is new, its view changed or its answer
    changed; a shot that keeps its view and answer, such as a retime, is not asked again."""
    if before is None or changed_product_view(before, after):
        return True
    return (
        getattr(before, "photo_showing_shot", None),
        getattr(before, "draw_reason", ""),
    ) != (getattr(after, "photo_showing_shot", None), getattr(after, "draw_reason", ""))


def needs_clothes_ad_boxes(before: ScenePlan | None, after: ScenePlan) -> bool:
    """A clothes ad's shot says its distance and its end picture when it is new or planned
    again. One planned before the box existed isn't asked while its view stays the same."""
    return (
        before is None
        or changed_product_view(before, after)
        or getattr(before, "ends_on_end_picture", None) is not None
        or getattr(after, "ends_on_end_picture", None) is not None
    )


def changed_product_view(before: ScenePlan, after: ScenePlan) -> bool:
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
                "ends_on_end_picture": scene.ends_on_end_picture or None,
                "photo_showing_shot": photo_showing_shot_saved(scene.photo_showing_shot),
                "photo_this_way": photo_showing_shot_saved(scene.planned_product_photo),
                "draw_reason": scene.draw_reason,
                "owner_shot_quote": scene.owner_shot_quote,
                "owner_asked_for": scene.owner_asked_for,
                "owner_shot_permissions": scene.owner_shot_permissions,
                "owner_video": scene.owner_video,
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
    photo_checks: tuple[int, ...] = (),
    clothes_ad_checks: tuple[int, ...] = (),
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
    target, own_length_advice = _length_after_edit(job, scenes)
    library = library_of(job)
    checked = check_plan(
        candidate,
        library,
        listed_options=job.product.product_options,
        owner_option=product_options.owner_choice(job),
        owner_option_in_words=product_options.chosen_in_words(job),
        suggested_option=(job.chosen_plan or {}).get("product_option"),
        listed_colours=job.product.colours,
        target_seconds=target,
        cast=members(job),
        motion_warnings_for=() if motion_warning_for is None else (motion_warning_for,),
    )
    if own_length_advice:
        checked.warnings.append(own_length_advice)
    if product_checks:
        checked.warnings.extend(
            product_shot_problems(scenes, library, checking=product_checks, reused=reused)
        )
    checked.problems.extend(real_photo_first_problems(scenes, checking=photo_checks, reused=reused))
    checked.problems.extend(clothes_ad_shot_problems(job, scenes, checking=clothes_ad_checks))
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
    """The ad's target after an edit and, when an ad the owner gave no length runs outside the
    usual band, advice on it: its own length is the agent's choice, not a refusal."""
    cuts = [scene.seconds for scene in scenes]
    if (
        (job.chosen_plan or {}).get(pace.OWNER_LENGTH) is not False
        or any(seconds is None for seconds in cuts)
        or not cuts
    ):
        return job.target_seconds, None
    own = pace.own_ad_seconds(sum(seconds for seconds in cuts if seconds is not None))
    return own, pace.length_problem(own, "The scenes and end card add up to")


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
        at = min(max(at, 1), len(scenes) + 1)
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
        edited = Edited(changed={scene.number: ["added"]})
    return edited


def remove_scene(scene: Scene) -> Edited:
    """Take `scene` out of the plan, the scenes after it moved one earlier. What was made and
    paid for it is kept. CantEdit while one of its steps is being made, or when it is the
    plan's only scene."""
    with transaction.atomic():
        job = Job.with_dropped.select_for_update().get(pk=scene.job_id)
        scene = Scene.objects.get(pk=scene.pk)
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
        _plan_words_follow(job, len(remaining) + 1, [each.number for each in remaining])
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
        job.key_moment_action = ""
        job.save(update_fields=["key_moment", "key_moment_face", "key_moment_action"])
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
        _plan_words_follow(job, len(scenes), order)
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


def _plan_words_follow(
    job: Job,
    scenes: int,
    order: Sequence[int | None],
    words: dict[int, str] | None = None,
    *,
    clear_hands_at: int | None = None,
) -> bool:
    """Keep the plan's per-scene boxes (`PLAN_DETAIL` "scenes", one entry per scene in plan
    order) with their scenes, within the caller's job lock. `scenes` is the scene count before
    the edit; `order` gives, for each scene after the edit, its number before the edit, or None
    for a new scene. `words` updates the on-screen words by their new number. When the
    picture's content changes, the former hands no longer describe it. Leave misaligned boxes alone.
    Return whether any supplied on-screen words changed."""
    plan = job.chosen_plan or {}
    detail = plan.get(PLAN_DETAIL)
    if not isinstance(detail, dict):
        return False
    boxes = detail.get("scenes")
    if (
        not isinstance(boxes, list)
        or len(boxes) != scenes
        or not all(isinstance(box, dict) for box in boxes)
    ):
        return False
    moved: list[dict[str, Any]] = [
        dict(boxes[number - 1]) if number else dict.fromkeys(PLAN_SCENE_BOXES, "")
        for number in order
    ]
    words_changed = False
    for number, line in (words or {}).items():
        words_changed |= moved[number - 1].get("words_on_screen") != line
        moved[number - 1]["words_on_screen"] = line
    if clear_hands_at is not None:
        moved[clear_hands_at - 1]["hands"] = None
    if moved != boxes:
        job.chosen_plan = plan | {PLAN_DETAIL: detail | {"scenes": moved}}
        job.save(update_fields=["chosen_plan"])
    return words_changed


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
    return [name for name in EDITABLE if getattr(scene, name) != before[name]]


def packaging_missing(scene: Scene, *, number: int | None = None) -> str | None:
    """Why the scene's packaging photo isn't a picture its ad's library holds, or None."""
    if number is None and scene.kind != Scene.Kind.BROLL:
        number = scene.packaging_photo
    if number is None or available_library(scene.job.product).filter(number=number).exists():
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
