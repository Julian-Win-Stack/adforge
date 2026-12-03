"""Remember a scene image request before it leaves for the picture service."""

from agents.loop import Refused
from gateway.models import ModelCall
from jobs.models import SceneStep


def recover_picture(step: SceneStep, purpose: str) -> ModelCall | None:
    """Reuse the provider's saved answer, or stop a request with uncertain billing."""
    earlier = step.tool_call.model_calls.filter(
        purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED
    ).first()
    if step.prompt and (earlier is None or not earlier.output):
        raise Refused(
            "The earlier picture request could not be confirmed after the worker stopped. "
            "Start a new picture if this scene still needs one."
        )
    return earlier


def mark_picture_request(step: SceneStep, prompt: str) -> None:
    """Write the request once, only while this worker owns the step."""
    reserved = SceneStep.objects.filter(
        pk=step.pk, taken_at=step.taken_at, status=SceneStep.Status.RUNNING, prompt=""
    ).update(prompt=prompt)
    if not reserved:
        raise Refused("This picture step is no longer available to submit. Read its result.")
