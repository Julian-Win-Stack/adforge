import os
from pathlib import Path
from typing import Any

from celery import Celery
from celery.signals import worker_init
from celery.worker.control import control_command

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "adforge.settings")

app = Celery("adforge")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@control_command()
def take_tasks_again(state: Any) -> dict[str, str]:
    """Have this worker take tasks: a new one that waits to be told (below), or an old one that a
    deploy told to stop taking them before it failed (deploy/deploy.sh). Celery's `add_consumer`
    isn't enough: its list of queues to read stays empty, so the worker takes nothing more once
    its connection to Redis drops."""

    def again() -> None:
        name = state.consumer.app.conf.task_default_queue
        state.consumer.app.amqp.queues.select([name])
        state.consumer.add_task_queue(name)

    state.consumer.call_soon(again)
    return {"ok": "taking tasks again"}


# A side-by-side deploy puts this file in a new worker's container before its first start, with
# the id of the machine's current boot in it (switch_worker in deploy/deploy.sh).
TAKE_NO_TASKS_YET = Path("/tmp/take-no-tasks-yet")
_BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


@worker_init.connect
def _take_no_tasks_until_told(sender: Any, **_: object) -> None:
    """Start without reading the queue when the deploy asks for it. The file goes first, so this
    worker started again, by a crash or a reboot, takes tasks by itself."""
    try:
        asked = TAKE_NO_TASKS_YET.read_text()
        TAKE_NO_TASKS_YET.unlink()
        if asked != _BOOT_ID.read_text():
            return
    except FileNotFoundError:
        return
    sender.app.amqp.queues.deselect([sender.app.conf.task_default_queue])
