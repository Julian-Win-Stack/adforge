"""The Producer's tool for saving a checked plan."""

from collections.abc import Sequence
from typing import Any, Literal

from django.db import transaction
from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

from accounts import ad_limit
from chat.models import Session
from jobs import cast as ad_cast
from jobs import (
    colours,
    library_items,
    pace,
    plan_edits,
    product_options,
    real_pictures,
    stale,
    tiny_product,
    work,
)
from jobs.clothes_ad import makes_clothes_ad
from jobs.key_moment import replaying_archived_clip
from jobs.library import LibraryEntry, library_of
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep
from jobs.pace import h3_clip_seconds
from jobs.plan_checks import (
    CLOTHES_AD_BOXES,
    CheckedPlan,
    advice,
    check_plan,
    clothes_ad_shot_problems,
    new_scene,
    normalize_photo_this_way,
    photo_this_way_problem,
    product_shot_problems,
    real_photo_first_problems,
    without_unasked_end_picture,
)
from jobs.plan_form import (
    AD_TARGET_LIMIT,
    EARLIER_PRESENTER,
    FILMED_CUT_LIMIT,
    LIGHT_PER_SHOT,
    MUSIC_FROM_FEELING,
    AdLook,
    AdPlanChoices,
    CastMember,
    CastName,
    FreeScenePlan,
    PlanForm,
    PlannedCastMember,
    PlanWords,
    ScenePlan,
    SceneWithPurpose,
    photo_showing_shot_saved,
    restoring_archived_plan,
)
from jobs.plan_side_check import SideReview

from . import free_ads, page_customer_photos, page_video_watch, plan_words
from .loop import Refused
from .models import PLAN_DETAIL, PLAN_SCENE_BOXES, REPLAN_GO, ToolCall
from .one_agent_note import end_picture_changed, with_before_pictures
from .plan_card import LENGTH_TARGET, OWNER_LENGTH, face_kind
from .producer_common import (
    AdTool,
    _check_ad_can_work,
    _with_its_page,
    unknown_owner_videos,
    whole_ad_reminder,
)
from .replan_go import owner_wrote_since_first_plan
from .try_on import is_try_on


class ReplannedScene(ScenePlan):
    same_as: int | None = Field(
        default=None,
        exclude=True,
        description="Its earlier scene number if its plan is unchanged. Null for a new or "
        "changed scene. Give all the scene's choices and words either way.",
    )


class _StoredReplannedScene(ReplannedScene, SceneWithPurpose):
    """A free scene with its derived choices, ready to save."""


class OneAgentReplannedScene(FreeScenePlan):
    same_as: int | None = Field(
        default=None,
        description="The earlier scene number to keep unchanged, with its clips and versions. "
        "To keep it, leave the scene's other boxes empty: each empty box keeps the earlier "
        "scene's choice. A box filled with something different makes it a new scene. If the "
        "earlier scene cannot be read, give this scene its seconds.",
    )
    seconds: float | None = Field(  # type: ignore[assignment]
        default=None,
        description=f"The planned cut in seconds before the edit. {FILMED_CUT_LIMIT} "
        f"{AD_TARGET_LIMIT} Null on a kept scene keeps its length.",
    )
    hands: str = Field(
        default="",
        description="What each person's hands do in this scene, whose hand is which, or "
        '"no people". Blank on a kept scene keeps what it said.',
    )
    words_on_screen: str = Field(
        default="",
        description='The words shown on screen during this scene, or "none". The words page '
        "shows them over this scene, large, so write about 6 words, two lines at most; the "
        "owner's own words and a quoted review stay word for word. Decide each scene's line by "
        "the on-screen words advice in this tool's description. Blank on a "
        f"kept scene keeps what it said. {plan_words.WORDS_NEED_ROOM} That area is a clear band "
        f"{plan_words.BAND_HEIGHT}, off the product and faces, so plan the shot with it.",
    )
    carries: str = Field(
        default="",
        description="What does the viewer see or read in this shot that tells them its part "
        "of the message? Name the thing in the frame, or the words on screen, concretely "
        'enough that it goes into the picture request; or "nothing". Blank on a kept '
        "scene keeps what it said.",
    )

    @model_validator(mode="after")
    def _seconds_for_new_scene(self) -> OneAgentReplannedScene:
        if self.same_as is None and self.seconds is None:
            raise ValueError("give this scene its seconds")
        return self

    def kept_from(self, earlier: dict[str, Any]) -> OneAgentReplannedScene:
        """Fill each box left empty with the earlier scene's saved choice."""
        empty = {
            name: value
            for name, value in earlier.items()
            if (current := getattr(self, name)) is None or current is False or current in ("", [])
        }
        return self.model_copy(update=empty)

    def for_replan(self) -> _StoredReplannedScene:
        return _StoredReplannedScene(
            **self.for_storage().model_dump(),
            same_as=self.same_as,
        )


_SAME_FIELDS = (
    ("on_screen", "what is on screen"),
    ("starts_from", "the starting picture choice"),
    ("sound", "the sound choice"),
    ("seconds", "the scene length"),
    ("shows", "what happens in the shot"),
    ("saved_person_in_shot", "whether the saved person appears"),
    ("line", "the spoken words"),
    ("start_photo", "the starting picture's library number"),
)
FACE_LEFT_OUT = (
    "The key-moment face was left out because the chosen idea shows no face at the key moment."
)


class _PlanTarget(AdTool):
    target_seconds: int | None = Field(
        default=None,
        description="Only when the owner asks for a length: that length in seconds, including "
        "the end card. It then stays fixed. Null otherwise.",
    )

    @field_validator("target_seconds")
    @classmethod
    def _valid_length(cls, seconds: int | None) -> int | None:
        if seconds is not None and not 1 <= seconds <= pace.MAX_AD_TARGET_SECONDS:
            raise ValueError(
                f"the target length has to be from 1 to {pace.MAX_AD_TARGET_SECONDS:,} seconds"
            )
        return seconds


def _plan_seconds(scenes: Sequence[ReplannedScene]) -> int | None:
    """The plan's own length: its cuts and the end card's default, in whole seconds."""
    cuts = [scene.seconds for scene in scenes]
    if not cuts or any(seconds is None for seconds in cuts):
        return None
    return pace.own_ad_seconds(sum(seconds for seconds in cuts if seconds is not None))


