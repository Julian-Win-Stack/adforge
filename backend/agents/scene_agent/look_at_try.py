from typing import ClassVar

from agents.loop import Refused, Tool, ToolResult
from agents.models import ToolCall

from . import media
from .keep_clip import clean_section_words


class LookAtTry(Tool):
    """See a try again: what its clip was sent (the pictures with their labels and the video
    pieces' frames), then its clip's frames and the judge's words. Try 0 is the earlier clip
    from before the current work."""

    name: ClassVar[str] = "look_at_try"
    number: int

    def run(self, call: ToolCall) -> ToolResult:
        fixing = call.agent_fix
        assert fixing is not None
        if self.number == 0 and fixing.first_clip_id is None:
            raise Refused("this scene has no earlier clip to show as try 0.")
        parts = media.try_parts(fixing, self.number)
        if parts is None:
            raise Refused(f"tries so far: 0 to {fixing.tries.count()}.")
        clip, ruling = parts
        label = f"Try {self.number}"
        sent, shown = media.try_shown(label, clip)
        said = (
            f"{label}: what its clip was sent, then the clip's frames. {sent}"
            if sent
            else f"{label}."
        )
        duration = (
            f" Source clip: {clip.seconds:g} seconds."
            if clip is not None and clip.seconds is not None
            else ""
        )
        clean = (
            f" {clean_section_words(clip)}"
            if clip is not None and "clean_section" in (clip.ruling or {})
            else ""
        )
        return ToolResult(f"{said}{duration} {media.judge_words(ruling)}{clean}", shown)
