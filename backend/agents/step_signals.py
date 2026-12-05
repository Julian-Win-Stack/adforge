"""What the chat is told of each scene's starting picture and clip, so it can tell from the
messages alone when one is being made, and when that ended: a notice as the step starts, the
message showing what it made, or a notice that nothing was. No model is given any of them:
the producer leaves out notices and messages with no words, and learns of each step from its
result.

Nothing made is the developer's to know, not the shop owner's (spec #272): it is recorded,
and the chat gets a notice with no words, which the scene's card reads its state from and
the chat doesn't show. An unusable file the owner sent gets its reason in words."""

from chat import messages, picture_progress
from chat.models import Message
from gateway.gateway import EDIT_SIZE
from jobs import notices
from jobs.models import HISTORICAL_SCENE_WORK, ProducedItem, SceneStep

# The scene steps the chat follows, and their names in what it is told. A line's audio and
# its transcript are the producer's to judge, so the shop owner isn't told of them.
FOLLOWED: dict[str, tuple[Message.StepKind, str]] = {
    HISTORICAL_SCENE_WORK: (Message.StepKind.CLIP, "clip"),
    SceneStep.Kind.STARTING_PICTURE: (Message.StepKind.STARTING_PICTURE, "starting picture"),
    SceneStep.Kind.DRAW_SCENE_PICTURE: (Message.StepKind.STARTING_PICTURE, "starting picture"),
    SceneStep.Kind.END_SCENE_PICTURE: (Message.StepKind.STARTING_PICTURE, "end picture"),
    SceneStep.Kind.CLIP: (Message.StepKind.CLIP, "clip"),
    SceneStep.Kind.FILM_SCENE: (Message.StepKind.CLIP, "clip"),
}


def signal(step: SceneStep, state: Message.StepState) -> messages.StepSignal | None:
    """What a message about `step` says of it, or None for a step the chat doesn't follow."""
    followed = FOLLOWED.get(step.kind)
    if followed is None:
        return None
    return messages.StepSignal(step.scene.number, followed[0], state, ad=step.scene.job.number)


def say_started(step: SceneStep) -> None:
    """Tell the chat the step started, if it follows it, and whether its scene's picture or
    clip is being made for the first time or made again."""
    started = signal(step, Message.StepState.STARTED)
    if started is None:
        return
    _, name = FOLLOWED[step.kind]
    # One made before was shown, so this one is made again.
    made_kind = SceneStep.Kind.CLIP if step.kind == SceneStep.Kind.FILM_SCENE else step.kind
    again = step.scene.steps.filter(
        kind=made_kind, status=SceneStep.Status.FINISHED, produced__isnull=False
    ).exists()
    messages.add(
        step.tool_call.session,
        role=Message.Role.NOTICE,
        level=Message.Level.INFO,
        text=f"{'Remaking' if again else 'Making'} scene {started.scene}'s {name}.",
        step=started,
    )
    if (
        started.kind == Message.StepKind.STARTING_PICTURE
        and name == "starting picture"
        and not step.scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    ):
        picture_progress.start(step.tool_call, EDIT_SIZE, step=step)


def say_made(step: SceneStep) -> None:
    """Tell the scene's card the step made its clip or end picture, which the chat itself
    doesn't show. Not for a dropped ad's step, nor while the work is on hold: then the card
    is told only if the work carries on unchanged (agents/tasks.py:show_held_results)."""
    from chat.models import Session
    from jobs.models import Job

    session = step.tool_call.session
    if Job.with_dropped.filter(pk=step.scene.job_id, dropped_at__isnull=False).exists():
        return
    if Session.objects.filter(pk=session.pk, on_hold_since__isnull=False).exists():
        return
    messages.add(session, role=Message.Role.NOTICE, step=signal(step, Message.StepState.MADE))


def say_not_made(step: SceneStep, why: str, *, owner_can_help: bool = False) -> None:
    """Record that the step ended with nothing made, if the chat follows it, and `why` in plain
    words (case C12b), and tell the scene's card. An unusable owner file is explained
    without asking for another."""
    ended = signal(step, Message.StepState.NOT_MADE)
    if ended is None:
        return
    _, name = FOLLOWED[step.kind]
    text = f"Scene {ended.scene}'s {name} couldn't be made: {why}"
    job = step.scene.job
    if owner_can_help:
        notices.post_notice(job, notices.OWNER_FILE_UNUSABLE, text, Message.Level.INFO, step=ended)
    else:
        _not_made_quietly(step, ended, notices.STEP_NOT_MADE, text, Message.Level.PROBLEM)


def _not_made_quietly(
    step: SceneStep,
    ended: messages.StepSignal,
    kind: notices.Kind,
    text: str,
    level: Message.Level,
) -> None:
    """Record `text`, a notice of `kind` for the developer, and give the chat the step's end
    in a notice with no words, for the scene's card alone."""
    notices.post_notice(step.scene.job, kind, text, level, step=ended)
    messages.add(
        step.tool_call.session, role=Message.Role.NOTICE, level=Message.Level.INFO, step=ended
    )


def say_cancelled(step: SceneStep) -> None:
    """Tell the chat the step was cancelled by the shop owner's pause before it started, if it
    follows it: nothing was made or paid for."""
    ended = signal(step, Message.StepState.NOT_MADE)
    if ended is None:
        return
    _, name = FOLLOWED[step.kind]
    messages.add(
        step.tool_call.session,
        role=Message.Role.NOTICE,
        level=Message.Level.INFO,
        text=f"Scene {ended.scene}'s {name} was cancelled by the pause before it started.",
        step=ended,
    )


def say_stopped_by_pause(step: SceneStep, how_far: str) -> None:
    """Record that the shop owner's pause stopped the running step before its next paid
    request, and tell the scene's card in a notice with no words: the chat's own "Paused"
    line already told the owner, so nothing new is said to them."""
    _, name = FOLLOWED.get(step.kind, (None, "step"))
    text = f"Scene {step.scene.number}'s {name} was stopped by the pause. {how_far}"
    ended = signal(step, Message.StepState.NOT_MADE)
    if ended is not None:
        _not_made_quietly(step, ended, notices.STEP_STOPPED_BY_PAUSE, text, Message.Level.INFO)
    else:
        notices.post_notice(step.scene.job, notices.STEP_STOPPED_BY_PAUSE, text, Message.Level.INFO)
