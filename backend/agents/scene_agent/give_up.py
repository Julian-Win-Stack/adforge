from typing import ClassVar

from pydantic import Field

from agents.loop import Refused, Tool
from agents.models import ToolCall


class GiveUp(Tool):
    """End this run when the scene cannot be made, explaining why to the producer."""

    name: ClassVar[str] = "give_up"
    reason: str = Field(description="What you tried and why it did not work, in plain words.")
    alternative: str = Field(
        default="",
        description=(
            "A workable replacement for the same shot idea, such as a drawn shot from the "
            "same photo, another photo, or a different action."
        ),
    )

    def run(self, call: ToolCall) -> str:
        from . import current_run, finish

        reason = self.reason.strip()
        alternative = self.alternative.strip()
        if not reason:
            raise Refused("say why the scene cannot be made.")
        if "alternative" in call.arguments and not alternative:
            raise Refused("name another way to make this shot for the producer.")
        assert call.agent_fix is not None
        window = current_run(call.agent_fix)
        if call.created_at < window.created_at:
            raise Refused("a new note arrived. Read it before choosing how to finish.")
        if alternative:
            reason += f" Alternative: {alternative}"
        # Pending calls from older releases did not include an alternative and kept the
        # latest clip as a fallback. A hand-back with a replacement declines that take.
        finish(call.agent_fix, reason, expected=window, retain_latest=not alternative)
        return f"The scene's run gave up: {reason}"
