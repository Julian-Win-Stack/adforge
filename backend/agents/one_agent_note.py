"""The one-agent note, assembled from plans, scene runs and saved work."""

from collections.abc import Mapping, Sequence
from enum import Enum, auto

from django.db.models import Q

from jobs import ad_words, auto_fix, product_card, script_words, stale, work
from jobs import cast as ad_cast
from jobs.card_parts import CardParts, PartKind
from jobs.models import AgentFixTry, Job, ProducedItem, Scene, SceneAgentRun, SceneStep

from . import playbooks

_MAKING = (SceneStep.Kind.DRAW_SCENE_PICTURE, SceneStep.Kind.FILM_SCENE)


class _SceneWork(Enum):
    READY = auto()
    MAKING = auto()
    GIVEN_UP = auto()


def for_ad(
    job: Job,
    scenes: Sequence[Scene],
    *,
    date: str,
    chat_pictures: Mapping[str, int],
    editing: bool,
) -> str:
    """Give the Producer one short, current note for this ad."""
    name = product_card.card_of(job).name
    option = job.product_option or (job.chosen_plan or {}).get("product_option")
    product = ", ".join(
        part for part in (name, option, _price(job)) if isinstance(part, str) and part
    )
    lines = [f"Today: {date}." + (f" Product: {product}." if product else "")]
    if job.idea:
        lines.append(f"IDEA: {job.idea}")
    if job.cast is not None:
        if cast := cast_words(job):
            lines.append(cast)
    elif job.person_looks:
        person = f"People: {_short(job.person_looks, words=10)}"
        portrait = work.latest(job, ProducedItem.Kind.PORTRAIT)
        if portrait is not None and (number := chat_pictures.get(portrait.file)) is not None:
            person += f" (picture {number})"
        lines.append(f"{person}.")
    lines.extend(("", "SCENES"))
    unmade = []
    ready = bool(scenes)
    if scenes:
        for scene in scenes:
            state, work_state = _scene_state(scene)
            lines.append(_scene_line(scene, state))
            ready = ready and work_state is _SceneWork.READY
            if work_state is _SceneWork.MAKING:
                unmade.append(scene)
    else:
        lines.append("No scenes saved.")
    music = work.latest(job, ProducedItem.Kind.MUSIC)
    joined = work.latest(job, ProducedItem.Kind.FINISHED_AD)
    lines.append(
        f"Music: {'ready' if music else 'not made'}. "
        f"Words on screen: {'saved' if job.words_page else 'not written'}. "
        f"Joined ad: {f'version {joined.version}' if joined else 'none'}."
    )
    if editing and ready:
        # The words page may use only these, by these exact names.
        lines.append(
            'For the words page (a picture goes in as <img src="its name">): '
            + ad_words.assets_for(job).describe()
        )
    reminders = _reminder_steps(job, scenes, unmade, editing=editing and ready)
    if reminders:
        lines.extend(("", f"NOW: {', '.join(reminders)}"))
        for step, book in reminders.items():
            if len(reminders) > 1:
                lines.append(f"{step.capitalize()}:")
            lines.extend(f"- {line}" for line in playbooks.reminders(book))
    return "\n".join(lines)


def cast_words(job: Job) -> str:
    lines = []
    for member in ad_cast.members(job):
        portrait = ad_cast.portrait(job, member.name)
        number = (
            job.product.library.filter(
                file=portrait.file, label=f"Portrait of cast member {member.name}."
            )
            .values_list("number", flat=True)
            .first()
            if portrait is not None
            else None
        )
        state = (
            f"library portrait {number}"
            if number is not None
            else ("portrait made" if portrait is not None else "portrait to make")
        )
        lines.append(
            f"{member.name} ({member.gender}, {state}): {member.looks} "
            f"Voice: {member.voice or 'silent'}."
        )
    return "Cast:\n" + "\n".join(f"- {line}" for line in lines) if lines else ""


