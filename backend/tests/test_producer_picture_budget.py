"""The Producer's picture budget keeps the latest visual answers in view (#822)."""

import pytest

from agents import picture_budget
from gateway.types import Shown, ToolUse

pytestmark = pytest.mark.usefixtures("producer_starts_page_read")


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
    old_see = answer("see", "old-see", 25, what="clip")
    latest_see = answer("see", "latest-see", 6, what="person")
    old_library = answer("see", "old-library", 11, what="library")
    fresh_library = answer("see_page", "fresh-library", 5)

    kept = picture_budget.fit(
        [old_page, old_see, latest_see, old_library, fresh_library], most_pictures=50
    )

    assert [each.pictures for each in kept if isinstance(each, ToolUse)] == [
        [],
        old_see.pictures[:19],
        latest_see.pictures,
        old_library.pictures,
        fresh_library.pictures,
    ]
    assert isinstance(kept[0], ToolUse)
    assert "Call see_page with from_library_number 1" in kept[0].result
    assert isinstance(kept[1], ToolUse)
    assert 'Call see again with {"what": "clip"}' in kept[1].result


def test_the_combined_pictures_in_a_request_respect_the_model_limit() -> None:
    older = answer("see", "older", 12, what="clip")
    latest_see = answer("see", "latest-see", 25, what="version")
    latest_library = answer("see", "latest-library", 25, what="library")

    kept = picture_budget.fit([older, latest_see, latest_library], most_pictures=50)

    assert [each.pictures for each in kept if isinstance(each, ToolUse)] == [
        [],
        latest_see.pictures,
        latest_library.pictures,
    ]


def test_a_legacy_full_library_preserves_the_latest_direct_see_answer() -> None:
    latest_see = answer("see", "latest-see", 4, what="clip")
    latest_library = answer("see_page", "latest-library", 50, from_library_number="201")

    kept = picture_budget.fit([latest_see, latest_library], most_pictures=50)

    assert [each.pictures for each in kept if isinstance(each, ToolUse)] == [
        latest_see.pictures,
        latest_library.pictures[:46],
    ]
    assert isinstance(kept[1], ToolUse)
    assert "4 of 50 pictures" in kept[1].result
    assert "Call see_page with from_library_number 201" in kept[1].result


def test_recovered_pictures_have_room_alongside_the_latest_direct_look_and_library() -> None:
    look = answer("see", "look", 2, what="clip")
    library = answer("see_page", "library", 2)
    restored = answer("read_earlier_call", "restored", 4)

    kept = picture_budget.fit([look, library, restored], most_pictures=6)

    assert [each.pictures for each in kept if isinstance(each, ToolUse)] == [
        look.pictures[:1],
        library.pictures[:1],
        restored.pictures,
    ]