class _SavedPlan(_PlanTarget, PlanForm):
    """Save a new plan or replan the whole ad. Identify unchanged scenes with same_as to
    keep their clips and versions. If any part cannot be made, get the problems together.
    Saving a plan does not make anything."""

    name = "write_plan"
    scenes: Sequence[ReplannedScene] = Field(description="The scenes, in the order they play.")
    _own_length: int | None = PrivateAttr(default=None)
    _story: str = PrivateAttr(default="")
    # Whether the plan says a container holds the product, so the answer carries its advice.
    _container_advice: bool = PrivateAttr(default=False)
    _words_advice: str = PrivateAttr(default="")
    # What code changed in the call before saving, one short line each, for the answer.
    _changed: list[str] = PrivateAttr(default_factory=list)
    _saved_without_photo_this_way: set[int] = PrivateAttr(default_factory=set)
    _inherited_photo_this_way: set[int] = PrivateAttr(default_factory=set)
    _inherited_hands: set[int] = PrivateAttr(default_factory=set)
    # The clothes ad boxes each scene left blank and took from its earlier scene.
    _inherited_boxes: dict[int, dict[str, None]] = PrivateAttr(default_factory=dict)

    def save_plan(
        self,
        call: ToolCall,
        job: Job,
        *,
        idea: str,
        cast: list[CastMember],
        key_moment: int | None,
        key_moment_action: str | None,
        key_moment_face: str | None,
        needs_watch: bool,
        detail: dict[str, Any] | None,
        side_review: SideReview,
    ) -> str:
        with transaction.atomic():
            old = {scene.number: scene for scene in job.scenes.all()}
            running = (
                SceneStep.objects.filter(scene__in=old.values(), status=SceneStep.Status.RUNNING)
                .order_by("scene__number")
                .values_list("scene__number", flat=True)
                .first()
            )
            if running is not None:
                raise Refused(
                    f"scene {running} is still being made. Plan the ad again when it is ready."
                )
            chosen = job.chosen_plan or {}
            if not idea.strip():
                idea = _chosen_idea_words(chosen)
                if not idea:
                    raise Refused("Give words for the idea box when there is no chosen idea.")
                self._changed.append("The idea was blank, so it was taken from the chosen idea.")
            current = job.target_seconds
            if not old and (picked := chosen.get(LENGTH_TARGET)) is not None:
                current = picked
            # Repeating a length the ad already has, or its idea's, is not the owner asking.
            idea_length = (chosen.get("idea") or {}).get("seconds")
            repeated = {current} | (
                {chosen.get(LENGTH_TARGET), idea_length}
                if chosen.get(OWNER_LENGTH) is False
                else set()
            )
            asked = self.target_seconds if self.target_seconds not in repeated else None
            target = asked if asked is not None else current
            if asked is not None and job.chosen_plan is not None:
                job.chosen_plan = {**job.chosen_plan, OWNER_LENGTH: True}
            self._own_length = None
            own_length_advice = None
            if (job.chosen_plan or {}).get(OWNER_LENGTH) is False and (
                own := _plan_seconds(self.scenes)
            ) is not None:
                # A length the agent picked itself is advice, not a refusal.
                own_length_advice = pace.length_problem(
                    own, "The plan's scenes and end card add up to"
                )
                target = self._own_length = own
            library = library_of(job)
            by_number = {item.number: item for item in library}
            checked = check_plan(
                self,
                library,
                listed_options=job.product.product_options,
                owner_option=product_options.owner_choice(job),
                owner_option_in_words=product_options.chosen_in_words(job),
                suggested_option=(job.chosen_plan or {}).get("product_option"),
                listed_colours=job.product.colours,
                target_seconds=target,
                cast=cast,
            )
            cast_references = library_items.originals_in(
                job, library, option=checked.product_option
            )
            drawing_references = library_items.drawing_photos(job, option=checked.product_option)
            originals = {photo.number for photo in drawing_references}
            if cast is not None:
                earlier = {person.name: person for person in ad_cast.members(job)}
                for member in cast:
                    saved = earlier.get(member.name)
                    if member.worn_photo is not None and (
                        library_items.worn_shop_photo(member.worn_photo, cast_references) is None
                    ):
                        checked.problems.append(
                            f'Worn photo {member.worn_photo} for "{member.name}" must be an '
                            "original shop photo showing someone wearing this ad's product option."
                        )
                    if saved is None or saved == member:
                        continue
                    affected = ad_cast.affected_scenes(
                        job,
                        member.name,
                        look=saved.model_dump(exclude={"voice"})
                        != member.model_dump(exclude={"voice"}),
                        voice=(saved.voice, saved.gender) != (member.voice, member.gender),
                    )
                    filmed = job.produced.filter(
                        scene__in=affected, kind=ProducedItem.Kind.CLIP
                    ).exists()
                    if filmed or ad_cast.portrait(job, member.name) is not None:
                        checked.problems.append(
                            f'Use remake_person to change the saved cast member "{member.name}".'
                        )
            planned_scenes = []
            for number, scene in enumerate(self.scenes, 1):
                # An omitted answer keeps a retained scene's historical choice. An explicit
                # answer is checked before comparison so a slip cannot retire a kept clip.
                if number not in self._inherited_photo_this_way:
                    scene, note = normalize_photo_this_way(job, scene, number, originals)
                    if note:
                        self._changed.append(note)
                planned_scenes.append(without_unasked_end_picture(job, scene))
            kept = self._scenes_to_keep(job, old, checked, by_number, planned_scenes, cast=cast)
            new = set(range(1, len(self.scenes) + 1)) - kept.keys()
            reused_views = {
                number
                for number, scene in kept.items()
                if scene.on_screen == "product"
                and (
                    scene.reused_product_view
                    or scene.current_picture() is not None
                    or stale.current_clip(scene) is not None
                )
            }
            if not (restoring_archived_plan() or replaying_archived_clip()):
                planned = [
                    plan_edits.scene_plan(kept[number]) if number in kept else scene
                    for number, scene in enumerate(planned_scenes, 1)
                ]
                checked.warnings.extend(
                    product_shot_problems(planned, library, checking=new, reused=reused_views)
                )
                photo_asked = {
                    number
                    for number in new
                    if plan_edits.needs_photo_check(
                        _readable_plan(old[same_as], by_number)
                        if (same_as := self.scenes[number - 1].same_as) in old
                        else None,
                        planned[number - 1],
                    )
                }
                checked.problems.extend(
                    real_photo_first_problems(planned, checking=photo_asked, reused=reused_views)
                )
                checked.problems.extend(
                    self._clothes_ad_problems(job, old, kept, by_number, planned_scenes)
                )
                checked.problems.extend(
                    problem
                    for number in sorted(new - self._saved_without_photo_this_way)
                    if (problem := photo_this_way_problem(planned[number - 1], number))
                )
            checked.problems.extend(
                unknown_owner_videos(
                    call,
                    {
                        number: getattr(scene, "owner_video", None)
                        for number, scene in enumerate(self.scenes, 1)
                    },
                )
            )
            if own_length_advice:
                checked.warnings.append(own_length_advice)
            key_moment = self._key_moment(job, kept, checked, key_moment)
            face = self._key_moment_face(job, kept, key_moment, cast, key_moment_face)
            action = (
                (key_moment_action or "").strip()
                or job.key_moment_action
                or _chosen_key_moment_action(chosen)
            )
            if needs_watch:
                checked.warnings.append(page_video_watch.READ_THE_WATCH)
            checked.problems.extend(
                side_review.problems(
                    job,
                    ((number, planned_scenes[number - 1]) for number in sorted(new)),
                    drawing_references,
                )
            )
            if not checked.problems:
                Scene.objects.filter(pk__in=[kept[number].pk for number in reused_views]).update(
                    reused_product_view=True
                )
                return self._save(
                    call,
                    job,
                    checked,
                    old,
                    kept,
                    target,
                    planned_scenes=planned_scenes,
                    originals=originals,
                    idea=idea,
                    cast=cast,
                    key_moment=key_moment,
                    key_moment_action=action,
                    key_moment_face=face,
                    detail=detail,
                    side_review=side_review,
                )
        report = "the plan has problems:\n- " + "\n- ".join(checked.problems)
        if checked.length_finding:
            report += "\n" + checked.length_finding
        raise Refused(report)

    def _clothes_ad_problems(
        self,
        job: Job,
        old: dict[int, Scene],
        kept: dict[int, Scene],
        library: dict[int, LibraryEntry],
        planned_scenes: Sequence[ReplannedScene],
    ) -> list[str]:
        """The boxes a clothes ad's shots still owe. A shot that now shows something else says
        them again: what it took from its earlier scene was said about another shot."""
        as_sent: list[ScenePlan] = []
        asked = set()
        for number, scene in enumerate(planned_scenes, 1):
            if number in kept:
                if getattr(scene, "ends_on_end_picture", None) is not None:
                    asked.add(number)
            else:
                earlier = old.get(scene.same_as) if scene.same_as is not None else None
                before = _readable_plan(earlier, library) if earlier is not None else None
                if plan_edits.needs_clothes_ad_boxes(before, scene):
                    asked.add(number)
                if before is not None and plan_edits.changed_product_view(before, scene):
                    scene = scene.model_copy(update=self._inherited_boxes.get(number, {}))
            as_sent.append(scene)
        return clothes_ad_shot_problems(job, as_sent, checking=asked)

    def _key_moment(
        self, job: Job, kept: dict[int, Scene], checked: CheckedPlan, proposed: int | None
    ) -> int | None:
        if proposed is not None:
            if 1 <= proposed <= len(self.scenes):
                return proposed
            if not self.scenes:
                checked.problems.append("Add a scene and choose it as the key moment.")
                return None
            choices = (
                "scene 1" if len(self.scenes) == 1 else f"a scene from 1 to {len(self.scenes)}"
            )
            checked.problems.append(f"Key moment: Choose {choices} in this plan.")
        else:
            for number, scene in kept.items():
                if scene.pk == job.key_moment_id:
                    return number
            filmed = [
                number for number, scene in enumerate(self.scenes, 1) if scene.on_screen != "text"
            ]
            if filmed or self.scenes:
                chosen = filmed[-1] if filmed else len(self.scenes)
                last = "last filmed scene" if filmed else "last scene"
                self._changed.append(
                    f"No key moment was given, so scene {chosen}, the {last}, is it."
                )
                return chosen
            checked.problems.append("Add a scene and choose it as the key moment.")
        return None

    def _key_moment_face(
        self,
        job: Job,
        kept: dict[int, Scene],
        key_moment: int | None,
        cast: list[CastMember],
        face: str | None,
    ) -> str:
        """The face to save. One that can't be used is left out and the answer says so."""
        answer = job.chosen_plan or {}
        idea = answer.get("idea")
        if (
            not answer.get("owner_idea")
            and isinstance(idea, dict)
            and face_kind(idea) not in (None, "face_in_view")
        ):
            if face is not None:
                self._changed.append(FACE_LEFT_OUT)
            return ""
        if key_moment is None:
            return ""
        earlier = kept.get(key_moment)
        scene = self.scenes[key_moment - 1]
        people = (scene.people or []) if isinstance(scene, _StoredReplannedScene) else []
        if (
            face is None
            and earlier is not None
            and earlier.pk == job.key_moment_id
            and job.key_moment_face in people
        ):
            face = job.key_moment_face
        if face is None:
            return ""
        if face not in {member.name for member in cast}:
            self._changed.append(f"The key-moment face {face!r} is not a cast member: left out.")
            return ""
        if scene.on_screen == "text":
            self._changed.append("The key-moment scene is text-only, so its face was left out.")
            return ""
        if face not in people:
            self._changed.append(
                f"The key-moment scene does not list {face!r} in its people, "
                "so its face was left out."
            )
            return ""
        return face

    def _scenes_to_keep(
        self,
        job: Job,
        old: dict[int, Scene],
        checked: CheckedPlan,
        library: dict[int, LibraryEntry],
        planned_scenes: Sequence[ReplannedScene],
        *,
        cast: list[CastMember] | None,
    ) -> dict[int, Scene]:
        """Find the exact old rows that can fill positions in the new plan."""
        kept = {}
        used = set()
        product_changed = (
            checked.product_option != job.product_option
            or colours.entry(self.product_colour or "") != job.product_colour
            or list(dict.fromkeys(self.product_photos)) != job.product_photos
        )
        proposed_voice = work.voice_description(
            self.voice or "", self.person.gender if self.person else ""
        )
        for number, requested in enumerate(planned_scenes, 1):
            same_as = requested.same_as
            if same_as is None:
                continue
            previous = old.get(same_as)
            if previous is None:
                self._cannot_keep(
                    checked, requested, number, f"There was no scene {same_as} to keep."
                )
                continue
            if same_as in used:
                self._cannot_keep(
                    checked, requested, number, f"Earlier scene {same_as} can be kept only once."
                )
                continue
            used.add(same_as)
            existing = _readable_plan(previous, library)
            if existing is None:
                self._cannot_keep(
                    checked,
                    requested,
                    number,
                    f"Earlier scene {same_as}'s saved plan does not say enough to confirm these "
                    "choices. Write it as a new scene.",
                )
                continue
            fields = existing.model_dump()
            proposed = requested.model_dump() | {"line": requested.line or None}
            changed = [
                description for name, description in _SAME_FIELDS if proposed[name] != fields[name]
            ]
            if isinstance(requested, _StoredReplannedScene):
                if (
                    requested.product_setting
                    and requested.product_setting != previous.product_setting
                ):
                    changed.append("the product setting")
                if (
                    requested.distance
                    and requested.distance != previous.distance
                    # Where no footage depends on it, _save writes it on the kept scene.
                    and not previous.keeps_footage_at_any_distance(
                        requested.ends_on_end_picture, requested.saved_person_in_shot
                    )
                ):
                    changed.append("the shot distance")
                if requested.photo_this_way is not None and (
                    requested.photo_this_way
                    != photo_showing_shot_saved(previous.planned_product_photo)
                ):
                    changed.append("the photo showing the product this way")
                if (requested.owner_asked_for or "") != previous.owner_asked_for:
                    changed.append("the owner's request for the shot")
            if cast is not None and isinstance(requested, _StoredReplannedScene):
                if requested.people != ad_cast.visible(previous):
                    changed.append("the people on screen")
                earlier_speaker = ad_cast.speaker(previous)
                if requested.speaker != (earlier_speaker.name if earlier_speaker else ""):
                    changed.append("the speaker")
            elif requested.sound != "music" and proposed_voice != work.voice_words(job):
                changed.append("the ad's voice")
            if (
                requested.saved_person_in_shot
                and self.person is not None
                and (
                    self.person.looks != job.person_looks or self.person.gender != job.person_gender
                )
            ):
                changed.append("the ad's saved person")
            if requested.on_screen != "text" and product_changed:
                changed.append("the ad's product choices")
            if changed:
                # A kept clip plays its kept stretch whatever the planned seconds (ADR 0028).
                length = (
                    " To change how long a kept clip plays, keep the scene and choose its "
                    "part with set_cut_windows."
                    if changed == ["the scene length"] and previous.on_screen != "text"
                    else ""
                )
                self._cannot_keep(
                    checked,
                    requested,
                    number,
                    f"It is different from earlier scene {same_as} in {', '.join(changed)}. "
                    f"Leave same_as empty to make it as a new scene.{length}",
                )
                continue
            kept[number] = previous
        return kept

    def _cannot_keep(
        self, checked: CheckedPlan, requested: ReplannedScene, number: int, text: str
    ) -> None:
        if not isinstance(requested, _StoredReplannedScene):
            checked.problems.append(f"Scene {number}: {text}")
        else:
            checked.warnings.append(f"Scene {number}: {text} Saved as a new scene.")

    def _save(
        self,
        call: ToolCall,
        job: Job,
        checked: CheckedPlan,
        old: dict[int, Scene],
        kept: dict[int, Scene],
        target: int | None,
        *,
        planned_scenes: Sequence[ReplannedScene],
        originals: set[int],
        idea: str | None,
        cast: list[CastMember] | None,
        key_moment: int | None,
        key_moment_action: str,
        key_moment_face: str,
        detail: dict[str, Any] | None,
        side_review: SideReview,
    ) -> str:
        removed = [scene for scene in old.values() if scene not in kept.values()]
        plan_edits.take_out(job, removed)
        # New rows go beyond all old and final numbers until the cards and scenes move
        # together into their new order.
        offset = max([len(self.scenes), *old]) if old else 0
        new_numbers = [number for number in range(1, len(self.scenes) + 1) if number not in kept]
        to_save = []
        for number in new_numbers:
            planned = planned_scenes[number - 1]
            if isinstance(planned, _StoredReplannedScene) and not planned.purpose and planned.shows:
                self._changed.append(f"Scene {number} had no purpose, so its shows words are used.")
            if number in self._inherited_photo_this_way:
                planned, note = normalize_photo_this_way(job, planned, number, originals)
                if note:
                    self._changed.append(note)
            to_save.append(new_scene(job, offset + number, planned, checked.paths[number - 1]))
        new = Scene.objects.bulk_create(to_save)
        new_end_picture_answers: list[int] = []
        by_position = kept | dict(zip(new_numbers, new, strict=True))
        if old:
            plan_edits.renumber(
                job,
                [by_position[number] for number in range(1, len(self.scenes) + 1)],
            )
            # The old rows keep their filming snapshots. The verified length can be saved
            # on its own, so the legacy length rewrite won't run on the checked new plan.
            legacy = []
            new_purposes = []
            revised_product_motion = []
            revised_boxes = []
            for number, scene in kept.items():
                planned = self.scenes[number - 1]
                if scene.seconds is None:
                    scene.seconds = planned.seconds
                    legacy.append(scene)
                if isinstance(planned, _StoredReplannedScene) and not scene.purpose:
                    scene.purpose = planned.purpose or scene.shows
                    new_purposes.append(scene)
                    if not planned.purpose and scene.shows:
                        self._changed.append(
                            f"Scene {number} had no purpose, so its shows words are used."
                        )
                if scene.product_motion != (planned.product_motion or ""):
                    scene.product_motion = planned.product_motion or ""
                    revised_product_motion.append(scene)
                said = planned_scenes[number - 1]
                if isinstance(said, _StoredReplannedScene) and said.ends_on_end_picture:
                    # _scenes_to_keep let through only a distance the kept footage allows.
                    if scene.ends_on_end_picture != said.ends_on_end_picture:
                        new_end_picture_answers.append(number)
                    scene.ends_on_end_picture = said.ends_on_end_picture
                    scene.distance = said.distance or scene.distance
                    revised_boxes.append(scene)
            Scene.objects.bulk_update(legacy, ["seconds"])
            Scene.objects.bulk_update(new_purposes, ["purpose"])
            Scene.objects.bulk_update(revised_product_motion, ["product_motion"])
            Scene.objects.bulk_update(revised_boxes, ["ends_on_end_picture", "distance"])
        if cast is None:
            job.person_gender = self.person.gender if self.person else ""
            job.person_looks = self.person.looks if self.person else ""
            job.person_voice = self.voice or ""
        job.music_mood = self.music_mood
        job.look = self.look or ""
        job.product_option = checked.product_option
        job.product_colour = colours.entry(self.product_colour or "")
        if idea is not None and len(job.product_colour) > 100:
            job.product_colour = ""
        job.product_photos = list(dict.fromkeys(self.product_photos))
        job.target_seconds = target
        job.status = Job.Status.PLANNED
        if detail is not None:
            for number in self._inherited_hands.intersection(new_numbers):
                same_as = self.scenes[number - 1].same_as
                if (
                    same_as is not None
                    and (previous := old.get(same_as)) is not None
                    and any(
                        getattr(previous, name) != getattr(by_position[number], name)
                        for name in plan_edits.PICTURE_CONTENT_FIELDS
                    )
                ):
                    detail["scenes"][number - 1]["hands"] = None
            job.chosen_plan = (job.chosen_plan or {}) | {PLAN_DETAIL: detail}
        updated = [
            "chosen_plan",
            "person_gender",
            "person_looks",
            "person_voice",
            "music_mood",
            "look",
            "product_option",
            "product_colour",
            "product_photos",
            "target_seconds",
            "status",
        ]
        key_scene = None
        if idea is not None:
            assert key_moment is not None
            key_scene = by_position[key_moment]
            if old and key_scene.pk != job.key_moment_id and key_scene.kind != Scene.Kind.TEXT:
                key_scene.key_moment_seconds = {"required": True}
                key_scene.save(update_fields=["key_moment_seconds"])
            job.idea = idea
            job.key_moment = key_scene
            job.key_moment_action = key_moment_action
            job.key_moment_face = key_moment_face
            updated.extend(("idea", "key_moment", "key_moment_action", "key_moment_face"))
        if cast is not None:
            job.cast = [member.model_dump(exclude_defaults=True) for member in cast]
            updated.append("cast")
        job.save(update_fields=updated)
        plan_edits.remember_video_scene_count(job)
        total = sum(scene.seconds for scene in self.scenes if scene.seconds is not None)
        count = len(self.scenes)
        scenes = "scene" if count == 1 else "scenes"
        result = f"Saved {count} {scenes} with a total scene length of {total:g} seconds."
        if self._story:
            result += f"\nThe story you wrote for this plan: {self._story}"
        # A rewrite after the owner wrote is marked as a replan; it is made without a new go
        # when it is the change the owner asked for.
        owner_asked = bool(old) and owner_wrote_since_first_plan(job, call.session)
        if self._changed:
            result += "\nCode changed: " + " ".join(self._changed)
        if old:
            result += "\n" + _replan_result(kept, new_numbers, removed)
        if owner_asked:
            call.asked_about = REPLAN_GO
        if self._own_length is not None:
            result += f"\nThe ad runs {target} seconds, including the end card."
        elif target is not None and (old or self.target_seconds is not None):
            result += f"\nThe ad's target is {target} seconds, including the end card."
        if checked.length_finding:
            result += (
                f"\n{checked.length_finding} Adjust the plan or tell the owner its length "
                "before making the ad."
            )
        if key_scene is not None:
            assert key_moment is not None
            result += advice(checked.warnings)
            purpose = " ".join(key_scene.purpose.split())
            result += (
                f"\nKey moment: scene {key_moment} ({purpose}). "
                "Keep it on screen long enough for the feeling to land."
            )
            if key_moment_action:
                result += f"\nWhat happens: {' '.join(key_moment_action.split())}"
            result += (
                (
                    "\n\nIf this rewrite is the change the owner asked for, it needs no second "
                    "go: tell them the new plan in a few lines (what changed, the length) and, in "
                    "this same turn, run the planning checks, make only what is still needed, "
                    "then join. If you rewrote it for a reason the owner didn't ask for and "
                    "can't tell whether they want it, ask them one short question first. "
                    if owner_asked
                    else "\n\nThe owner already gave the go on the Ideas card, so this plan "
                    "needs no second go. Tell the owner the plan in a few lines and, in this "
                    "same turn, run the planning checks. "
                )
                + "When ready, start the music and any cast photos still needed. When a picture "
                "needs a cast photo, start it once that photo is ready."
            )
        if self._container_advice:
            result += CONTAINER_ADVICE
        result += _worn_clothes_advice(job)
        result += self._words_advice
        if old:
            result += whole_ad_reminder(call, job, saving_replan=True)
        for scene in job.scenes.filter(number__in=new_end_picture_answers).order_by("number"):
            result += end_picture_changed(scene)
        # The saved plan and the reply belong to the same checkpoint, even if the
        # worker stops before the loop marks the call finished.
        result = with_before_pictures(
            result,
            job,
            new_numbers,
            planned_numbers=new_numbers
            if call.form_version >= real_pictures.PLAN_GUIDANCE_VERSION
            else (),
        )
        result += side_review.feedback(job, saved=True)
        call.result = result
        call.answer = "made"
        call.save(update_fields=["result", "answer", "asked_about"])
        return result