def _scene_line(scene: Scene, states: Sequence[str]) -> str:
    purpose = f" (purpose: {scene.purpose})" if scene.purpose else ""
    shown = f": {_short(scene.shows, words=12)}." if scene.shows else "."
    roles = []
    if scene.people:
        roles.append(f"On screen: {', '.join(scene.people)}.")
    if scene.speaker:
        position = "on camera" if scene.speaker in (scene.people or ()) else "off camera"
        roles.append(f"Speaker: {scene.speaker} ({position}).")
    return f"{scene.number}{purpose}{shown} {' '.join([*roles, *states])}"


def latest_run(scene: Scene) -> SceneAgentRun | None:
    return (
        SceneAgentRun.objects.filter(
            agent_fix__step__scene=scene, agent_fix__step__kind__in=_MAKING
        )
        .order_by("-created_at", "-pk")
        .first()
    )


def scene_settled(scene: Scene) -> bool:
    """Whether the plan has its scene, or the Producer ended its work with an alternative."""
    if scene.kind == Scene.Kind.TEXT:
        return True
    if scene.status == Scene.Status.FINISHED and stale.current_clip(scene) is not None:
        return True
    run = latest_run(scene)
    return bool(run is not None and run.finished_at is not None and _give_up(scene, run))


def _scene_state(scene: Scene) -> tuple[list[str], _SceneWork]:
    run = latest_run(scene)
    given_up = _give_up(scene, run) if run is not None and run.finished_at is not None else ""
    if scene.kind == Scene.Kind.TEXT:
        return ["Words only.", *([given_up] if given_up else [])], _SceneWork.READY
    picture = scene.current_picture()
    if scene.status == Scene.Status.FINISHED and (clip := stale.current_clip(scene)) is not None:
        number = _kept_try(scene, clip)
        selected = f"Kept try {number}." if number is not None else "Clip kept."
        return [
            selected,
            f"Check: {_clip_finding(clip)}.",
            f"Clip {clip.pk}.",
            *([f"Picture {picture.pk}."] if picture is not None else []),
            *([given_up] if given_up else []),
        ], _SceneWork.READY
    states = []
    if picture is not None:
        states.append(f"Picture {picture.pk}.")
        if status := (picture.ruling or {}).get("status"):
            states.append(f"Picture check: {status}.")
    running = scene.steps.filter(
        kind__in=_MAKING, status=SceneStep.Status.RUNNING, **SceneStep.made_for(scene)
    ).first()
    if running is not None:
        making = "Filming" if running.kind == SceneStep.Kind.FILM_SCENE else "Making the picture"
        states.append(f"{making}.")
    if given_up:
        return [*states, given_up], _SceneWork.GIVEN_UP
    active = run if run is not None and run.finished_at is None else None
    if active is not None:
        attempt = (
            AgentFixTry.objects.filter(
                agent_fix=active.agent_fix,
                sent__scene_run=active.pk,
                **SceneStep.made_for(scene, through="step__"),
            )
            .select_related("clip", "step")
            .order_by("-number")
            .first()
        )
        if attempt is not None and (
            running is None or attempt.tool_call_id != running.tool_call_id
        ):
            if attempt.clip is not None:
                states.append(f"Try {attempt.number}: {_clip_finding(attempt.clip)}.")
            elif attempt.step is not None and attempt.step.reason:
                states.append(
                    f"Try {attempt.number} failed: {_short(attempt.step.reason, words=12)}."
                )
            else:
                failure = (
                    scene.steps.filter(
                        tool_call_id=attempt.tool_call_id,
                        kind=SceneStep.Kind.FILM_SCENE,
                        status=SceneStep.Status.FAILED,
                    )
                    .values_list("reason", flat=True)
                    .first()
                )
                if failure:
                    states.append(f"Try {attempt.number} failed: {_short(failure, words=12)}.")
    if not states:
        states.append("Not made.")
    states.append(_tries_left(active.clips if active else 0, running=running is not None))
    return states, _SceneWork.MAKING


def _kept_try(scene: Scene, clip: ProducedItem) -> int | None:
    if clip.remake is not None:
        return clip.remake
    chosen = (
        SceneAgentRun.objects.filter(
            agent_fix__step__scene=scene,
            kept__file=clip.file,
            kept__step_id=clip.step_id,
        )
        .select_related("kept")
        .order_by("-finished_at", "-pk")
        .first()
    )
    if chosen is None or chosen.kept is None:
        return None
    return (
        chosen.kept.remake
        or AgentFixTry.objects.filter(clip=chosen.kept).values_list("number", flat=True).first()
    )


