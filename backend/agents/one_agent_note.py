"""The one-agent note, assembled from plans, scene runs and saved work."""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from math import floor, isfinite

from django.db.models import Q

from jobs import auto_fix, cast, library_items, product_card, real_pictures, script_words, work
from jobs.card_parts import CardParts, PartKind
from jobs.clothes_ad import makes_longer_shots
from jobs.library import OWNER_FOOTAGE
from jobs.models import AgentFixTry, Job, ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.picture_rules import (
    BEFORE_PICTURES_PREFIX,
    CLOTHES_AD_KEEP_MOVING,
    CLOTHES_AD_STAY_IN_PLACE,
    PEOPLE_BEFORE_PICTURES,
)

from . import reusable_media
from .models import PLAN_DETAIL

_MAKING = (SceneStep.Kind.DRAW_SCENE_PICTURE, SceneStep.Kind.FILM_SCENE)


def for_ad(
    job: Job,
    scenes: Sequence[Scene],
    *,
    date: str,
    chat_pictures: Mapping[str, int],
    waits_after_filter: bool,
) -> str:
    """The ad's state, short: its idea, people, one line per scene, music, words and join."""
    name = product_card.card_of(job).name
    option = job.product_option or (job.chosen_plan or {}).get("product_option")
    product = ", ".join(
        part for part in (name, option, _price(job)) if isinstance(part, str) and part
    )
    lines = [f"Today: {date}." + (f" Product: {product}." if product else "")]
    if waits_after_filter:
        lines.append(f"Ad {job.number} waits for the owner after a safety-filter stop.")
    if library := library_items.ad_library_line(job):
        lines.append(library)
    if job.idea:
        lines.append(f"IDEA: {job.idea}")
    elif title := _accepted_idea_title(job):
        lines.append(f"Accepted idea: {title}")
    if job.cast is not None:
        people = []
        for member in cast.members(job):
            person = member.name
            portrait = cast.portrait(job, member.name)
            if portrait is not None and (number := chat_pictures.get(portrait.file)) is not None:
                person += f" (picture {number})"
            people.append(person)
        if people:
            lines.append(f"People: {', '.join(people)}.")
    elif job.person_looks:
        person = f"People: {_short(job.person_looks, words=10)}"
        portrait = work.latest(job, ProducedItem.Kind.PORTRAIT)
        if portrait is not None and (number := chat_pictures.get(portrait.file)) is not None:
            person += f" (picture {number})"
        lines.append(f"{person}.")
    saved: dict[int | None, list[ProducedItem]] = defaultdict(list)
    if job.session_id is not None:
        pictures = reusable_media.pictures(job.session_id).filter(job=job).only("kind", "scene_id")
        for picture in pictures.order_by("pk"):
            saved[picture.scene_id].append(picture)
    if pictures_of_ad := saved[None]:
        lines.append(f"Saved pictures: {', '.join(map(reusable_media.label, pictures_of_ad))}.")
    lines.extend(("", "SCENES"))
    if scenes:
        for scene in scenes:
            state = _scene_state(scene, saved[scene.pk])
            lines.append(_scene_line(scene, state))
    else:
        lines.append("No scenes saved.")
    music = work.latest(job, ProducedItem.Kind.MUSIC)
    joined = work.latest(job, ProducedItem.Kind.FINISHED_AD)
    lines.append(
        f"Music: {'ready' if music else 'not made'}. "
        f"Words on screen: {'saved' if job.words_page else 'not written'}. "
        f"Joined ad: {f'version {joined.version}' if joined else 'none'}."
    )
    return "\n".join(lines)


def _accepted_idea_title(job: Job) -> str:
    chosen = job.chosen_plan or {}
    idea = chosen.get("idea")
    if isinstance(idea, dict) and isinstance(title := idea.get("title"), str):
        return title
    owner_idea = chosen.get("owner_idea")
    return owner_idea if isinstance(owner_idea, str) else ""