PER_SHOT_PLACE = "per shot:"
# What the place is called in the look: the ad's one place, or what every shot keeps.
ONE_PLACE_LABEL = "Place"
EVERY_SHOT_LABEL = "Every shot keeps"
_PLAN_DETAIL_BOXES = ("story", "message", "place", "riskiest_shot", "clip_look")
_CONTAINER_BOX = "product_container"
OWNER_SIZE_BOX = (
    "The product's longest side in millimetres, as the owner gave it. A tap on the "
    "suggested size on the Ideas card counts as their answer. Leave null if they gave no size."
)
CONTAINER_ADVICE = (
    "\n\nThis plan says a container holds or hides the product, so two facts about the "
    "models matter for it:\n"
    "- Size: the picture model knows no sizes, so a container drawn without one often comes "
    "out too small or too big for the product inside. Work out a size that fits the product's "
    "real size, and give it in the real_size box of every draw_scene_picture call whose "
    "picture shows the container, compared with the person holding it.\n"
    "- Starting picture: the video model makes up whatever the starting picture doesn't "
    "show, so a container that first comes into view in the middle of a clip gets a size and "
    "look nobody chose. Start every shot that shows the container with it already in the "
    "starting picture."
)

TRY_ON_ADVICE = (
    "\n\nThis plan is a try-on, so one fact about the picture model matters for it: it draws "
    "each starting picture on its own, so the same clothes can come out longer or shorter from "
    "shot to shot. Read in the shop's photos where the clothes end on the body (the hem, the "
    "sleeves, the legs), and say it in the same words in every picture request that shows them "
    "worn, such as 'the hem ends at mid-thigh, the sleeves end at the wrist'."
)

