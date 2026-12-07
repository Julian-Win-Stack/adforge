"""Checkpoints of the changes that mean filming scenes again: a voice change and a restored
version. A call run again after a worker restart finds its checkpoint and changes nothing
twice."""

import json
from typing import Any

VOICE_CHANGED = "voice-change-applied:v1 "
VERSION_RESTORED = "is restored for filming again."


def voice_change_checkpoint(*, voice_changed: bool) -> str:
    """Encode both the persisted result prefix and the lookup for an actual voice change."""
    return VOICE_CHANGED + json.dumps({"voice_changed": voice_changed}) + "\n"


OLD_APPROVAL_BOXES = ("approval", "confirmation", "cost_quote")


def without_old_approval_boxes(arguments: Any) -> Any:
    """A call's arguments without the approval boxes that calls saved before #1376 carry."""
    if isinstance(arguments, dict) and any(box in arguments for box in OLD_APPROVAL_BOXES):
        return {name: value for name, value in arguments.items() if name not in OLD_APPROVAL_BOXES}
    return arguments
