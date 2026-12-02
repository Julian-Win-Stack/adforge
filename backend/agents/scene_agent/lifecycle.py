"""Checkpoint and row lifecycle retained by the scene agent."""

from typing import Any, Literal

from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from agents import loop
from agents.loop import Refused, ToolResult
from agents.models import ToolCall
from gateway.models import ModelCall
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
    Job,
    ProducedItem,
    Scene,
    SceneAgentRun,
    SceneStep,
)

from .media import _frames, judge_words, sent_list_words

AGENT = "scene_agent"
TURNS = "take_turn"


PAUSED_BETWEEN_TRIES = (
    "The shop owner paused the ad, so the fix waits between tries for the producer to carry it on."
)


CHECKED = {"line": ("line",), "shows": ("shows", "usage", "result")}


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


CANT_BE_VOICED = "the new line can't be voiced right now, so keep the scene's line as it is."


PLACE_NAMES = {
    "person_in_room": "picture of the presenter in its place",
    "room": "picture of its place on its own",
}


END_PICTURE_CASES = (
    "Film from one starting picture by default. Use an end picture for a product-only zoom "
    "that must land on a real detail cut from the photo, or when the last frame must be "
    "exact, such as a readable label or a result shown on the page. On a retry, also use "
    "one if the first clip changed the product's shape or drifted near the end."
)

CLIP_FIX_ORDER = (
    "Fix where the shot first goes wrong. Redraw a bad starting picture. Simplify a motion "
    "that goes wrong during the action. Use an end picture when the product changes shape "
    "or drifts near the end."
)

MOST_TRIES = 2
CLIP_LIMIT_REACHED = "This run has used both of its clips. Keep one, or give up if none was made."


def tries_used(run: int | None) -> str:
    """The line every picture and film result ends on: the tries used of each limit by the
    scene agent's current run, which is `run` unless a note opened a newer one while `run`'s
    work was in flight."""
    made_in = SceneAgentRun.objects.filter(pk=run).first() if run is not None else None
    if made_in is None:
        return ""
    window = made_in.agent_fix.scene_runs.latest("created_at", "pk")
    return (
        f"\nUsed in this run: starting pictures {window.starting_pictures} of "
        f"{window.starting_picture_limit}, end pictures {window.end_pictures} of "
        f"{window.end_picture_limit}, "
        f"clips {window.clips} of {MOST_TRIES}."
    )


def picture_words(made: ProducedItem) -> str:
    """Add the current run's tries to a starting or end picture's result."""
    return tries_used((made.sent or {}).get("run"))


def _calls(fixing: AgentFix) -> QuerySet[ToolCall]:
    """Every tool the agent called, in order."""
    return fixing.tool_calls.exclude(tool=TURNS).order_by("created_at", "id")


def _turns(fixing: AgentFix, window: SceneAgentRun) -> ToolCall:
    label = f"{AGENT}-{fixing.pk}-turns"
    call, _ = ToolCall.objects.get_or_create(
        session=fixing.step.tool_call.session,
        call_id=f"{label}-{window.pk}",
        defaults={
            "job": fixing.step.scene.job,
            "agent": AGENT,
            "agent_fix": fixing,
            "scene_run": window,
            "tool": TURNS,
            "arguments": {},
            "finished_at": timezone.now(),
        },
    )
    return call


def _paid_turns(window: SceneAgentRun, turns: ToolCall) -> QuerySet[ModelCall]:
    """Successful answers for this run, including its slice of any older shared checkpoint."""
    scoped = Q(tool_call=turns)
    if window.asked_filing_id is None:
        scoped |= Q(
            session_id=turns.session_id,
            tool_call__call_id=f"{AGENT}-{window.agent_fix_id}-turns",
            created_at__gte=window.created_at,
        )
    return ModelCall.objects.filter(scoped, purpose=AGENT, outcome=ModelCall.Outcome.SUCCEEDED)


def _ended(fixing: AgentFix) -> bool:
    fixing.refresh_from_db()
    return fixing.finished_at is not None or fixing.passed_id is not None or bool(fixing.gave_up)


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


def _parked_by_the_pause(fixing: AgentFix) -> bool:
    """Park the fix between tries while the shop owner's pause holds (spec #247 point 14a,
    Julian's Q21): it ends as a give-up does, its conversation kept and its last try in the
    ad, until the producer carries it on (`carry_on_after_the_pause`). Gives whether it
    is parked so."""
    if _ended(fixing):
        return fixing.paused_at is not None
    if not loop.paused(fixing.step.tool_call.session):
        return False
    with transaction.atomic():
        Job.objects.select_for_update().get(pk=fixing.step.scene.job_id)
        fixing.paused_at = timezone.now()
        fixing.save(update_fields=["paused_at"])
        if fixing.is_scene_agent:
            from . import finish

            finish(fixing, PAUSED_BETWEEN_TRIES)
        else:
            give_up(fixing, PAUSED_BETWEEN_TRIES)
    return True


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


