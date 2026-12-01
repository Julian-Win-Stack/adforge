"""The Producer's picture budget keeps the latest visual answers in view (#822)."""

from agents import picture_budget
from gateway.types import Shown, ToolUse


def answer(tool: str, call_id: str, pictures: int, **arguments: str) -> ToolUse:
    return ToolUse(
        call_id=call_id,
        tool=tool,
        arguments=arguments,
        result=f"Answer {call_id}.",
        pictures=[
            Shown(label=f"Picture {number}", key=f"{call_id}/{number}.jpg")
            for number in range(pictures)
        ],
    )


def test_old_answer_pictures_fill_only_the_older_picture_budget() -> None:
    old_page = answer("read_page", "old-page", 4)
    old_look = answer("see", "old-look", 25, what="clip")
    fresh_look = answer("see", "fresh-look", 6, what="person")
    old_library = answer("see", "old-library", 11, what="library")
    fresh_library = answer("see_page", "fresh-library", 5)

    kept = picture_budget.fit(
        [old_page, old_look, fresh_look, old_library, fresh_library], most_pictures=50
    )

    assert [each.pictures for each in kept if isinstance(each, ToolUse)] == [
        [],
        old_look.pictures[:19],
        fresh_look.pictures,
        old_library.pictures,
        fresh_library.pictures,
    ]
    assert isinstance(kept[0], ToolUse)
    assert "Call see_page with from_library_number 1" in kept[0].result
    assert isinstance(kept[1], ToolUse)
    assert 'Call see again with {"what": "clip"}' in kept[1].result


def test_the_combined_pictures_in_a_request_respect_the_model_limit() -> None:
    old_look = answer("see", "old-look", 12, what="clip")
    fresh_look = answer("see", "fresh-look", 24, what="version")
    fresh_library = answer("see_page", "fresh-library", 30)

    kept = picture_budget.fit([old_look, fresh_look, fresh_library], most_pictures=50)

    assert [each.pictures for each in kept if isinstance(each, ToolUse)] == [
        [],
        fresh_look.pictures[:20],
        fresh_library.pictures,
    ]


def test_a_full_library_keeps_one_slot_for_the_latest_direct_look() -> None:
    fresh_look = answer("see", "fresh-look", 4, what="clip")
    fresh_library = answer("see_page", "fresh-library", 50, from_library_number="201")

    kept = picture_budget.fit([fresh_look, fresh_library], most_pictures=50)

    assert [each.pictures for each in kept if isinstance(each, ToolUse)] == [
        fresh_look.pictures[:1],
        fresh_library.pictures[:49],
    ]
    assert isinstance(kept[1], ToolUse)
    assert "1 of 50 pictures" in kept[1].result
    assert "Call see_page with from_library_number 201" in kept[1].result
