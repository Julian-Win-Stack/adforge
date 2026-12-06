"""The Producer's tool for saving a checked plan."""

from collections.abc import Sequence
from typing import Any, ClassVar

from django.db import transaction
from pydantic import Field, PrivateAttr, StrictInt, field_validator, model_validator

from jobs import cast as ad_cast
from jobs import colours, library_items, pace, plan_edits, product_options, stale, work
from jobs.key_moment import replaying_archived_clip
from jobs.library import LibraryEntry, library_of
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.pace import h3_clip_seconds
from jobs.plan_checks import CheckedPlan, advice, check_plan, new_scene, product_shot_problems
from jobs.plan_form import (
    EARLIER_PRESENTER,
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
    is_cast_age,
    restoring_archived_plan,
)

from . import owner_face_requests, page_video_watch, product_shot_request
from .loop import Refused
from .models import REPLAN_GO, ToolCall
from .plan_card import LENGTH_TARGET, OWNER_LENGTH, face_kind
from .producer_common import AdTool, _with_its_page, text_only_refusal, whole_ad_reminder
from .replan_go import owner_wrote_since_first_plan


class ReplannedScene(ScenePlan):
    same_as: int | None = Field(
        default=None,
        exclude=True,
        description="Its earlier scene number if its plan is unchanged. Null for a new or "
        "changed scene. Give all the scene's choices and words either way.",
    )


class _StoredReplannedScene(ReplannedScene, SceneWithPurpose):
    """A free scene with its derived choices, ready to save."""

    owner_text_only_quote: str | None = Field(default=None, exclude=True)


