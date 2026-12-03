"""A step of the retired scene-agent path that reaches a worker fails and says so."""

import pytest

from agents import tasks
from chat.models import Session
from jobs import notices
from jobs.models import Job, SceneStep

from .archived_cards import saved_run

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_retired_step_is_not_run_and_records_why() -> None:
    job = Job.start(Session.objects.create())
    scene = job.scenes.create(number=1, shows="A hand pours water into the mug.")
    step, _ = saved_run(scene)
    SceneStep.objects.filter(pk=step.pk).update(status=SceneStep.Status.RUNNING, finished_at=None)

    tasks.run_scene_step(step.pk)

    step.refresh_from_db()
    assert step.status == SceneStep.Status.FAILED
    job.refresh_from_db()
    kinds = [warning.get("kind") for warning in job.ad_warnings]
    assert notices.RETIRED_STEP_REFUSED.name in kinds
