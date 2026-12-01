"""A product-shots ad (spec #767): silent scenes of the product, overlays drawn by code and
music, no presenter and no spoken line. Its planned lengths, its music and its planning
check; its scenes are made by the scene agent (agents/scene_agent/silent.py)."""

import math
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from django.db import transaction

from adforge import file_store

from . import assembly
from .beats import find_beats
from .models import AdStyle, Job, ProducedItem, Scene, SceneStep
from .planning import END_CARD_SECONDS


def is_product_shots(job: Job) -> bool:
    return job.ad_style == AdStyle.PRODUCT_SHOTS


def is_silent(scene: Scene) -> bool:
    return scene.kind == Scene.Kind.SILENT


def planned_seconds(scene: Scene) -> float:
    """How long the producer planned the silent scene to play."""
    if scene.seconds is not None:
        return scene.seconds
    return float((scene.silent or {})["seconds"])


def ad_seconds(job: Job) -> float:
    """The planned ad's length: every scene's planned length, then the end card."""
    return sum(planned_seconds(scene) for scene in job.scenes.all()) + END_CARD_SECONDS


def has_its_music(job: Job) -> bool:
    """Whether the job's newest instrumental track covers the plan and end card."""
    from . import work

    music = work.latest(job, ProducedItem.Kind.MUSIC)
    return music is not None and (music.seconds or 0) >= work.music_seconds(job)


# What edit_scene can change on a silent scene; anything else is planned again.
SILENT_EDITABLE = ("overlay", "shows")


def edit_silent_scene(scene: Scene, changes: dict[str, str]) -> list[str]:
    """Change a silent scene's overlay or what it shows; the fields that changed. A changed
    overlay is fact-checked again; a changed picture is out of date, so the scene is filmed
    again. CantEdit while the scene's agent works and what it shows would change."""
    from .plan_edits import CantEdit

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


def check_overlays(job: Job) -> str | None:
    """Report findings from legacy product-shot overlays and the end card."""
    from . import work

    findings = work.fact_findings(job, overlays_only=True)
    job.status = Job.Status.READY_TO_RENDER
    job.save(update_fields=["status"])
    if findings:
        return " ".join(f"{finding.detail} {finding.reason}" for finding in findings)
    return None


@dataclass(frozen=True)
class Beats:
    """The beats found in the ad's music, or None and why not."""

    times: list[float] | None
    missing: str = ""
    seconds: float | None = None


def music_beats(music: ProducedItem, *, through: float | None = None) -> Beats:
    """The beat positions in the ad's music, including repeats through `through` if given."""
    track = file_store.read(music.file)
    try:
        times = find_beats(track)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as failed:
        said = failed.stderr.decode(errors="replace").strip() if failed.stderr else ""
        return Beats(None, f"ffmpeg couldn't read the music ({said or failed})")
    seconds = None
    if through is not None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "music"
            path.write_bytes(track)
            seconds = assembly.seconds_of(path)
        if times is not None and 0 < seconds < through:
            # The join loops the same file at its measured duration, which can differ
            # from the length that was requested when the track was made.
            times = sorted(
                {
                    round(beat + cycle * seconds, 3)
                    for cycle in range(math.ceil(through / seconds))
                    for beat in times
                }
            )
    return Beats(
        times, "" if times is not None else "no clear beat was found in the music", seconds
    )
