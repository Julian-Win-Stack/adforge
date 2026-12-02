"""The Producer's tool for saving a checked plan."""

from collections import Counter
from collections.abc import Sequence
from datetime import datetime

from django.db import transaction
from django.db.models import QuerySet
from pydantic import Field, field_validator

from chat.models import Message
from jobs import colours, notices, plan_edits, work
from jobs.library import LibraryEntry, library_of
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.notices import warnings_for_ad
from jobs.pace import h3_clip_seconds
from jobs.plan_checks import CheckedPlan, check_plan, new_scene
from jobs.plan_form import PlanForm, ScenePlan

from . import page_video_watch
from .loop import Refused
from .models import REPLAN_GO, ToolCall
from .producer_common import AdTool, _with_its_page
from .scene_agent import NO_USABLE_CLIP


def first_build(job: Job) -> bool:
    """The owner has approved the Idea and its first ad is still being made."""
    return (
        bool((job.chosen_plan or {}).get("idea"))
        and not job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()
    )


def failed_shots(job: Job) -> QuerySet[SceneStep]:
    """Unusable results from the scene agent, including scenes the Producer removed."""
    return (
        SceneStep.objects.filter(
            scene__job=job,
            kind=SceneStep.Kind.SCENE_AGENT,
            finished_at__isnull=False,
            result__contains=NO_USABLE_CLIP,
        )
        .exclude(agent_fix__scene_runs__asked_filing__isnull=False)
        .order_by("finished_at", "id")
    )


def all_shots_failed(scenes: Sequence[Scene], failures: Sequence[SceneStep]) -> bool:
    """A first build with failures and no filmed or replaceable shot left."""
    if not failures:
        return False
    attempts = Counter(step.scene_id for step in failures)
    return all(
        scene.status != Scene.Status.FINISHED and attempts[scene.pk] >= 2
        for scene in scenes
        if scene.kind != Scene.Kind.TEXT
    )


