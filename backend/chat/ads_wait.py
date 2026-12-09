"""What the wait box tells the shop owner while the ads they picked are made for the first time
(spec #1475, ticket #1476): how many ads, since when, and which stage the round is at. Code
works it out from the picks, the started scene steps and what was made, never from Step-line
text, so the page can say it whatever the agent wrote.

The round is the picked ads in the chat that are left unfinished, with the ads picked beside
or after them that are already finished. Its clock starts at the newest pick. A fixed number of
queries answers, whatever the number of scenes."""

from datetime import datetime
from typing import Any, Literal, NamedTuple
from uuid import UUID

from django.db.models import Count, Exists, OuterRef, Q

from agents.plan_card import NO_PHOTO
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .models import Session

type Stage = Literal["writing", "pictures", "filming", "joining"]

PICTURE_STEPS = (
    SceneStep.Kind.STARTING_PICTURE,
    SceneStep.Kind.DRAW_SCENE_PICTURE,
    SceneStep.Kind.END_SCENE_PICTURE,
)
CLIP_STEPS = (SceneStep.Kind.CLIP, SceneStep.Kind.FILM_SCENE)


class _Picked(NamedTuple):
    pk: UUID
    at: datetime
    finished: bool


def _picked(plan: Any) -> bool:
    """Whether a saved direction is an accepted idea: no draft, and no option no photo shows."""
    return isinstance(plan, dict) and plan.get("idea") is not None and NO_PHOTO not in plan


def ads_wait(session: Session) -> dict[str, object] | None:
    """The wait for the round of picked ads in `session`, or None when every picked ad has
    its finished video."""
    finished = ProducedItem.objects.filter(job=OuterRef("pk"), kind=ProducedItem.Kind.FINISHED_AD)
    picked: list[_Picked] = []
    for row in (
        Job.objects.filter(session=session, picked_at__isnull=False)
        .annotate(finished=Exists(finished))
        .values("pk", "picked_at", "chosen_plan", "finished")
    ):
        if (at := row["picked_at"]) is not None and _picked(row["chosen_plan"]):
            picked.append(_Picked(row["pk"], at, row["finished"]))
    unfinished = [ad for ad in picked if not ad.finished]
    if not unfinished:
        return None
    opened = min(ad.at for ad in unfinished)
    round_ = [ad for ad in picked if ad.at >= opened]
    ids = [ad.pk for ad in round_]
    since = max(ad.at for ad in round_)
    ads_done = len(round_) - len(unfinished)

    scenes = list(
        Scene.objects.filter(job_id__in=ids)
        .annotate(
            pictured=Exists(
                ProducedItem.objects.filter(
                    scene=OuterRef("pk"), kind=ProducedItem.Kind.STARTING_PICTURE
                )
            ),
            filmed=Exists(
                ProducedItem.objects.filter(scene=OuterRef("pk"), kind=ProducedItem.Kind.CLIP)
            ),
        )
        .values("job_id", "kind", "pictured", "filmed")
    )
    started = SceneStep.objects.filter(scene__job_id__in=ids).aggregate(
        pictures=Count("pk", filter=Q(kind__in=PICTURE_STEPS)),
        clips=Count("pk", filter=Q(kind__in=CLIP_STEPS)),
    )
    filmed_scenes = [scene for scene in scenes if scene["kind"] != Scene.Kind.TEXT]
    written = {scene["job_id"] for scene in scenes}
    wait: dict[str, object] = {"for": "ads", "since": since.isoformat(), "ads": len(round_)}
    stage: Stage
    if ads_done:
        # An ad of the round was joined: the round never goes back to an earlier stage.
        stage = "joining"
    elif not started["pictures"] and not started["clips"]:
        stage = "writing"
    elif not started["clips"]:
        stage = "pictures"
    elif written != set(ids) or not all(scene["filmed"] for scene in filmed_scenes):
        stage = "filming"
    else:
        stage = "joining"
    wait["stage"] = stage
    if stage == "pictures":
        wait["done"] = sum(scene["pictured"] for scene in filmed_scenes)
        wait["of"] = len(filmed_scenes)
    elif stage == "filming":
        wait["done"] = sum(scene["filmed"] for scene in filmed_scenes)
        wait["of"] = len(filmed_scenes)
    elif stage == "joining":
        wait["done"] = ads_done
        wait["of"] = len(round_)
    return wait
