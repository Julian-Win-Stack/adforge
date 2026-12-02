from typing import ClassVar

from pydantic import Field

from agents.loop import Refused, Tool
from agents.models import ToolCall

REPLACEMENT_SHOT = (
    "Try drawing the shot from the same photo, filming another photo or action "
    "that serves the idea, or dropping the shot if it still cannot be made."
)


class GiveUp(Tool):
    """End this run when the scene cannot be made, explaining why to the producer."""

    name: ClassVar[str] = "give_up"
    reason: str = Field(description="The plain reason this scene cannot be made.")

    def run(self, call: ToolCall) -> str:
        from . import current_run, finish

        if not self.reason.strip():
            raise Refused("say why the scene cannot be made.")
        assert call.agent_fix is not None
        window = current_run(call.agent_fix)
        if call.created_at < window.created_at:
            raise Refused("a new note arrived. Read it before choosing how to finish.")
        finish(call.agent_fix, self.reason.strip(), expected=window)
        return f"The scene's run gave up: {self.reason.strip()}"
