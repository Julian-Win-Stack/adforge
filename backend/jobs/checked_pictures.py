"""A picture made by the picture model and checked, drawn again while its check fails: the
redraw-with-check a library step builds on (spec #210 points 6 and 8). The step says how a
picture is made and how it is checked; this says how many times, and when to give up.

A refusal by the picture model's safety filter is taken as a failed check: the picture is
asked for again once, and a second refusal ends the tries (spec 2 item 18). Whatever the
step falls back to, and how it says so, is the step's."""

from collections.abc import Callable
from dataclasses import dataclass

from gateway.gateway import AZURE_PICTURES
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, PictureEditHandoff

from .models import Job

# A picture whose check fails is drawn again at most this many times (spec #210 point 8).
MOST_REDRAWS = 2
# The picture model's safety filter may refuse at most this many times before the step
# gives up: the first refusal is asked again once.
MOST_REFUSALS = 2


@dataclass(frozen=True)
class Checked:
    """What came of the tries: the picture that passed its check, or None, with what each
    failing check found and each refusal, oldest first."""

    file: str | None
    problems: list[str]


def made_and_checked(make: Callable[[int], str], check: Callable[[str], str | None]) -> Checked:
    """A picture `make` makes (given the try's index, from 0, so a step run again can hand
    back the picture paid for at that try) that `check` passes: `check` gives what is wrong
    with it, or None. Made again while its check fails, at most MOST_REDRAWS times, and
    given up on at the MOST_REFUSALS-th refusal."""
    problems: list[str] = []
    refusals = 0
    for tries in range(MOST_REDRAWS + 1):
        try:
            file = make(tries)
        except BlockedBySafetyFilter as error:
            refusals += 1
            problems.append(f"the picture model's safety filter refused it ({error})")
            if refusals >= MOST_REFUSALS:
                break
            continue
        problem = check(file)
        if problem is None:
            return Checked(file=file, problems=problems)
        problems.append(problem)
    return Checked(file=None, problems=problems)


# How a call the picture model's safety filter refused is recorded (gateway._recorded).
_REFUSED = f"{BlockedBySafetyFilter.__name__}: "


def tried_before(
    job: Job, purpose: str, prompt: str, pictures: list[str]
) -> list[str | BlockedBySafetyFilter]:
    """Each try `job` made before at the picture edit for `purpose` from `pictures` with
    `prompt`, oldest first: the picture made, or the safety filter's refusal. A call that
    failed any other way made no try, nor did one Azure's filter refused, which another model
    drew. A step run again, as after a worker stopped, hands
    these back to `made_and_checked` in turn, so it pays for no try twice."""
    handoff = PictureEditHandoff(prompt=prompt, pictures=pictures).model_dump()
    calls = job.model_calls.filter(purpose=purpose, handoff=handoff).order_by("created_at", "id")
    tried: list[str | BlockedBySafetyFilter] = []
    for call in calls:
        if call.outcome == ModelCall.Outcome.SUCCEEDED and call.output is not None:
            tried.append(str(call.output["file"]))
        elif call.error.startswith(_REFUSED) and call.provider != AZURE_PICTURES:
            tried.append(BlockedBySafetyFilter(call.error.removeprefix(_REFUSED)))
    return tried
