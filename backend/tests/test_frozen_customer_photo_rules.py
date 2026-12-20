def test_the_customer_photo_look_asks_the_agreed_questions() -> None:
    from jobs.customer_photo_screen import CUSTOMER_LABEL, QUESTION, SHOP_LABEL

    assert QUESTION == (
        "The first picture is a customer's photo from the reviews of a shop's product page. "
        "The pictures after it are the shop's own photos of the product: {name}.\n"
        "Answer about the customer's photo:\n"
        "- same_product: is the product in it the same product as in the shop's photos "
        "(the same thing, not another item, not something else)? yes, no, or cant_tell.\n"
        "- box: a tight box around the part of the product that can be seen, as percent of the "
        "photo's width and height (left, top, right, bottom, 0 to 100). A box of zero size "
        "if it is not there.\n"
        "- sharp: is that part sharp enough to see its details? yes or no.\n"
        "- side: which side of the product faces the camera.\n"
        "- how: how the product is in the photo.\n"
        "- colour: the product's colour, one or two words."
    )
    assert CUSTOMER_LABEL == "Customer's photo:"
    assert SHOP_LABEL == "Shop photo {number}:"
