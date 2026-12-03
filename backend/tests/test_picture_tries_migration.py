"""Existing scene runs keep each kind's consumed tries across the budget split."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from chat.models import Session
from jobs.models import Job, ProducedItem, SceneAgentRun

from .archived_cards import saved_run

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("ends", [0, 2])
def test_existing_picture_tries_are_split_without_losing_paid_work(ends: int) -> None:
    job = Job.start(Session.objects.create())
    scene = job.scenes.create(number=1, shows="A hand pours water into the mug.")
    step, fix = saved_run(scene)
    run = fix.scene_runs.get()
    run.starting_pictures, run.end_pictures = 3, ends
    run.save(update_fields=["starting_pictures", "end_pictures"])
    for kind, count in (
        (ProducedItem.Kind.STARTING_PICTURE, 3),
        (ProducedItem.Kind.END_PICTURE, ends),
    ):
        for version in range(1, count + 1):
            job.produced.create(
                scene=scene,
                step=step,
                kind=kind,
                version=version,
                file=f"archive/{kind}-{version}.png",
                sent={"run": run.pk},
            )

    before = [("jobs", "0092_produced_end_card")]
    after = [("jobs", "0093_separate_picture_tries")]
    executor = MigrationExecutor(connection)
    try:
        executor.migrate(before)
        old = executor.loader.project_state(before).apps.get_model("jobs", "SceneAgentRun")
        assert old.objects.get(pk=run.pk).pictures == 3 + ends
        MigrationExecutor(connection).migrate(after)
    finally:
        # Back to every migration, so later tests on this database see today's tables.
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())
    kept = SceneAgentRun.objects.get(pk=run.pk)
    assert (kept.starting_pictures, kept.end_pictures) == (3, ends)
    assert list(job.produced.order_by("id").values_list("sent__run", flat=True)) == [run.pk] * (
        3 + ends
    )