CLOTHES_AD_ADVICE = (
    "\n\n"
    "This plan is the clothes ad, so two facts about the picture model matter for it. It draws "
    "each starting picture on its own, so the same clothes can come out longer or shorter from "
    "shot to shot: read in the shop's photos where the clothes end on the body (the hem, the "
    "sleeves, the legs), and say it in the same words in every picture request that shows them "
    "worn, such as 'the hem ends at mid-thigh, the sleeves end at the wrist'. And it draws the "
    "rest of the person afresh too, so across places the hair, the shoes and whatever else they "
    "wear with the piece can change: describe those once, in plain words, and repeat the same "
    "words in every picture request. In each request say what the person is in the middle of "
    "doing and where they are heading, with the head up and the eyes on that, off to one side of "
    "the camera. A close shot of a detail is the exception, also to the advice on drawing a "
    "person in the middle of an action: say that the person stands there, both feet flat on the "
    "ground when they show, with the body under the detail facing the camera. There a still body "
    "facing front is what the shot needs. The video model finishes what a picture starts, so one "
    "drawn in the middle of a step turns the detail away."
)


def _worn_clothes_advice(job: Job) -> str:
    """The tip for a plan made from the clothes ad or a try-on."""
    if makes_clothes_ad(job):
        return CLOTHES_AD_ADVICE
    return TRY_ON_ADVICE if is_try_on((job.chosen_plan or {}).get("idea")) else ""


