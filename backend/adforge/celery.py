import os
from typing import Any

from celery import Celery
from celery.worker.control import control_command

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "adforge.settings")

app = Celery("adforge")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@control_command()
def take_tasks_again(state: Any) -> dict[str, str]:
    """Undo Celery's own `cancel_consumer`, for a deploy that failed after it told this worker to
    stop taking tasks (deploy/deploy.sh). Celery's `add_consumer` isn't enough: its list of queues
    to read stays empty, so the worker takes nothing more once its connection to Redis drops."""

    def again() -> None:
        name = app.conf.task_default_queue
        state.consumer.app.amqp.queues.select([name])
        state.consumer.add_task_queue(name)

    state.consumer.call_soon(again)
    return {"ok": "taking tasks again"}
