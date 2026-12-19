"""Replay the paid image requests of one owner part repair after a worker restart."""

from typing import Any

from agents.models import ToolCall
from gateway.gateway import charged_to, edit_picture
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter


class RepairEdits:
    def __init__(self, call: ToolCall, target: dict[str, object]) -> None:
        self.call = call
        self.target = target
        self.send = 0

    def __call__(self, **request: Any) -> str:
        # The same target can make the same logical sends with newly stored crop files.
        self.send += 1
        marker = {"target": self.target, "send": self.send, "route": request.get("picture_service")}
        receipt = (
            self.call.model_calls.filter(
                handoff__details__owner_part_repair__target=self.target,
                handoff__details__owner_part_repair__send=self.send,
            )
            .order_by("-pk")
            .first()
        )
        if receipt is None:
            with charged_to(self.call, save_picture_intent=True):
                return edit_picture(**request, details={"owner_part_repair": marker})
        if (
            receipt.purpose != request["purpose"]
            or receipt.handoff.get("prompt") != request["prompt"]
            or receipt.handoff.get("size") != request.get("size")
            or receipt.handoff["details"]["owner_part_repair"] != marker
        ):
            raise RuntimeError("The saved request does not match this part repair.")
        output = receipt.output or {}
        key = output.get("file")
        if receipt.outcome == ModelCall.Outcome.SUCCEEDED and isinstance(key, str):
            return key
        if receipt.error.startswith("BlockedBySafetyFilter:"):
            raise BlockedBySafetyFilter(
                receipt.error, of_what_was_made=output.get("safety_refused_output", False)
            )
        raise RuntimeError("The previous part repair request did not produce a confirmed edit.")