class _PlanMessage(BaseModel):
    # The model's strict schema requires these boxes. Archived plans can omit them.
    story: str = Field(
        default="",
        description="Write the whole ad first, in your own words and as long as it needs, "
        "second by second. Start from the story you wrote for the chosen idea. For each "
        "stretch of seconds, describe what is seen, what every person and every hand in "
        "frame is doing, and what the viewer understands at that point. The boxes after "
        "this one sum up what you write here.",
    )
    message: str = Field(
        default="",
        description="The one sentence a stranger should understand and feel "
        "after watching this ad with the sound off. Build it on what the buyer wants and now "
        "has. What is special about this item is why the viewer believes it. Say what the "
        "viewer takes away rather than repeating the idea's boxes.",
    )
    place: str = Field(
        default="",
        description="The one place and light the whole ad happens in, in a few words (a room, "
        "a time of day). The app adds it to every drawn picture request with the look, so the "
        "shots match. A story that stays in one place reads as continuous. A story that moves to "
        "another place on purpose, and an ad with no story to keep continuous, such as product "
        f"shots only, write '{PER_SHOT_PLACE}' followed by the colours and "
        "warmth of light every shot keeps; then each scene's product_setting names its own "
        "setting, and the app adds no one place to the picture requests. In a story that moves, "
        "each scene's shows and picture request then name its own place and what makes it look "
        "different from the other one. When the product is what changes the light, or how the "
        "whole room or person looks, between the start and the end (a blind that lets the "
        f"morning in), write '{LIGHT_PER_SHOT}' followed by the place and the colours every shot "
        "keeps, and leave out the light or look that changes. Each scene's product_setting then "
        "names its own light and look in that same place: before the product, without what it "
        "gives; after, changed by it. The app adds no shared light to the picture requests, so a "
        "scene that does not name its light gets one nobody chose. In a story that also moves, "
        "use the same words and leave the place out too. Most products change neither, and one "
        "place and one light for the whole ad keeps those shots continuous.",
    )
    riskiest_shot: str = Field(
        default="",
        description="The scene the picture or video model is most likely to get wrong, why, "
        'and what is filmed instead if it fails twice. "none" when no shot is risky.',
    )
    product_container: Literal["yes", "no"] | None = Field(
        default=None,
        description="yes when a gift box, bag, wrapping or other container holds or hides the "
        "product in any shot of this ad, also when it is the product's own bag or case used "
        "that way; no otherwise. A yes adds what the picture and video models need to draw "
        "the container to this tool's answer.",
    )
    look: AdLook | None = Field(
        default=None,
        description="In one or two sentences, describe the light, place, colours and movement "
        "that fit the ad's feeling and product. The app adds the look to every drawn picture "
        "request and shows it with the words page. The video model never receives it. When "
        f"the place box says '{PER_SHOT_PLACE}', leave the place out of the look. When it "
        f"says '{LIGHT_PER_SHOT}', leave out the light or look the product changes.",
    )
    clip_look: str = Field(
        default="",
        description="One sentence on the camera, light, colour and texture all clips of this "
        "ad share, so the shots cut together. Code adds it word for word to the end of the "
        "shot description in every clip request. When the place box says "
        f"'{LIGHT_PER_SHOT}', leave out the light or look the product changes: each clip's own "
        "description gives it. Leave it blank on a replan to keep it, except when the place box "
        "changes to that: then write it again without that light or look.",
    )


