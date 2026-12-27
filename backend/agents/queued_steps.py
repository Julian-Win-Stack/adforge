"""Which scene steps wait in the task queue, not handed to any worker yet."""

import json
from base64 import b64decode
from typing import Any

from celery import current_app

# Its Celery name: agents/tasks.py, which defines it, uses this module.
_RUN_SCENE_STEP = "agents.tasks.run_scene_step"


def waiting() -> set[int]:
    """The ids of the scene steps in the queue. A worker takes a task off this list as it is
    handed it, before it starts it."""
    with current_app.connection_for_read() as queue:
        # Celery's Redis channel, whose own type isn't in the stubs.
        channel: Any = queue.default_channel
        messages = channel.client.lrange(current_app.conf.task_default_queue, 0, -1)
    return {step for message in messages if (step := _step_in(message)) is not None}


def _step_in(message: bytes) -> int | None:
    """The step a queued message has a worker run, or None for another task."""
    sent = json.loads(message)
    if sent["headers"].get("task") != _RUN_SCENE_STEP:
        return None
    args, _, _ = json.loads(b64decode(sent["body"]))
    return int(args[0])