class OneAgentReplannedScene(FreeScenePlan):
    _reads_archived_motion: ClassVar[bool] = True

    same_as: int | None = Field(
        default=None,
        description="The earlier scene number to keep unchanged, with its clips and versions. "
        "To keep it, leave the scene's other boxes empty: each empty box keeps the earlier "
        "scene's choice. A box filled with something different makes it a new scene.",
    )
    seconds: float | None = Field(  # type: ignore[assignment]
        default=None,
        description="The planned cut in seconds before the edit. Null on a kept scene keeps "
        "its length.",
    )

    @model_validator(mode="after")
    def _purpose_for_new_scene(self) -> OneAgentReplannedScene:
        if self.same_as is None and self.purpose is None:
            raise ValueError("give this scene a purpose")
        if self.same_as is None and self.seconds is None:
            raise ValueError("give this scene its seconds")
        return self

    def _keeps_earlier_choices(self) -> bool:
        return self.same_as is not None

    def kept_from(self, earlier: dict[str, Any]) -> OneAgentReplannedScene:
        """Fill each box left empty with the earlier scene's saved choice."""
        empty = {
            name: value
            for name, value in earlier.items()
            if (current := getattr(self, name)) is None or current is False or current in ("", [])
        }
        return self.model_copy(update=empty)

    def for_storage(self, *, owner_shot_permissions: int = 0) -> _StoredReplannedScene:
        return _StoredReplannedScene(
            **super().for_storage(owner_shot_permissions=owner_shot_permissions).model_dump(),
            same_as=self.same_as,
            owner_text_only_quote=self.owner_text_only_quote,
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
FACE_AT_KEY_MOMENT = (
    "Plan a scene where that person's face is seen at the key moment, or, if no face shows "
    "the feeling in this idea, show a new Ideas card whose face_on_screen box says "
    '"people_without_face" or "no_one".'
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
        if seconds is not None and not 1 <= seconds <= 32_767:
            raise ValueError("the target length has to be from 1 to 32,767 seconds")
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
    _face_left_out: bool = PrivateAttr(default=False)
    # Scenes whose owner_shot_quote asked for nothing it can allow, so it was left out.
    _left_out_quotes: tuple[int, ...] = PrivateAttr(default=())

    def save_plan(
        self,
        call: ToolCall,
        job: Job,
        *,
        idea: str,
        cast: list[CastMember],
        key_moment: int | None,
        key_moment_face: str | None,
        owner_no_face_quote: str | None,
    ) -> str:
        needs_watch = not job.scenes.exists() and page_video_watch.plan_needs_new_video_evidence(
            job, call.created_at
        )
        with transaction.atomic():
            job = Job.with_dropped.select_for_update().get(pk=job.pk)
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
            own_length_problem = None
            if (job.chosen_plan or {}).get(OWNER_LENGTH) is False and (
                own := _plan_seconds(self.scenes)
            ) is not None:
                own_length_problem = pace.length_problem(
                    own, "The plan's scenes and end card add up to"
                )
                if own_length_problem is None:
                    target = self._own_length = own
            library = library_of(job)
            by_number = {item.number: item for item in library}
            checked = check_plan(
                self,
                library,
                listed_options=job.product.product_options,
                owner_option=product_options.owner_choice(job),
                suggested_option=(job.chosen_plan or {}).get("product_option"),
                listed_colours=job.product.colours,
                target_seconds=target,
                cast=cast,
                require_photographed_option=True,
            )
            if cast is not None:
                earlier = {person.name: person for person in ad_cast.members(job)}
                cast_references = library_items.originals_in(
                    job, library, option=checked.product_option
                )
                for member in cast:
                    saved = earlier.get(member.name)
                    previously_unspecified = saved is not None and not saved.age and not member.age
                    legacy = member.name == EARLIER_PRESENTER and "cast" not in call.arguments
                    if not (previously_unspecified or legacy or is_cast_age(member.age)):
                        checked.problems.append(
                            f'Give "{member.name}" an age in words as part of a decade.'
                        )
                    if member.worn_photo is not None:
                        if not member.wears_product:
                            checked.problems.append(
                                f'Clear the worn photo for "{member.name}" or mark that they wear '
                                "the product."
                            )
                        elif (
                            library_items.worn_shop_photo(member.worn_photo, cast_references)
                            is None
                        ):
                            checked.problems.append(
                                f'Worn photo {member.worn_photo} for "{member.name}" must be an '
                                "original shop photo showing someone wearing this ad's product "
                                "option."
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
            kept = self._scenes_to_keep(job, old, checked, by_number, cast=cast)
            for number, scene in enumerate(self.scenes, 1):
                if number in kept or scene.on_screen != "text":
                    continue
                quote = (
                    scene.owner_text_only_quote
                    if isinstance(scene, _StoredReplannedScene)
                    else None
                )
                if refusal := text_only_refusal(call, quote):
                    checked.problems.append(f"Scene {number}: {refusal}")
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
                checked.problems.extend(
                    product_shot_problems(
                        [
                            plan_edits.scene_plan(kept[number]) if number in kept else scene
                            for number, scene in enumerate(self.scenes, 1)
                        ],
                        library,
                        checking=new,
                        reused=reused_views,
                    )
                )
            if own_length_problem:
                checked.problems.append(own_length_problem)
            key_moment = self._key_moment(job, kept, checked, key_moment)
            face = self._key_moment_face(
                call,
                job,
                checked,
                kept,
                key_moment,
                cast,
                key_moment_face,
                owner_no_face_quote,
                old_scene_count=len(old),
            )
            if needs_watch:
                checked.warnings.append(page_video_watch.READ_THE_WATCH)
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
                    idea=idea,
                    cast=cast,
                    key_moment=key_moment,
                    key_moment_face=face,
                )
        report = "the plan has problems:\n- " + "\n- ".join(checked.problems)
        if checked.length_finding:
            report += "\n" + checked.length_finding
        raise Refused(report)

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
            checked.problems.append(
                "Choose the key moment. Give the number of the scene where the ad's feeling lands."
            )
        return None

    def _key_moment_face(
        self,
        call: ToolCall,
        job: Job,
        checked: CheckedPlan,
        kept: dict[int, Scene],
        key_moment: int | None,
        cast: list[CastMember],
        face: str | None,
        owner_no_face_quote: str | None,
        *,
        old_scene_count: int,
    ) -> str:
        # The answer saves a separate snapshot of plan_card.chosen for each ad.
        answer = job.chosen_plan or {}
        idea = answer.get("idea")
        if answer.get("owner_idea") or not isinstance(idea, dict):
            return ""
        kind = face_kind(idea)
        if kind is None:
            return ""
        if kind != "face_shows_feeling":
            self._face_left_out = face is not None
            return ""
        if key_moment is None:
            return ""

        earlier = kept.get(key_moment)
        if owner_face_requests.allows_no_face(
            call,
            job,
            owner_no_face_quote,
            key_moment=key_moment,
            scene_count=len(self.scenes),
            earlier=earlier,
            old_scene_count=old_scene_count,
        ):
            return ""
        scene = self.scenes[key_moment - 1]
        people = (scene.people or []) if isinstance(scene, _StoredReplannedScene) else []
        if (
            face is None
            and earlier is not None
            and earlier.pk == job.key_moment_id
            and job.key_moment_face in people
        ):
            face = job.key_moment_face

        if not cast:
            problem = "The person idea needs a named cast member."
        elif face is None:
            problem = "Name whose face the viewer reads at the key moment."
        elif face not in {member.name for member in cast}:
            problem = f"The key-moment face {face!r} is not a cast member."
        elif scene.on_screen == "text":
            problem = "The key-moment scene is text-only."
        elif face not in people:
            problem = f"The key-moment scene does not list {face!r} in its people."
        else:
            return face
        checked.problems.append(f"{problem} {FACE_AT_KEY_MOMENT}")
        return ""

    def _scenes_to_keep(
        self,
        job: Job,
        old: dict[int, Scene],
        checked: CheckedPlan,
        library: dict[int, LibraryEntry],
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
        for number, requested in enumerate(self.scenes, 1):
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
            if (
                isinstance(requested, _StoredReplannedScene)
                and not previous.purpose
                and requested.purpose is None
            ):
                checked.problems.append(f"Scene {number}: Give the earlier scene a purpose.")
                continue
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
                if requested.distance and requested.distance != previous.distance:
                    changed.append("the shot distance")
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
                self._cannot_keep(
                    checked,
                    requested,
                    number,
                    f"It is different from earlier scene {same_as} in {', '.join(changed)}. "
                    "Leave same_as empty to make it as a new scene.",
                )
                continue
            kept[number] = previous
        return kept

    def _cannot_keep(
        self, checked: CheckedPlan, requested: ReplannedScene, number: int, text: str
    ) -> None:
        if not isinstance(requested, _StoredReplannedScene):
            checked.problems.append(f"Scene {number}: {text}")
        elif requested.purpose is None:
            checked.problems.append(f"Scene {number}: {text} Give the new scene a purpose.")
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
        idea: str | None,
        cast: list[CastMember] | None,
        key_moment: int | None,
        key_moment_face: str,
    ) -> str:
        removed = [scene for scene in old.values() if scene not in kept.values()]
        plan_edits.take_out(job, removed)
        # New rows go beyond all old and final numbers until the cards and scenes move
        # together into their new order.
        offset = max([len(self.scenes), *old]) if old else 0
        new_numbers = [number for number in range(1, len(self.scenes) + 1) if number not in kept]
        new = Scene.objects.bulk_create(
            new_scene(job, offset + number, scene, path)
            for number, (scene, path) in enumerate(zip(self.scenes, checked.paths, strict=True), 1)
            if number not in kept
        )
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
            for number, scene in kept.items():
                planned = self.scenes[number - 1]
                if scene.seconds is None:
                    scene.seconds = planned.seconds
                    legacy.append(scene)
                if (
                    isinstance(planned, _StoredReplannedScene)
                    and not scene.purpose
                    and planned.purpose is not None
                ):
                    scene.purpose = planned.purpose
                    new_purposes.append(scene)
                if scene.product_motion != (planned.product_motion or ""):
                    scene.product_motion = planned.product_motion or ""
                    revised_product_motion.append(scene)
            Scene.objects.bulk_update(legacy, ["seconds"])
            Scene.objects.bulk_update(new_purposes, ["purpose"])
            Scene.objects.bulk_update(revised_product_motion, ["product_motion"])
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
            job.key_moment_face = key_moment_face
            updated.extend(("idea", "key_moment", "key_moment_face"))
        if cast is not None:
            job.cast = [member.model_dump(exclude_defaults=True) for member in cast]
            updated.append("cast")
        job.save(update_fields=updated)
        plan_edits.remember_video_scene_count(job)
        total = sum(scene.seconds for scene in self.scenes if scene.seconds is not None)
        count = len(self.scenes)
        scenes = "scene" if count == 1 else "scenes"
        result = f"Saved {count} {scenes} with a total scene length of {total:g} seconds."
        # The card's go covers the Producer's own rewrites before the owner writes again.
        needs_go = bool(old) and owner_wrote_since_first_plan(job, call.session)
        result += "".join(
            f"\nScene {number}: {product_shot_request.LEFT_OUT}" for number in self._left_out_quotes
        )
        if old:
            result += "\n" + _replan_result(kept, new_numbers, removed)
        if needs_go:
            result += "\nShow the new plan and wait for the owner's go before making it."
            call.asked_about = REPLAN_GO
        if self._face_left_out:
            result += f"\n{FACE_LEFT_OUT}"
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
            result += advice(checked.warnings) + PLAN_QUESTIONS
            purpose = " ".join(key_scene.purpose.split())
            result += (
                f"\nKey moment: scene {key_moment} ({purpose}). "
                "Keep it on screen long enough for the feeling to land."
            )
            result += (
                (
                    "\n\nOnce the owner has given the go for this plan, run the planning checks. "
                    if needs_go
                    else "\n\nThe owner already gave the go on the Ideas card, so this plan "
                    "needs no second go. Tell the owner the plan in a few lines and, in this "
                    "same turn, run the planning checks. "
                )
                + "When ready, start the music and any cast photos still needed. Draw starting "
                "pictures for independent scenes together. When a picture needs a cast photo, "
                "start it once that photo is ready. Keep earlier work that still fits."
            )
        if old:
            result += whole_ad_reminder(call, job, saving_replan=True)
        # The saved plan and the reply belong to the same checkpoint, even if the
        # worker stops before the loop marks the call finished.
        call.result = result
        call.answer = "made"
        call.save(update_fields=["result", "answer", "asked_about"])
        return result


PLAN_QUESTIONS = (
    "\n\nDoes the first second stop the scroll?\n"
    "Can you say the idea in one sentence?\n"
    "Does the product cause the ending?\n"
    "Would the buyer see themselves in it?"
)


class OneAgentWritePlan(_PlanTarget, AdPlanChoices):
    """Save a new plan or replan the ad. Give the ad's idea and each new scene's purpose.
    Use same_as for a scene whose plan is unchanged to keep its purpose, clips and versions.
    Saving a plan does not make anything."""

    name = "write_plan"
    look: AdLook | None = Field(
        default=None,
        description="In one or two sentences, describe the light, place, colours and movement "
        "that fit the ad's feeling and product. The app adds the look to every drawn picture "
        "request and shows it with the words page. The video model never receives it.",
    )
    music_mood: str = Field(description=MUSIC_FROM_FEELING)
    idea: PlanWords = Field(
        description="The ad's idea in one sentence, in your own words. Name who is on screen "
        "and the feeling the ad leaves with the viewer. Follow the idea the owner chose."
    )
    key_moment: StrictInt | None = Field(
        default=None,
        description="The number in this plan of the scene where the feeling lands. Give it in a "
        "first plan or when replacing the previous key moment. "
        "On a replan, leave it null to keep the same scene using same_as.",
    )
    key_moment_face: CastName | None = Field(
        default=None,
        description="Whose face the viewer reads at the key moment. Give the cast member's name "
        "when the chosen idea's face_on_screen box says face_shows_feeling. Leave it null when "
        "the box says people_without_face or no_one, or when the owner asks to hide faces. "
        "On a replan, null keeps the saved name if the same scene still lists that person.",
    )
    owner_no_face_quote: str | None = Field(
        default=None,
        description="Only the shop owner's own words: their full sentence from the chat asking "
        "for a hidden face, hands only, or no people. Keep any ad or scene they named in the "
        "quote. Never the idea's words or yours. An idea whose face_on_screen box is not "
        "face_shows_feeling needs no quote. Leave it null when the owner made no such request.",
    )
    scenes: list[OneAgentReplannedScene] = Field(description="The scenes, in the order they play.")
    cast: list[PlannedCastMember] = Field(
        default_factory=list, description="The named people in the ad."
    )

    @model_validator(mode="before")
    @classmethod
    def _from_earlier_plan(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        value = value.copy()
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
        earlier = _earlier_choices(job)
        kept_permissions = {
            scene.number: scene.owner_shot_permissions for scene in job.scenes.all()
        }
        scenes: list[tuple[OneAgentReplannedScene, int]] = []
        for number, scene in enumerate(self.scenes, 1):
            saved = earlier.get(scene.same_as) if scene.same_as is not None else None
            if scene.same_as is not None and saved is not None:
                filled = scene.kept_from(saved)
                if all(getattr(filled, name) == value for name, value in saved.items()):
                    # An unchanged kept scene keeps the permission its owner quote gave.
                    scenes.append((filled, kept_permissions[scene.same_as]))
                    continue
                # A changed scene becomes new, so its own quote is checked for this shot.
                scene = filled.model_copy(update={"owner_shot_quote": scene.owner_shot_quote})
            elif scene.same_as is not None:
                # Nothing readable to keep, so the scene needs what a new scene needs.
                missing = [
                    words
                    for missed, words in (
                        (scene.seconds is None, "give its seconds"),
                        (
                            not scene.text_only
                            and scene.product_motion is None
                            and not restoring_archived_plan(),
                            "choose product_motion for this filmed scene: not shown, still "
                            "or moved",
                        ),
                    )
                    if missed
                ]
                if missing:
                    raise Refused(
                        f"Scene {number}: earlier scene {scene.same_as} can't be kept as it "
                        f"was, so {' and '.join(missing)}."
                    )
            scenes.append(
                (
                    scene,
                    product_shot_request.checked(
                        call, scene.owner_shot_quote, job=job, scene=number, photo=scene.start_photo
                    ),
                )
            )
        normalized = _SavedPlan.model_validate(
            self.model_dump(
                exclude={
                    "idea",
                    "scenes",
                    "cast",
                    "key_moment",
                    "key_moment_face",
                    "owner_no_face_quote",
                }
            )
            | {
                "scenes": [
                    scene.for_storage(owner_shot_permissions=permission)
                    for scene, permission in scenes
                ]
            }
        )
        normalized._left_out_quotes = tuple(
            number
            for number, (scene, allowed) in enumerate(scenes, 1)
            if product_shot_request.left_out(scene.owner_shot_quote, allowed)
        )
        return normalized.save_plan(
            call,
            job,
            idea=self.idea,
            cast=[CastMember.model_validate(member.model_dump()) for member in self.cast],
            key_moment=self.key_moment,
            key_moment_face=self.key_moment_face,
            owner_no_face_quote=self.owner_no_face_quote,
        )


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
            "plain_photo_reason": previous.plain_photo_reason,
            "owner_shot_quote": previous.owner_shot_quote,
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
