"""Pin the part reference picker's question and photo labels."""

from jobs import part_photos


def test_the_part_photo_picker_asks_for_one_clear_same_side_reference() -> None:
    assert part_photos.INSTRUCTIONS == (
        "The first picture is the shot of a video ad. The handoff names a product part that was "
        "drawn wrong in that shot. The following pictures are real photos of the product, marked "
        "with their library numbers. Which ONE photo shows that part most clearly from the same "
        "side as the shot shows it? Answer its library number. Answer null if none shows that "
        "part from that side."
    )
    assert part_photos.SHOT_LABEL == "The shot"
    assert part_photos.LIBRARY_LABEL == "Library photo {number}"
    assert (
        part_photos.OWNER_PHOTO_LABEL
        == "The shop owner's photo attached to their product correction."
    )