def _scene_line(scene: Scene, states: Sequence[str]) -> str:
    key = ""
    if scene.pk == scene.job.key_moment_id:
        action = _short(scene.job.key_moment_action, words=20)
        happens = f": {action}" if action else ""
        face = f"; face in view: {scene.job.key_moment_face}" if scene.job.key_moment_face else ""
        key = f" [key moment{happens}{face}]"
    purpose = f" (purpose: {scene.purpose})" if scene.purpose else ""
    shown = f": {_short(scene.shows, words=12)}." if scene.shows else "."
    distance = f" ({scene.distance})" if scene.distance else ""
    setting = (
        f" Setting{distance}: {scene.product_setting.rstrip('.')}." if scene.product_setting else ""
    )
    return f"{scene.number}{key}{purpose}{shown}{setting} {' '.join(states)}"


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
    if reusable_media.kept_clip(scene) is not None:
        return True
    run = latest_run(scene)
    return bool(run is not None and run.finished_at is not None and _give_up(scene, run))


def scene_now(scene: Scene, *, finishing: SceneStep | None = None) -> str:
    """The scene's state as the note's scene line gives it: what is kept or being made, the
    latest try, and the tries used with what the next try is. `finishing` is a step whose end
    is being written now, so it no longer counts as running."""
    saved: list[ProducedItem] = []
    if scene.job.session_id is not None:
        saved = list(
            reusable_media.pictures(scene.job.session_id)
            .filter(job=scene.job, scene=scene)
            .only("kind", "scene_id")
            .order_by("pk")
        )
    states = _scene_state(scene, saved, finishing=finishing)
    return " ".join(states)


def _scene_state(
    scene: Scene, saved: Sequence[ProducedItem], *, finishing: SceneStep | None = None
) -> list[str]:
    run = latest_run(scene)
    given_up = _give_up(scene, run) if run is not None and run.finished_at is not None else ""
    if scene.kind == Scene.Kind.TEXT:
        return ["Words only.", *([given_up] if given_up else [])]
    picture = scene.current_picture()
    other_pictures = [
        reusable_media.label(item) for item in saved if picture is None or item.pk != picture.pk
    ]
    saved_labels = [f"Saved pictures: {', '.join(other_pictures)}."] if other_pictures else []
    if (clip := reusable_media.kept_clip(scene)) is not None:
        number = _kept_try(scene, clip)
        selected = f"Kept try {number}." if number is not None else "Clip kept."
        marked = (
            work.clip_time_range(scene.key_moment_seconds, clip.pk)
            if scene.pk == scene.job.key_moment_id
            else None
        )
        duration = _length(clip)
        return [
            selected,
            *([f"Key moment at clip seconds {marked[0]:g} to {marked[1]:g}."] if marked else []),
            f"Check: {_clip_finding(clip)}.",
            f"Clip {clip.pk}.",
            *([duration] if duration else []),
            *([f"Picture {picture.pk}."] if picture is not None else []),
            *saved_labels,
            *([given_up] if given_up else []),
        ]
    states = []
    if picture is not None:
        states.append(f"Picture {picture.pk}.")
        if status := (picture.ruling or {}).get("status"):
            states.append(f"Picture check: {status}.")
    in_work = scene.steps.filter(
        kind__in=_MAKING, status=SceneStep.Status.RUNNING, **SceneStep.made_for(scene)
    )
    if finishing is not None:
        in_work = in_work.exclude(pk=finishing.pk)
    running = in_work.first()
    if running is not None:
        making = "Filming" if running.kind == SceneStep.Kind.FILM_SCENE else "Making the picture"
        states.append(f"{making}.")
    if given_up:
        return [*states, *saved_labels, given_up]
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
                states.append(f"Clip {attempt.clip.pk}.")
                if duration := _length(attempt.clip):
                    states.append(duration)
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
    if not states and scene.owner_video is not None:
        # Planned as the owner's own footage: nothing is drawn or filmed for it.
        return [
            f"Plays owner video {scene.owner_video} as filmed: nothing is drawn or filmed for it.",
            *saved_labels,
        ]
    if not states:
        states.append("Not made.")
    states.extend(saved_labels)
    # A finished run's count carries on to the scene's next Producer run (#1130).
    used = run.clips if run is not None else 0
    states.append(_tries_left(scene, used, running=running is not None))
    return states