def _same_words(one: str, other: str) -> bool:
    return " ".join(one.split()).lower() == " ".join(other.split()).lower()


def _side(sent: dict[str, Any], side: str) -> tuple[str, ...]:
    """One side of a scene's text as a fact check was sent it: its fields' texts, in order."""
    return tuple(sent.get(field) or "" for field in CHECKED[side])


def _passed(job: Job, number: int) -> dict[str, set[tuple[str, ...]]]:
    """Each side of scene `number`'s text, as a fact check of `job` passed it whole and no
    later check failed it: the checks are read oldest first, an "ok" adding the scene's text
    as it was sent, a "wrong" taking away the side it blames."""
    passed: dict[str, set[tuple[str, ...]]] = {side: set() for side in CHECKED}
    for handoff, output in (
        ModelCall.objects.filter(job=job, purpose="fact_check", outcome=ModelCall.Outcome.SUCCEEDED)
        .order_by("created_at", "id")
        .values_list("handoff", "output")
    ):
        if not isinstance(output, dict) or output.get("decision") != "checked":
            continue
        verdicts = {line["scene"]: line for line in output.get("lines") or []}
        for sent in handoff.get("lines") or []:
            verdict = verdicts.get(sent["scene"]) if sent["scene"] == number else None
            if verdict is None:
                continue
            blamed = ("line", "shows") if verdict["wrong"] == "both" else (verdict["wrong"],)
            for side, texts in passed.items():
                if verdict["verdict"] == "ok":
                    texts.add(_side(sent, side))
                elif side in blamed:
                    texts.discard(_side(sent, side))
    return passed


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


def _failed(step: SceneStep, reason: str) -> None:
    step.status = SceneStep.Status.FAILED
    step.reason = reason[:500]
    step.finished_at = timezone.now()
    step.save(update_fields=["status", "reason", "finished_at"])


def _done(step: SceneStep) -> None:
    step.finished_at = timezone.now()
    step.save(update_fields=["finished_at"])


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
) -> ToolResult:
    """What the agent is told of a filmed try: what changed, what it was sent, its frames,
    and the judge's words."""
    assert row.clip is not None
    label = f"Try {row.number}"
    pictures = [
        Image(label=each.label, key=each.key) for each in _frames(row.clip, f"{label}, new clip")
    ]
    words = [
        f"{label}. Source clip: {row.clip.seconds:g} seconds."
        if row.clip.seconds is not None
        else f"{label}.",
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
    return ToolResult("\n".join(words) + tries_used(window.pk), pictures)


def _refuse_a_missing_own_place(scene: Scene, person_shown: str) -> None:
    """Refuse a try whose face needs the picture of the scene's own place that place_edit
    hasn't made, so it would go in the ad's old place (#237)."""
    newest = work.newest_own_place(scene)
    if newest is None:
        return
    drawn = work.drawn_for(person_shown)
    if work.own_place(scene, drawn) is None:
        raise Refused(
            f"the scene's newest place is its own {PLACE_NAMES[_drawn_as(newest)]}, and this "
            f"try needs its {PLACE_NAMES[drawn]}; "
            "give_up so the producer can prepare that place first."
        )


def _drawn_as(own: ProducedItem) -> Literal["person_in_room", "room"]:
    """Which picture of a scene's place `own` is."""
    return "person_in_room" if own.kind == ProducedItem.Kind.SCENE_PERSON_IN_ROOM else "room"


def _validate_line(line: str) -> None:
    """Require speech that the model can fit in one clip."""
    from jobs.pace import h3_line_problem

    if not line.strip():
        raise Refused("Give the scene its spoken line.")
    if problem := h3_line_problem(len(line.split())):
        raise Refused(problem)


def _row(scene: Scene) -> dict[str, Any]:
    return {field: getattr(scene, field) for field in ROW}


def picture_tries_used_up(run: SceneAgentRun, kind: Literal["starting", "end"]) -> str:
    """Explain why the run cannot make another picture of this kind."""
    limit = run.starting_picture_limit if kind == "starting" else run.end_picture_limit
    return (
        f"All {limit} {kind}-picture tries of this run have been used. "
        "Film a usable picture you already have, or report that you could not make the scene."
    )


def clips_used_up(run: SceneAgentRun) -> bool:
    return run.clips >= MOST_TRIES