class OneAgentWritePlan(_PlanTarget, AdPlanChoices, _PlanMessage):
    """Save a new plan or replan the ad. Tell the whole ad second by second in `story` first,
    then give its message, idea and each scene. Saving a plan does not make anything.
    A replan waits until no scene is being made."""

    name = "write_plan"
    form_version = real_pictures.PLAN_GUIDANCE_VERSION
    owner_longest_side_mm: float | None = Field(default=None, description=OWNER_SIZE_BOX)
    music_mood: str = Field(description=MUSIC_FROM_FEELING)
    idea: PlanWords = Field(
        description="The ad's idea in one sentence, in your own words. Name who is on screen "
        "and the feeling the ad leaves with the viewer. Follow the idea the owner chose."
    )
    key_moment: int | None = Field(
        default=None,
        description="The number in this plan of the scene where the feeling lands. Give it in a "
        "first plan or when replacing the previous key moment. "
        "On a replan, leave it null to keep the same scene using same_as.",
    )
    key_moment_action: PlanWords | None = Field(
        default=None,
        description="What happens on screen in that scene when the feeling lands, and who "
        "does it. Shown emotion is where the video model looks most fake, so the plan shows it "
        "as little as the story needs, usually here and small, unless the owner asked for "
        "more. Leave it null to keep the saved words or use the chosen idea's key moment "
        "when none has been saved.",
    )
    key_moment_face: CastName | None = Field(
        default=None,
        description="When a person carries the feeling at the key moment, whose face stays in "
        "view then. Name a cast member listed in that scene's people. Usually given when the "
        "chosen idea's face_on_screen box says face_in_view. Leave it null for "
        "people_without_face or no_one, or when the owner asks to hide faces. On a replan, "
        "null keeps the saved name if the same scene still lists that person.",
    )
    scenes: list[OneAgentReplannedScene] = Field(
        description="At least one scene, in the order they play."
    )
    cast: list[PlannedCastMember] = Field(
        default_factory=list,
        description="The named people in the ad. To change a person who already has a portrait "
        "or a filmed clip, use remake_person.",
    )

    @model_validator(mode="before")
    @classmethod
    def _from_earlier_plan(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        value = value.copy()
        # Archived tool calls can include the retired self-check boxes.
        value.pop("added", None)
        value.pop("cut", None)
        person = value.pop("person", None)
        voice = value.pop("voice", None)
        if "cast" not in value and (isinstance(person, dict) or voice):
            value["cast"] = [
                {
                    "name": EARLIER_PRESENTER,
                    "looks": "",
                    "gender": "woman",
                    **(person if isinstance(person, dict) else {}),
                    "voice": voice or "",
                }
            ]
            if isinstance(scenes := value.get("scenes"), list):
                value["scenes"] = [
                    scene | {"speaker": EARLIER_PRESENTER}
                    if isinstance(scene, dict)
                    and scene.get("line")
                    and not scene.get("speaker")
                    and not scene.get("text_only")
                    else scene
                    for scene in scenes
                ]
        return value

    def run(self, call: ToolCall) -> str:
        job = _with_its_page(call, "the ad is planned from it", ad=self.ad)
        # The free ad limit (spec #1535): stop before waiting on the page's video.
        if _first_plan(job) and job.session is not None:
            limit = ad_limit.state(job.session)
            if limit is not None and limit.left <= 0:
                return _stopped(call, job.session)
        needs_watch = not job.scenes.exists() and page_video_watch.plan_needs_new_video_evidence(
            job, call.created_at
        )
        page_customer_photos.wait_for_run(job)
        try:
            return self._save_counted(call, job, needs_watch=needs_watch)
        except ad_limit.LimitReached:
            assert job.session is not None
            return _stopped(call, job.session)

    def _save_counted(self, call: ToolCall, job: Job, *, needs_watch: bool) -> str:
        """Save the plan. The first plan of an ad no Ideas card or take counted is counted
        under the free ad limit, or refused with ad_limit.LimitReached when none is left; a
        re-plan of an ad that has scenes is a fix and is never checked."""
        side_review = SideReview(through=call.read_up_to)

        def save() -> str:
            # Keep the plan, any size the owner gave and the checkpoint together.
            with transaction.atomic():
                locked = Job.with_dropped.select_for_update().get(pk=job.pk)
                _check_ad_can_work(call, locked)
                if _first_plan(locked):
                    ad_limit.count(locked)
                earlier = _earlier_choices(locked)
                detail = None if restoring_archived_plan() else self._plan_detail(locked, earlier)
                look = (
                    self.look if detail is None else _look_with_place(self.look or "", self.place)
                )
                result = self._save_plan(
                    call,
                    locked,
                    earlier,
                    needs_watch=needs_watch,
                    look=look,
                    detail=detail,
                    side_review=side_review,
                )
                if self.owner_longest_side_mm is not None:
                    Product.objects.filter(pk=locked.product_id).update(
                        longest_side_mm=self.owner_longest_side_mm,
                        longest_side_from=tiny_product.FROM_OWNER,
                    )
                return result

        try:
            return side_review.run(save)
        except Refused as refused:
            if feedback := side_review.feedback(job, saved=False):
                raise Refused(str(refused) + feedback) from None
            raise

    def _plan_detail(self, job: Job, earlier_choices: dict[int, dict[str, Any]]) -> dict[str, Any]:
        detail = {box: getattr(self, box).strip() for box in _PLAN_DETAIL_BOXES}
        for box, words in detail.items():
            if box not in {"story", "clip_look"} and not words:
                raise Refused(f"the {box} box is blank.")
        if self.product_container is None:
            raise Refused(f"the {_CONTAINER_BOX} box is blank.")
        detail[_CONTAINER_BOX] = self.product_container
        previous = (job.chosen_plan or {}).get(PLAN_DETAIL) or {}
        clip_look = detail.pop("clip_look") or previous.get("clip_look")
        if clip_look:
            detail["clip_look"] = str(clip_look)
        earlier = previous.get("scenes") or []
        scenes = []
        for number, scene in enumerate(self.scenes, 1):
            before = (
                earlier[scene.same_as - 1]
                if scene.same_as is not None
                and scene.same_as in earlier_choices
                and 0 < scene.same_as <= len(earlier)
                else {}
            )
            boxes: dict[str, str | None] = {
                box: getattr(scene, box).strip() or (before.get(box) or "").strip()
                for box in PLAN_SCENE_BOXES
            }
            if boxes["hands"] == "" and before.get("hands", "") is None:
                # A previously edited picture plan has no reliable hands description to keep.
                boxes["hands"] = None
            for box, words in boxes.items():
                if words == "":
                    raise Refused(f"Scene {number}: the {box} box is blank.")
            scenes.append(boxes)
        return {**detail, "scenes": scenes}

    def _save_plan(
        self,
        call: ToolCall,
        job: Job,
        earlier: dict[int, dict[str, Any]],
        *,
        needs_watch: bool,
        look: str | None,
        detail: dict[str, Any] | None,
        side_review: SideReview,
    ) -> str:
        changed: list[str] = []
        scenes: list[_StoredReplannedScene] = []
        inherited_photo_this_way = set()
        inherited_boxes = {
            number: {box: None for box in CLOTHES_AD_BOXES if getattr(scene, box) is None}
            for number, scene in enumerate(self.scenes, 1)
            if scene.same_as is not None
        }
        for number, scene in enumerate(self.scenes, 1):
            saved = earlier.get(scene.same_as) if scene.same_as is not None else None
            if saved is not None:
                # A kept scene retains its owner quote and permissions on the original row.
                if scene.photo_this_way is None and saved.get("photo_this_way") is not None:
                    inherited_photo_this_way.add(number)
                scene = scene.kept_from(saved)
            elif scene.same_as is not None and scene.seconds is None:
                # Nothing readable to keep, so the scene needs its length like a new scene.
                raise Refused(
                    f"Scene {number}: earlier scene {scene.same_as} can't be kept as it "
                    "was, so give its seconds."
                )
            scenes.append(scene.for_replan())
        normalized = _SavedPlan.model_validate(
            self.model_dump(
                exclude={
                    "idea",
                    "scenes",
                    "cast",
                    "key_moment",
                    "key_moment_action",
                    "key_moment_face",
                    "owner_longest_side_mm",
                    *_PLAN_DETAIL_BOXES,
                    _CONTAINER_BOX,
                }
            )
            | {"scenes": scenes, "look": look}
        )
        normalized._changed = changed
        normalized._inherited_photo_this_way = inherited_photo_this_way
        normalized._inherited_boxes = inherited_boxes
        normalized._inherited_hands = {
            number
            for number, scene in enumerate(self.scenes, 1)
            if scene.same_as is not None and not scene.hands.strip()
        }
        normalized._saved_without_photo_this_way = {
            number
            for number, scene in enumerate(self.scenes, 1)
            if scene.saved_without_photo_this_way()
        }
        normalized._story = self.story.strip()
        normalized._container_advice = self.product_container == "yes"
        if detail is not None:
            normalized._words_advice = plan_words.room_for_words(
                [scene["words_on_screen"] for scene in detail["scenes"]]
            )
        return normalized.save_plan(
            call,
            job,
            idea=self.idea,
            cast=_tidied_cast(self.cast, changed),
            key_moment=self.key_moment,
            key_moment_action=self.key_moment_action,
            key_moment_face=self.key_moment_face,
            needs_watch=needs_watch,
            detail=detail,
            side_review=side_review,
        )


def _stopped(call: ToolCall, session: Session) -> str:
    """Tell the owner and the Producer the free ad limit stopped this plan, and keep the answer
    on the call so a retried call tells the owner once."""
    call.refresh_from_db(fields=["result"])
    if call.result == free_ads.STOPPED:
        return call.result
    result = free_ads.stopped(session)
    ToolCall.objects.filter(pk=call.pk).update(result=result)
    return result


def _first_plan(job: Job) -> bool:
    """Whether saving a plan for `job` starts it: it has no scene yet, removed ones included,
    and was neither counted under the free ad limit nor picked (an ad picked before the limit
    was turned on, or copied from another chat, doesn't count)."""
    return (
        job.counted_at is None
        and job.picked_at is None
        and not Scene.with_removed.filter(job=job).exists()
    )


def _look_with_place(look: str, place: str) -> str:
    place = place.strip().rstrip(".").rstrip()
    label = ONE_PLACE_LABEL
    for own in (PER_SHOT_PLACE, LIGHT_PER_SHOT):
        if place.casefold().startswith(own):
            place = place[len(own) :].strip()
            label = EVERY_SHOT_LABEL
            break
    if not place or place.casefold() in look.casefold():
        return look
    return f"{look} {label}: {place}.".strip()


def _chosen_idea_words(chosen: dict[str, Any]) -> str:
    if isinstance(owner := chosen.get("owner_idea"), str) and owner.strip():
        return owner
    if isinstance(idea := chosen.get("idea"), dict):
        return ": ".join(str(words) for key in ("title", "built_on") if (words := idea.get(key)))
    return ""


def _chosen_key_moment_action(chosen: dict[str, Any]) -> str:
    idea = chosen.get("idea")
    if isinstance(idea, dict) and isinstance(action := idea.get("key_moment"), str):
        return action.strip()
    return ""


_DECADES = {
    1: "teens",
    2: "twenties",
    3: "thirties",
    4: "forties",
    5: "fifties",
    6: "sixties",
    7: "seventies",
    8: "eighties",
    9: "nineties",
}


def _age_in_words(age: str) -> str:
    """An age given as a number, such as "28", as the decade words the picture prompt reads."""
    digits = age.strip()
    if len(digits) != 2 or not digits.isdecimal():
        return age
    years = int(digits)
    decade = _DECADES.get(years // 10) if years >= 13 else None
    if decade is None:
        return age
    part = years % 10
    return f"{'early' if part <= 3 else 'mid' if part <= 6 else 'late'} {decade}"


def _tidied_cast(cast: Sequence[PlannedCastMember], changed: list[str]) -> list[CastMember]:
    """The cast with harmless slips fixed; each fix is added to `changed`."""
    tidy = []
    for member in cast:
        update: dict[str, Any] = {}
        if (age := _age_in_words(member.age)) != member.age:
            update["age"] = age
            changed.append(f'"{member.name}" is {age}, from the age {member.age}.')
        if member.worn_photo is not None and not member.wears_product:
            update["wears_product"] = True
            changed.append(f'"{member.name}" has a worn photo, so they wear the product.')
        tidy.append(CastMember.model_validate(member.model_dump() | update))
    return tidy


def _earlier_choices(job: Job) -> dict[int, dict[str, Any]]:
    """Each saved scene's choices in the boxes of the one-agent scene form."""
    library = {item.number: item for item in library_of(job)}
    choices = {}
    for previous in job.scenes.all():
        existing = _readable_plan(previous, library)
        if existing is None:
            # Too little is saved to keep it; the replan reports that as before.
            continue
        speaker = ad_cast.speaker(previous)
        choices[previous.number] = {
            "shows": existing.shows,
            "people": ad_cast.visible(previous),
            "speaker": speaker.name if speaker else None,
            "line": existing.line,
            "seconds": existing.seconds,
            "start_photo": existing.start_photo,
            "text_only": existing.on_screen == "text",
            "product_motion": previous.product_motion or None,
            "product_setting": previous.product_setting,
            "distance": previous.distance or None,
            "ends_on_end_picture": previous.ends_on_end_picture or None,
            "photo_showing_shot": photo_showing_shot_saved(previous.photo_showing_shot),
            "photo_this_way": photo_showing_shot_saved(previous.planned_product_photo),
            "draw_reason": previous.draw_reason,
            "owner_asked_for": previous.owner_asked_for,
            "owner_video": previous.owner_video,
        }
    return choices


def _readable_plan(scene: Scene, library: dict[int, LibraryEntry]) -> ScenePlan | None:
    """A saved scene's plan in the form's shape, or None when too little is saved."""
    return plan_edits.scene_plan(scene) if scene.on_screen else _old_scene_plan(scene, library)


def _old_scene_plan(scene: Scene, library: dict[int, LibraryEntry]) -> ScenePlan | None:
    """Express earlier plans in the present form only where their choices can be read."""
    if scene.kind == Scene.Kind.TALKING and scene.line:
        try:
            seconds = h3_clip_seconds(len(scene.line.split()))
        except ValueError:
            return None
        return ScenePlan(
            on_screen="talking",
            starts_from="drawn",
            sound="speaking",
            shows=scene.shows or "The presenter speaks to camera.",
            seconds=seconds,
            saved_person_in_shot=True,
            line=scene.line,
        )
    saved = scene.silent or {}
    if scene.kind != Scene.Kind.SILENT or saved.get("start") != "real photo":
        return None
    photo, planned_length = saved.get("photo"), saved.get("seconds")
    if not isinstance(photo, int) or not isinstance(planned_length, (float, int)):
        return None
    source = library.get(photo)
    if source is None or source.alone != "yes":
        # A face label cannot tell a product-only shot from one showing someone's hands.
        return None
    return ScenePlan(
        on_screen="product",
        starts_from="real_photo",
        sound="music",
        shows=scene.shows,
        seconds=planned_length,
        start_photo=photo,
        saved_person_in_shot=False,
    )


def _replan_result(kept: dict[int, Scene], new_numbers: list[int], removed: list[Scene]) -> str:
    lines = [
        f"Scene {number} kept earlier scene {scene.number} and its versions."
        for number, scene in kept.items()
    ]
    lines.extend(f"Scene {number} is new and needs making." for number in new_numbers)
    if removed:
        numbers = ", ".join(str(scene.number) for scene in removed)
        noun = "scene" if len(removed) == 1 else "scenes"
        lines.append(f"Took earlier {noun} {numbers} out of the plan.")
    return "\n".join(lines)
