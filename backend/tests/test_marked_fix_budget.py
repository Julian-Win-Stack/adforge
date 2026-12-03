"""Marked frames use the same budget as the other pictures the agent sees."""

from agents import picture_budget
from gateway.types import Said, Shown, ToolUse


def test_marked_pictures_get_room_when_first_read_then_age_out() -> None:
    frames = [Shown(label=f"Fix {n}: whole picture", key=f"frame-{n}.jpg") for n in range(1, 3)]
    message = Said(by="user", text="The owner marked 2 fixes.", pictures=frames, marked_message=12)
    library = ToolUse(
        call_id="page",
        tool="see_page",
        arguments={},
        result="Showing the library.",
        pictures=[Shown(label=f"Sheet {n}", key=f"sheet-{n}.jpg") for n in range(1, 4)],
    )

    first = picture_budget.fit([library, message], most_pictures=3, fresh_marked_messages={12})
    assert first[0].pictures == library.pictures[:1]
    assert first[1].pictures == frames

    later = picture_budget.fit([message, library], most_pictures=3)
    assert later[1].pictures == library.pictures
    assert isinstance(later[0], Said)
    assert later[0].pictures == []
    assert 'Call see with what "marked_fixes" and number 12' in later[0].text
