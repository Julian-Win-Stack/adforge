"""Record scene work and preserve its saved clip rows."""

from typing import Any, Literal

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from agents.loop import ToolResult
from agents.models import ToolCall
from gateway.types import (
    Image,
)
from jobs import (
    library,
    work,
)
from jobs.models import (
    QUALITY_FIELDS,
    AgentFix,
    AgentFixTry,
    ProducedItem,
    Scene,
    SceneAgentRun,
    SceneStep,
)

from . import turn_sheet
from .media import judge_words, new_clip_frames, sent_list_words

TURNS = "take_turn"


ROW = (
    "line",
    "owner_words",
    "shows",
    "usage",
    "result",
    "broll_kind",
    "person_shown",
    *QUALITY_FIELDS,
    "kind",
    "kind_why",
    "needs",
    "owner_part",
    "scene_pictures",
    "piece",
    "excluded",
    "second_state",
)
KEPT = (*ROW, "status", "fact_checked", "fact_check_input", "fact_problems", "shortened_from")


PLACE_NAMES = {
    "person_in_room": "picture of the presenter in its place",
    "room": "picture of its place on its own",
}


MOST_TRIES = 2
DIRECT_CLIP_TRIES = 4
CLIP_LIMIT_REACHED = (
    "This run has used both of its clips. Keep any usable clip. If neither can be saved by "
    "a cut, give up and suggest a different way to make the same shot."
)


def tries_used(run: int | None, *, clip_limit: int | None = None) -> str:
    """The line every picture and film result ends on: the tries used of each limit by the
    current run for the scene."""
    made_in = SceneAgentRun.objects.filter(pk=run).first() if run is not None else None
    if made_in is None:
        return ""
    if clip_limit is None:
        clip_limit = DIRECT_CLIP_TRIES
    window = made_in.agent_fix.scene_runs.latest("created_at", "pk")
    return (
        f"\nUsed in this run: starting pictures {window.starting_pictures} of "
        f"{window.starting_picture_limit}, end pictures {window.end_pictures} of "
        f"{window.end_picture_limit}, "
        f"clips {window.clips} of {clip_limit}."
    )


def picture_words(made: ProducedItem) -> str:
    """Add the current run's tries to a starting or end picture's result."""
    return tries_used((made.sent or {}).get("run"))


def _calls(fixing: AgentFix) -> QuerySet[ToolCall]:
    """Every tool the agent called, in order."""
    return fixing.tool_calls.exclude(tool=TURNS).order_by("created_at", "id")


def _finish(fixing: AgentFix) -> None:
    """End the fixing: a passing try's row stays the scene's, carried by the try's own step
    (the step fixed keeps the row its first clip says); a give-up puts the scene back as it
    was before try 1."""
    if fixing.finished_at is not None:
        return
    with transaction.atomic():
        if fixing.passed_id is None:
            run = fixing.scene_runs.order_by("number").last() if fixing.is_scene_agent else None
            if run is None or not keep_owner_clip(fixing, run):
                _put_back(fixing.step.scene, fixing.scene_before)
        fixing.finished_at = timezone.now()
        fixing.save(update_fields=["finished_at"])


def give_up(fixing: AgentFix, reason: str) -> None:
    """End the fixing as given up for `reason`: the scene is put back as it was before try 1."""
    fixing.gave_up = reason
    fixing.save(update_fields=["gave_up"])
    _finish(fixing)


def _restore_row(scene: Scene, row: dict[str, Any]) -> None:
    restored = {"owner_words": [], **row} if "line" in row else row
    Scene.objects.filter(pk=scene.pk).update(**restored)
    scene.refresh_from_db()


def _put_back(scene: Scene, row: dict[str, Any]) -> None:
    _restore_row(scene, row)
    if scene.status == Scene.Status.FINISHED:
        work.finish_with_clip(scene, work._newest_clip(scene))


