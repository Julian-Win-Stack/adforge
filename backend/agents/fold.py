"""Render tool calls that were folded before folding was retired."""

from . import producer_history
from .models import ToolCall


def as_folded(call: ToolCall) -> str:
    """Render a fold line saved before folding was retired, with its recovery hint."""
    kept = producer_history.fold_line(call.tool, call.fold_line)
    contents = "whole answer and pictures" if call.pictures else "whole answer"
    return (
        f"{kept} Folded to one line; read_earlier_call with call id {call.call_id} "
        f"gives its {contents}."
    )