def _give_up(scene: Scene, run: SceneAgentRun) -> str:
    saved = (
        run.charged_tools.filter(tool="give_up", answer="made")
        .values_list("arguments", flat=True)
        .last()
    )
    if saved is None:
        return ""
    # A words-only replacement can still show the reason the earlier film was given up.
    if scene.kind != Scene.Kind.TEXT:
        latest = (
            scene.steps.filter(
                Q(pk=run.agent_fix.step_id) | Q(tool_call__scene_run=run), kind__in=_MAKING
            )
            .order_by("-pk")
            .first()
        )
        if (
            latest is None
            or not scene.steps.filter(pk=latest.pk, **SceneStep.made_for(scene)).exists()
        ):
            return ""
    alternative = saved.get("alternative")
    if isinstance(alternative, str) and alternative.strip():
        return f"Given up: {_short(alternative, words=14)}."
    return "Given up."


def _tries_left(used: int, *, running: bool) -> str:
    from .one_agent_filming import CLIP_TRIES, SAME_SCENE_TRIES

    count = f"Tries: {used}/{CLIP_TRIES}."
    if running:
        return count
    if used < SAME_SCENE_TRIES:
        return f"{count} Next: the scene as written, try {used + 1} of {SAME_SCENE_TRIES}."
    if used < CLIP_TRIES:
        phase_try = used + 1 - SAME_SCENE_TRIES
        return (
            f"{count} Next: a different scene with the same purpose, "
            f"try {phase_try} of {CLIP_TRIES - SAME_SCENE_TRIES}."
        )
    return f"{count} Next: keep the best take or give up."


def _clip_finding(clip: ProducedItem) -> str:
    ruling = clip.ruling or {}
    verdict = ruling.get("verdict")
    if verdict == "fail":
        findings = auto_fix.faults(ruling)
        return f"failed: {_short(findings[0], words=12)}" if findings else "failed"
    if clip.step is not None and clip.step.line and (transcript := work.clip_transcript(clip)):
        if script_words.tidy(transcript.text) != script_words.tidy(clip.step.line):
            return "the spoken words differ from the plan"
    if verdict == "unsure":
        detail = ruling.get("cannot_tell")
        return (
            f"judge could not check {_short(detail, words=8)}"
            if isinstance(detail, str) and detail
            else "judge could not tell"
        )
    if verdict == "pass":
        detail = ruling.get("detail_not_shown")
        return (
            f"passed, could not check {_short(detail, words=8)}"
            if isinstance(detail, str) and detail
            else "clean"
        )
    return "not checked"


def _price(job: Job) -> str:
    if job.words_page:
        # The agent's saved HTML is presentation, not structured price data.
        return ""
    if not job.end_card:
        return job.end_card_price
    return next(
        (
            part.text
            for part in CardParts.model_validate(job.end_card).drawn()
            if part.kind == PartKind.PRICE
        ),
        "",
    )


def _reminder_steps(
    job: Job, scenes: Sequence[Scene], unmade: Sequence[Scene], *, editing: bool
) -> dict[str, playbooks.Playbook]:
    if not scenes:
        return {"planning": "planning"} if job.product.page_html_key else {}
    steps: dict[str, playbooks.Playbook] = {}
    for scene in unmade:
        if scene.line:
            steps["making a speaking scene"] = "talking-scene"
        elif shows_person(scene):
            steps["making a scene with a person"] = "people"
        else:
            steps["making a product shot"] = "product-shot"
    if not steps and editing:
        steps["editing"] = "edit"
    return steps


def shows_person(scene: Scene) -> bool:
    """Whether the saved shot shows someone, including a shop model outside the cast."""
    return (
        bool(scene.saved_person_in_shot)
        or scene.on_screen in ("talking", "using")
        or scene.person_shown == Scene.PersonShown.HAS_FACE
        or scene.kind == Scene.Kind.TALKING
    )


def _short(value: str, *, words: int) -> str:
    text = value.split()
    return " ".join(text[:words]).rstrip(".") + ("…" if len(text) > words else "")
