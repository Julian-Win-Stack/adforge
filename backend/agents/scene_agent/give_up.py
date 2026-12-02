from dataclasses import replace
from typing import ClassVar

from django.db import transaction
from pydantic import Field, create_model

from agents.loop import Refused, Tool
from agents.models import ToolCall
from gateway.types import ToolSpec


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

    @classmethod
    def spec(cls, *, asks_why: bool = False) -> ToolSpec:
        offered = super().spec(asks_why=asks_why)
        arguments = create_model(
            cls.__name__,
            __base__=offered.arguments,
            alternative=(str, Field(description=cls.model_fields["alternative"].description)),
        )
        return replace(offered, arguments=arguments)

    def run(self, call: ToolCall) -> str:
        from . import checkpoint_ending, current_run, finish

        reason = self.reason.strip()
        alternative = self.alternative.strip()
        if not reason:
            raise Refused("say why the scene cannot be made.")
        if "alternative" in call.arguments and not alternative:
            raise Refused("name another way to make this shot for the producer.")
        assert call.agent_fix is not None
        if alternative:
            reason += f" Alternative: {alternative}"
        with transaction.atomic():
            window = current_run(call.agent_fix)
            if call.created_at < window.created_at:
                raise Refused("a new note arrived. Read it before choosing how to finish.")
            # Older pending calls could keep the last usable clip as a fallback.
            if not finish(call.agent_fix, reason, expected=window, retain_latest=not alternative):
                raise Refused(
                    "this run has ended. Read the new note before choosing how to finish."
                )
            return checkpoint_ending(call, window, f"The scene's run gave up: {reason}")