def _length(clip: ProducedItem) -> str:
    milliseconds = (clip.seconds or 0.0) * 1000
    # Round down so a window as long as the clip reads as fitting inside it.
    if isfinite(milliseconds) and milliseconds > 0:
        return f"{floor(milliseconds) / 1000:g} s long."
    return ""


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


def _tries_left(scene: Scene, used: int, *, running: bool) -> str:
    from . import fix_steps
    from .one_agent_filming import CLIP_TRIES, SAME_SCENE_TRIES

    count = f"Tries: {used}/{CLIP_TRIES}."
    if running:
        return count
    if used < CLIP_TRIES and (fix := fix_steps.next_after_last_take(scene)):
        return f"{count} Next: {fix}."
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
    if OWNER_FOOTAGE in (clip.sent or {}):
        return "the owner's own footage, not checked"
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


def shows_person(scene: Scene) -> bool:
    """Whether the saved shot shows someone, including a shop model outside the cast."""
    return (
        bool(scene.saved_person_in_shot)
        or scene.on_screen in ("talking", "using")
        or scene.person_shown == Scene.PersonShown.HAS_FACE
        or scene.kind == Scene.Kind.TALKING
    )


def is_people_shot(scene: Scene) -> bool:
    """Whether a saved scene shows someone the picture and video models will direct."""
    if (
        scene.kind in (Scene.Kind.TALKING, Scene.Kind.TEXT)
        or scene.on_screen in ("talking", "text")
        or scene.owner_video is not None
    ):
        return False
    if shows_person(scene):
        return True
    plan = scene.job.chosen_plan
    detail = plan.get(PLAN_DETAIL) if isinstance(plan, dict) else None
    boxes = detail.get("scenes") if isinstance(detail, dict) else None
    if (
        not isinstance(boxes, list)
        or not 0 < scene.number <= len(boxes)
        or not all(isinstance(box, dict) for box in boxes)
    ):
        return False
    hands = boxes[scene.number - 1].get("hands")
    return (
        isinstance(hands, str)
        and bool(hands.strip())
        and not hands.lstrip().casefold().startswith("no people")
        # A legacy edit may have left the saved boxes out of step with the plan.
        and len(boxes) == scene.job.scenes.count()
    )


def with_before_pictures(
    answer: str,
    job: Job,
    new_numbers: Collection[int],
    *,
    planned_numbers: Collection[int] = (),
) -> str:
    """Save the people and planned-picture guidance with the completed plan answer."""
    scenes = list(
        Scene.objects.filter(job=job, number__in=set(new_numbers) | set(planned_numbers))
        .select_related("job")
        .order_by("number")
    )
    people = [
        str(scene.number)
        for scene in scenes
        if scene.number in new_numbers and is_people_shot(scene)
    ]
    if people:
        subject = (
            f"Scene {people[0]} shows" if len(people) == 1 else f"Scenes {', '.join(people)} show"
        )
        answer += f"\n\n{BEFORE_PICTURES_PREFIX}{subject} a person. {PEOPLE_BEFORE_PICTURES}"
    if guidance := real_pictures.before_pictures(
        job, (scene for scene in scenes if scene.number in planned_numbers)
    ):
        answer += f"\n\n{guidance}"
    return answer


def end_picture_changed(scene: Scene) -> str:
    """What a shot is told when its plan now answers differently whether it ends on an end
    picture. The note before filming came with its starting picture, so it followed the earlier
    answer. A shot without a current picture gets the right note with its next one."""
    if (
        not scene.ends_on_end_picture
        or not is_people_shot(scene)
        or not makes_longer_shots(scene.job)
        or scene.current_picture() is None
    ):
        return ""
    if scene.ends_on_end_picture == "yes":
        return f"\n\nScene {scene.number} now ends on an end picture. {CLOTHES_AD_STAY_IN_PLACE}"
    return f"\n\nScene {scene.number} does not end on an end picture. {CLOTHES_AD_KEEP_MOVING}"


def shows_product_only(scene: Scene) -> bool:
    return scene.kind != Scene.Kind.TEXT and not shows_person(scene)


def _short(value: str, *, words: int) -> str:
    text = value.split()
    return " ".join(text[:words]).rstrip(".") + ("…" if len(text) > words else "")