class ReplannedScene(ScenePlan):
    same_as: int | None = Field(
        default=None,
        exclude=True,
        description="Its earlier scene number if its plan is unchanged. Null for a new or "
        "changed scene. Give all the scene's choices and words either way.",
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


class WritePlan(AdTool, PlanForm):
    """Save a new plan or replan the whole ad. Identify unchanged scenes with same_as to
    keep their clips and versions. If any part cannot be made, get the problems together.
    Saving a plan does not make anything."""

    name = "write_plan"

    scenes: list[ReplannedScene] = Field(description="The scenes, in the order they play.")
    target_seconds: int | None = Field(
        default=None,
        description="The new target length in seconds, including the end card. Null keeps "
        "the ad's existing target.",
    )

    @field_validator("target_seconds")
    @classmethod
    def _valid_length(cls, seconds: int | None) -> int | None:
        if seconds is not None and not 1 <= seconds <= 32_767:
            raise ValueError("the target length has to be from 1 to 32,767 seconds")
        return seconds

    def run(self, call: ToolCall) -> str:
        job = _with_its_page(call, "the ad is planned from it", ad=self.ad)
        if not job.scenes.exists() and page_video_watch.plan_needs_new_video_evidence(
            job, call.created_at
        ):
            raise Refused(page_video_watch.READ_THE_WATCH)
        with transaction.atomic():
            job = Job.objects.select_for_update().get(pk=job.pk)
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
            target = self.target_seconds if self.target_seconds is not None else job.target_seconds
            library = library_of(job)
            checked = check_plan(
                self,
                library,
                listed_options=job.product.product_options,
                owner_option=(job.chosen_plan or {}).get("product_option"),
                listed_colours=job.product.colours,
                target_seconds=target,
            )
            kept = self._scenes_to_keep(job, old, checked, {item.number: item for item in library})
            if not checked.problems:
                return self._save(call, job, checked, old, kept, target)
        if checked.needs_product_photo:
            _ask_for_product_photo(call, job)
        report = "the plan has problems:\n- " + "\n- ".join(checked.problems)
        if checked.length_finding:
            report += "\n" + checked.length_finding
        raise Refused(report)

    def _scenes_to_keep(
        self,
        job: Job,
        old: dict[int, Scene],
        checked: CheckedPlan,
        library: dict[int, LibraryEntry],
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
                checked.problems.append(f"Scene {number}: There was no scene {same_as} to keep.")
                continue
            if same_as in used:
                checked.problems.append(
                    f"Scene {number}: Earlier scene {same_as} can be kept only once."
                )
                continue
            used.add(same_as)
            existing = (
                plan_edits.scene_plan(previous)
                if previous.on_screen
                else _old_scene_plan(previous, library)
            )
            if existing is None:
                checked.problems.append(
                    f"Scene {number}: Earlier scene {same_as}'s saved plan does not say "
                    "enough to confirm these choices. Write it as a new scene."
                )
                continue
            fields = existing.model_dump()
            proposed = requested.model_dump() | {"line": requested.line or None}
            changed = [
                description for name, description in _SAME_FIELDS if proposed[name] != fields[name]
            ]
            if requested.sound != "music" and proposed_voice != work.voice_words(job):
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
                checked.problems.append(
                    f"Scene {number}: It is different from earlier scene {same_as} in "
                    f"{', '.join(changed)}. Leave same_as empty to make it as a new scene."
                )
                continue
            kept[number] = previous
        return kept

    def _save(
        self,
        call: ToolCall,
        job: Job,
        checked: CheckedPlan,
        old: dict[int, Scene],
        kept: dict[int, Scene],
        target: int | None,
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
        if old:
            by_position = kept | dict(zip(new_numbers, new, strict=True))
            plan_edits.renumber(
                job,
                [by_position[number] for number in range(1, len(self.scenes) + 1)],
            )
            # The old rows keep their filming snapshots. The verified length can be saved
            # on its own, so the legacy length rewrite won't run on the checked new plan.
            legacy = []
            for number, scene in kept.items():
                if scene.seconds is None:
                    scene.seconds = self.scenes[number - 1].seconds
                    legacy.append(scene)
            Scene.objects.bulk_update(legacy, ["seconds"])
        job.person_gender = self.person.gender if self.person else ""
        job.person_looks = self.person.looks if self.person else ""
        job.person_voice = self.voice or ""
        job.music_mood = self.music_mood
        job.product_option = checked.product_option
        job.product_colour = colours.entry(self.product_colour or "")
        job.product_photos = list(dict.fromkeys(self.product_photos))
        job.target_seconds = target
        job.status = Job.Status.PLANNED
        job.save(
            update_fields=[
                "person_gender",
                "person_looks",
                "person_voice",
                "music_mood",
                "product_option",
                "product_colour",
                "product_photos",
                "target_seconds",
                "status",
            ]
        )
        total = sum(scene.seconds for scene in self.scenes if scene.seconds is not None)
        count = len(self.scenes)
        scenes = "scene" if count == 1 else "scenes"
        result = f"Saved {count} {scenes} with a total scene length of {total:g} seconds."
        if old:
            result += "\n" + _replan_result(kept, new_numbers, removed)
            result += "\nShow the new plan and wait for the owner's go before making it."
            call.asked_about = REPLAN_GO
        if target is not None and (old or self.target_seconds is not None):
            result += f"\nThe ad's target is {target} seconds, including the end card."
        if checked.length_finding:
            result += (
                f"\n{checked.length_finding} Adjust the plan or tell the owner its length "
                "before making the ad."
            )
        # The saved plan and the reply belong to the same checkpoint, even if the
        # worker stops before the loop marks the call finished.
        call.result = result
        call.answer = "made"
        call.save(update_fields=["result", "answer", "asked_about"])
        return result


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


def _ask_for_product_photo(call: ToolCall, job: Job) -> None:
    """Keep one request for a usable photo per owner turn, including the page read's notice."""
    owner = call.session.messages.filter(role=Message.Role.USER)
    if call.read_up_to is not None:
        owner = owner.filter(seq__lte=call.read_up_to)
    spoke = owner.order_by("-seq").first()
    since = spoke.created_at if spoke is not None else call.session.created_at
    with transaction.atomic():
        locked = Job.objects.select_for_update().get(pk=job.pk)
        if any(
            warning.get("kind") == notices.NO_PRODUCT_PHOTO.name
            and datetime.fromisoformat(warning["at"]) >= since
            for warning in warnings_for_ad(locked)
        ):
            return
        notices.post_notice(
            locked,
            notices.NO_PRODUCT_PHOTO,
            "I need a clear photo of your product. Attach one so I can make the ad.",
            Message.Level.PROBLEM,
        )