def keep_owner_clip(fixing: AgentFix, run: SceneAgentRun) -> bool:
    """On an unsuccessful owner-asked run, bring back its earlier clip without filming."""
    if run.asked_filing_id is None or fixing.first_clip is None:
        return False
    if fixing.kept is None or fixing.kept.file != fixing.first_clip.file:
        # The clip is from before the entire step, even if another note arrived
        # while one of its runs was changing the scene.
        first_run = fixing.scene_runs.earliest("number")
        _restore_row(fixing.step.scene, first_run.scene_before)
        fixing.kept = work.back_to_the_clip_before(fixing.step)
        fixing.save(update_fields=["kept"])
    return fixing.kept_id is not None


def _try_step(fixing: AgentFix, call: ToolCall, kind: str, **made: Any) -> SceneStep:
    """A step of a try. It runs here, inside the scene step the agent fixes, never as a
    step of its own in the background: so it is never "running", which only that one is."""
    step = SceneStep.objects.create(
        scene=fixing.step.scene,
        kind=kind,
        status=SceneStep.Status.FINISHED,
        tool_call=call,
        **SceneStep.snapshot(fixing.step.scene),
        **made,
    )
    step.reference_photos.set(fixing.step.reference_photos.all())
    return step


def _done(step: SceneStep) -> None:
    step.finished_at = timezone.now()
    step.save(update_fields=["finished_at"])


NEW_CLIP_FRAMES_LINE = (
    'Its frames are one a second; see with what="clip" shows the clip at five a second.'
)


def owner_asked(window: SceneAgentRun) -> bool:
    """Whether the run's change came from the shop owner: the producer marked its note so."""
    return any(quote.get("owner_asked") for quote in window.quotes)


def passes(row: AgentFixTry) -> bool:
    """Whether the clip judge did not fail; retired check results are ignored."""
    assert row.clip is not None
    return (row.clip.ruling or {}).get("verdict") != "fail"


def _told(
    row: AgentFixTry,
    window: SceneAgentRun,
    *,
    changed: list[str] | None = None,
    clip_limit: int = MOST_TRIES,
) -> ToolResult:
    """What the agent is told of a filmed try: what changed, what it was sent, its frames,
    and the judge's words."""
    assert row.clip is not None
    label = f"Try {row.number}"
    pictures = [
        Image(label=each.label, key=each.key)
        for each in new_clip_frames(row.clip, f"{label}, new clip")
    ]
    words = [
        f"{label}.",
        NEW_CLIP_FRAMES_LINE,
        *([f"Changed: {', '.join(changed) or 'only the prompts'}."] if changed is not None else []),
        *(
            [sent_list_words(library.SentList.model_validate(row.sent), whose=f"{label}'s clip")]
            if row.sent is not None
            else []
        ),
        judge_words(row.clip.ruling),
    ]
    if not row.passed:
        if row.picture is not None:
            pictures.append(
                Image(label=f"{label}'s starting picture {row.picture.pk}", key=row.picture.file)
            )
    if owner_asked(window):
        change = (
            window.asked_filing.coverage.change.description
            if window.asked_filing is not None
            else window.instruction
        )
        words.extend(
            [
                "Change the owner asked for: " + change,
                "Owner's checked words: " + "\n".join(quote["text"] for quote in window.quotes),
            ]
        )
    verdict = (row.clip.ruling or {}).get("verdict")
    if verdict == "pass":
        words.append("It passes.")
    elif verdict == "fail":
        words.append("It fails.")
    else:
        words.append("You may keep this clip.")
    turned, sheet = turn_sheet.told(row.clip, label)
    words += turned
    pictures += sheet
    return ToolResult("\n".join(words) + tries_used(window.pk, clip_limit=clip_limit), pictures)


def _row(scene: Scene) -> dict[str, Any]:
    return {field: getattr(scene, field) for field in ROW}


def picture_tries_used_up(run: SceneAgentRun, kind: Literal["starting", "end"]) -> str:
    """Explain why the run cannot make another picture of this kind."""
    limit = run.starting_picture_limit if kind == "starting" else run.end_picture_limit
    return (
        f"All {limit} {kind}-picture tries of this run have been used. "
        "Film a usable picture you already have, or report that you could not make the scene."
    )
