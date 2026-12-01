"""The Producer's tool for saving a checked plan."""

from django.db import transaction

from jobs import colours
from jobs.library import library_of
from jobs.models import Job, Scene
from jobs.owner_direction import owner_steering
from jobs.plan_checks import check_plan
from jobs.plan_form import PlanForm, ScenePlan
from jobs.scene_paths import ScenePath

from .loop import Refused, Tool
from .models import ToolCall
from .owner_quotes import QuoteNotFound, check_quotes
from .producer_common import _with_its_page


class WritePlan(Tool, PlanForm):
    """Save a plan for this ad. Name the scenes and the ad's choices. If any part cannot
    be made, the tool returns all of the problems before saving anything."""

    name = "write_plan"

    def run(self, call: ToolCall) -> str:
        job = _with_its_page(call, "the ad is planned from it")
        with transaction.atomic():
            job = Job.objects.select_for_update().get(pk=job.pk)
            if job.scenes.exists():
                raise Refused("the ad already has a plan.")
            checked = check_plan(
                self,
                library_of(job),
                listed_options=job.product_options,
                owner_option=(job.chosen_plan or {}).get("product_option"),
                listed_colours=job.colours,
                target_seconds=job.target_seconds,
                exact_owner_lines=self._exact_owner_lines(call, job),
            )
            if checked.problems:
                raise Refused("the plan has problems:\n- " + "\n- ".join(checked.problems))

            Scene.objects.bulk_create(
                _scene_row(job, number, scene, path)
                for number, (scene, path) in enumerate(
                    zip(self.scenes, checked.paths, strict=True), 1
                )
            )
            job.person_gender = self.person.gender if self.person else ""
            job.person_looks = self.person.looks if self.person else ""
            job.person_voice = self.voice or ""
            job.music_mood = self.music_mood
            job.product_option = checked.product_option
            job.product_colour = colours.entry(self.product_colour or "")
            job.product_photos = list(dict.fromkeys(self.product_photos))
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
                    "status",
                ]
            )
            total = sum(scene.seconds for scene in self.scenes if scene.seconds is not None)
            count = len(self.scenes)
            scenes = "scene" if count == 1 else "scenes"
            result = f"Saved {count} {scenes} with a total scene length of {total:g} seconds."
            # The saved plan and the reply belong to the same checkpoint, even if the
            # worker stops before the loop marks the call finished.
            call.result = result
            call.answer = "made"
            call.save(update_fields=["result", "answer"])
        return result

    def _exact_owner_lines(self, call: ToolCall, job: Job) -> set[str]:
        """Keep a spoken line the owner supplied verbatim after the first ad."""
        if not owner_steering(job, owner_asked=True):
            return set()
        seen = call.session.messages.order_by("seq")
        if call.read_up_to is not None:
            seen = seen.filter(seq__lte=call.read_up_to)
        messages = list(seen)
        exact = set()
        for line in {scene.line for scene in self.scenes if scene.line}:
            try:
                check_quotes(messages, [line])
            except QuoteNotFound:
                continue
            exact.add(line)
        return exact


def _scene_row(job: Job, number: int, scene: ScenePlan, path: ScenePath) -> Scene:
    silent = None
    if path.silent_start is not None:
        silent = {"start": path.silent_start, "photo": scene.start_photo, "seconds": scene.seconds}
    return Scene(
        job=job,
        number=number,
        kind=path.kind,
        on_screen=scene.on_screen,
        starts_from=scene.starts_from,
        sound=scene.sound,
        seconds=scene.seconds,
        shows=scene.shows,
        saved_person_in_shot=scene.saved_person_in_shot,
        line=scene.line or "",
        start_photo=scene.start_photo,
        person_shown=path.person_shown,
        silent=silent,
    )
