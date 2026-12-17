"""What the wait box tells the shop owner while the ads they picked are made for the first time
(spec #1475, ticket #1476): how many ads, since when, and which stage the round is at. Code
works it out from the picks, the started scene steps and what was made, never from Step-line
text, so the page can say it whatever the agent wrote.

The round is the picked ads in the chat that had no finished video when the newest pick was
made. Its clock starts at that pick. Counts never go down: a remade picture or clip still
counts its scene. A scene's clip is saved before the scene agent checks it, and the agent may
film another try, so the round is joining only once no clip step is running. A fixed number of
queries answers, whatever the number of scenes."""

from datetime import datetime
from typing import Any, Literal, NamedTuple
from uuid import UUID

from django.db.models import Count, Exists, Min, OuterRef, Q

from agents.plan_card import NO_PHOTO
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .models import Session

type Stage = Literal["writing", "pictures", "filming", "joining"]

FINISHED = ProducedItem.Kind.FINISHED_AD
PICTURE_STEPS = (
    SceneStep.Kind.STARTING_PICTURE,
    SceneStep.Kind.DRAW_SCENE_PICTURE,
    SceneStep.Kind.END_SCENE_PICTURE,
)
CLIP_STEPS = (SceneStep.Kind.CLIP, SceneStep.Kind.FILM_SCENE)


class _Picked(NamedTuple):
    pk: UUID
    at: datetime
    finished: datetime | None
    product: UUID


class Round(NamedTuple):
    """The picked ads that had no finished video when the newest pick was made, and when that
    pick was made."""

    since: datetime
    ads: list[_Picked]

    @property
    def finished(self) -> datetime | None:
        """When the last ad of the round got its finished video, or None while one has none."""
        if any(ad.finished is None for ad in self.ads):
            return None
        return max(ad.finished for ad in self.ads if ad.finished is not None)


def _picked(plan: Any) -> bool:
    """Whether a saved direction is an accepted idea: no draft, and no option no photo shows."""
    return isinstance(plan, dict) and plan.get("idea") is not None and NO_PHOTO not in plan


def latest_round(session: Session) -> Round | None:
    """The chat's newest round of picked ads, finished or not, or None with no pick. One
    query."""
    picked: list[_Picked] = []
    for row in (
        Job.objects.filter(session=session, picked_at__isnull=False)
        .annotate(finished=Min("produced__created_at", filter=Q(produced__kind=FINISHED)))
        .values("pk", "picked_at", "chosen_plan", "finished", "product_id")
    ):
        if (at := row["picked_at"]) is not None and _picked(row["chosen_plan"]):
            picked.append(_Picked(row["pk"], at, row["finished"], row["product_id"]))
    if not picked:
        return None
    # The round: the picked ads that had no finished video when the newest pick was made.
    since = max(ad.at for ad in picked)
    round_ = [ad for ad in picked if ad.finished is None or ad.finished > since]
    return Round(since, round_) if round_ else None


def ads_wait(session: Session) -> dict[str, object] | None:
    """The wait for the round of picked ads in `session`, or None when every picked ad has
    its finished video. It names the address the ready email will go to, when one will go
    (spec #1787)."""
    # Imported here: the ready email reads the round from this module.
    from activity.ready_mail import ready_email_to

    found = latest_round(session)
    if found is None or found.finished is not None:
        return None
    since, round_ = found
    ads_done = sum(ad.finished is not None for ad in round_)
    ids = [ad.pk for ad in round_]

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
    # A step cancelled by the owner's Pause never ran: it starts no stage.
    started = (
        SceneStep.objects.filter(scene__job_id__in=ids)
        .exclude(status=SceneStep.Status.CANCELLED)
        .aggregate(
            pictures=Count("pk", filter=Q(kind__in=PICTURE_STEPS)),
            clips=Count("pk", filter=Q(kind__in=CLIP_STEPS)),
            filming=Count("pk", filter=Q(kind__in=CLIP_STEPS, status=SceneStep.Status.RUNNING)),
        )
    )
    filmed_scenes = [scene for scene in scenes if scene["kind"] != Scene.Kind.TEXT]
    written = {scene["job_id"] for scene in scenes}
    wait: dict[str, object] = {"for": "ads", "since": since.isoformat(), "ads": len(round_)}
    # An ad picked before the newest pick and never finished (one nobody went on with) keeps
    # the round from finishing, so no email may come: the box then promises none.
    older = any(ad.at < since and ad.finished is None for ad in round_)
    if not older and (to := ready_email_to(session.owner)) is not None:
        wait["email"] = to
    stage: Stage
    if not started["pictures"] and not started["clips"]:
        stage = "writing"
    elif not started["clips"]:
        stage = "pictures"
    elif (
        written != set(ids)
        or started["filming"]
        or not all(scene["filmed"] for scene in filmed_scenes)
    ):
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
