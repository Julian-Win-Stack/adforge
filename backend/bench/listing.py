"""A saved chat's ads, scenes, pictures and clips, with the picture check's verdict on each
(`bench_list`), so a developer can choose the step to redo."""

from dataclasses import dataclass
from typing import Any

from agents.scene_agent import make_end_picture
from jobs import stale
from jobs.models import Job, ProducedItem, Scene

from .run_folder import Check

LISTED = (
    ProducedItem.Kind.STARTING_PICTURE,
    ProducedItem.Kind.END_PICTURE,
    ProducedItem.Kind.CLIP,
)


@dataclass(frozen=True)
class Listed:
    item: ProducedItem
    current: bool

    def flagged(self) -> bool:
        """The picture check failed it on whether the product looks the same."""
        return product_same(self.item.ruling) is False


def product_same(ruling: Any) -> bool | None:
    """The check's answer on the product looking the same, if it gave one."""
    if not isinstance(ruling, dict):
        return None
    answers = ruling.get("answers")
    if not isinstance(answers, dict) or not isinstance(answers.get("product_same"), dict):
        return None
    passes = answers["product_same"].get("passes")
    return passes if isinstance(passes, bool) else None


def check_of(ruling: Any) -> Check:
    """The check's verdict on the product looking the same, with its reason, as a run keeps
    it."""
    same = product_same(ruling)
    if same is None:
        return Check()
    return Check(
        product_same="pass" if same else "fail",
        reason=str(ruling["answers"]["product_same"].get("says") or ""),
    )


def _current(scene: Scene) -> set[int]:
    """The scene's current starting picture, the newest end picture made from it, and its
    current clip."""
    picture = scene.current_picture()
    end = make_end_picture.newest_for(picture) if picture is not None else None
    clip = stale.current_clip(scene)
    return {item.pk for item in (picture, end, clip) if item is not None}


def scene_items(scene: Scene) -> list[Listed]:
    current = _current(scene)
    items = (
        scene.produced.filter(kind__in=LISTED)
        .select_related("step__tool_call")
        .order_by("kind", "created_at", "pk")
    )
    return [Listed(item, item.pk in current) for item in items]


def _line(listed: Listed) -> str:
    item = listed.item
    call = item.step.tool_call if item.step is not None else None
    made_by = f"tool call {call.pk} ({call.tool})" if call is not None else "no tool call"
    ruling = item.ruling if isinstance(item.ruling, dict) else None
    verdict = f"check {ruling.get('status')}" if ruling else "not checked"
    same = product_same(item.ruling)
    if same is not None:
        verdict += f", product same {'pass' if same else 'FAIL'}"
    current = ", current" if listed.current else ""
    return f"    {item.pk} {item.kind} v{item.version}: {made_by}{current}; {verdict}"


def listing(session_id: str, *, flagged: bool = False) -> str:
    """Every ad of the chat, each scene, and under it its pictures and clips; with `flagged`,
    only pictures the picture check failed on the product looking the same."""
    lines: list[str] = []
    for job in Job.objects.filter(session_id=session_id).order_by("number", "created_at"):
        lines.append(f"Ad {job.number} ({job.pk})")
        for scene in job.scenes.order_by("number"):
            items = [
                listed
                for listed in scene_items(scene)
                if not flagged or (listed.flagged() and listed.item.kind != ProducedItem.Kind.CLIP)
            ]
            if flagged and not items:
                continue
            lines.append(f"  Scene {scene.number}: {scene.line or scene.shows}"[:120])
            lines += [_line(listed) for listed in items]
    return "\n".join(lines)
