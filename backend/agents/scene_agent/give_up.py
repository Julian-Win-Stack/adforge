from typing import ClassVar

from pydantic import Field

from agents.loop import Refused, Tool
from agents.models import ToolCall

REPLACEMENT_SHOT = (
    "Try drawing the shot from the same photo, filming another photo, or filming "
    "another action that serves the idea."
)


class GiveUp(Tool):
    """End this run when the scene cannot be made, explaining why to the producer."""

    name: ClassVar[str] = "give_up"
    reason: str = Field(description="The plain reason this scene cannot be made.")

    def run(self, call: ToolCall) -> str:
        from agents.plan_tools import first_build

        from . import current_run, finish, lifecycle

        if not self.reason.strip():
            raise Refused("say why the scene cannot be made.")
        assert call.agent_fix is not None
        window = current_run(call.agent_fix)
        if call.created_at < window.created_at:
            raise Refused("a new note arrived. Read it before choosing how to finish.")
        first_attempt_at_approved_ad = (
            first_build(call.agent_fix.step.scene.job)
            and window.asked_filing_id is None
            and not lifecycle.owner_asked(window)
        )
        finish(
            call.agent_fix,
            self.reason.strip(),
            expected=window,
            keep_unselected=not first_attempt_at_approved_ad,
        )
        return f"The scene's run gave up: {self.reason.strip()}"
