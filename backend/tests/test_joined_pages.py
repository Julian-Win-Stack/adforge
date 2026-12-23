"""What a product joined from several pages is made of. No database."""

from jobs import joined_pages

SHIRT, SKIRT, BELT = "Linen Shirt", "Wool Skirt", "Leather Belt"


def test_every_piece_keeps_a_real_photo_before_any_sends_a_second() -> None:
    every = [
        joined_pages.Piece(SHIRT),
        joined_pages.Piece(SKIRT, frozenset({5})),
        joined_pages.Piece(BELT, frozenset({6, 7})),
    ]
    real = {1, 2, 5, 6, 7}

    dropped = joined_pages.to_drop(every, real, [], [5, 6, 7, 1, 2, 30], 3)
    assert dropped == [1, 3, 5]
    # A photo kept anyway lets its piece's others go.
    assert joined_pages.to_drop(every, real, [7], [5, 6], 2) == [1]
