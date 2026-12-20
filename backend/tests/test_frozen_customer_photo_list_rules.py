"""The approved wording the Producer gets with customer photos (#1949)."""

from jobs.library_sheets import CUSTOMER_SHEET
from jobs.real_pictures import (
    CUSTOMER_HEADING,
    CUSTOMER_ORIGIN_LINE,
    CUSTOMER_PERSON,
    CUSTOMER_PHOTO_FACT,
)


def test_the_producer_learns_when_to_draw_from_a_customer_photo() -> None:
    assert (
        CUSTOMER_HEADING
        == "Customers' photos of this product, from the page's reviews, by library number:"
    )
    assert CUSTOMER_PHOTO_FACT == (
        "A customer's photo is a buyer's own picture of the product. It passed one automatic look "
        "as this product, which can be wrong; the shop's photos are certain. Use one only when no "
        "shop photo shows the side or the use a shot needs. A shot is drawn from it (its number in "
        "photo_this_way): the product is copied and the person and place are drawn new. It is "
        "never kept as the shot, pasted or shown on screen."
    )
    assert CUSTOMER_ORIGIN_LINE == "From a customer's photo on the shop's page."
    assert CUSTOMER_PERSON == "Shows a person."
    assert CUSTOMER_SHEET == "Customers' photos {numbers} (numbered on their sheet)"
