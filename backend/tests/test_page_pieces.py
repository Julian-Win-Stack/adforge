"""The small functions that reading a page is built from, each with its tricky inputs."""

import io
import json
from typing import Any

import PIL.Image
import PIL.ImageDraw
import pytest

from evals.regression.legacy_page_text import match_back
from jobs import photos, picker_grids, work
from jobs.page import DECLARED_DATA_HEADING
from jobs.page_text import (
    MAX_BLOCK_CHARS,
    PRICES_HEADING,
    FilterAnswer,
    declared_claims,
    keep_blocks,
    prices,
    record_prices,
    split_blocks,
)
from jobs.photos import (
    Copies,
    ShownLines,
    best_url,
    readable,
    record_photo_urls,
    too_small,
)

from .conftest import photo

# The page a model copied from, as plain text.
STUDIO = "The mug is thrown by hand in our Leeds studio and glazed in sage green."
PAGE = f"""Stoneware Mug
{STUDIO} It's “dishwasher safe”, and it holds 350 ml.
Colours: sage green, cream, charcoal, oat, rust, slate blue, moss, sand, plum, ink
You may also like the Stoneware Bowl, thrown in the same studio."""


def test_picked_videos_share_one_limit_and_keep_gallery_players_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(photos, "MOST_VIDEOS", 2)
    marks = {"vids": [{"n": n, "src": f"https://shop.example/{n}.mp4"} for n in range(1, 4)]}
    picked = photos.PickedPhotos(
        product="Mug",
        gallery_images=[],
        more_images=[],
        notes="",
        face_images=[],
        page_blocked=False,
        gallery_videos=[2, 99],
        customer_videos=[2, 1, 3, 1],
    )

    assert [(video["n"], video["place"]) for video in work._picked_videos(picked, marks)] == [
        (2, "gallery"),
        (1, "customer"),
    ]


@pytest.mark.parametrize(
    ("copied", "kept"),
    [
        pytest.param([STUDIO], [STUDIO], id="a sentence as the page wrote it"),
        pytest.param(
            ['It\'s "dishwasher safe", and it holds 350 ml.'],
            ['It\'s "dishwasher safe", and it holds 350 ml.'],
            id="straight quotes for the page's curly ones",
        ),
        pytest.param(
            ["THE MUG IS THROWN BY HAND IN OUR LEEDS STUDIO AND GLAZED IN SAGE GREEN."],
            ["THE MUG IS THROWN BY HAND IN OUR LEEDS STUDIO AND GLAZED IN SAGE GREEN."],
            id="capital letters",
        ),
        pytest.param(
            ["The mug is  thrown by hand\tin our Leeds studio   and glazed in sage green."],
            ["The mug is  thrown by hand\tin our Leeds studio   and glazed in sage green."],
            id="extra spaces",
        ),
        pytest.param(
            ["The mug is thrown by hand in our Leeds workshops and glazed in sage."],
            [STUDIO],
            id="86% alike: kept as the page's sentence",
        ),
        pytest.param(
            ["The mug is made by hand in our Leeds workshop and glazed in sage green."],
            [],
            id="84% alike: dropped",
        ),
        pytest.param(
            ["cream, charcoal, oat, rust"],
            ["cream, charcoal, oat, rust"],
            id="a sentence inside a long list",
        ),
        pytest.param(
            ["- **Colours:** sage green, [cream](/products/mug-cream), charcoal"],
            ["Colours: sage green, cream, charcoal"],
            id="markdown the page text doesn't have",
        ),
        pytest.param(
            [f"{STUDIO} It comes with a lifetime guarantee against chips."],
            [STUDIO],
            id="a made-up sentence inside a real passage",
        ),
        pytest.param([STUDIO, "Stoneware Mug", STUDIO], [STUDIO, "Stoneware Mug"], id="kept once"),
        pytest.param([], [], id="an empty answer"),
        pytest.param(["", "Sage."], [], id="bits too short to be a sentence"),
    ],
)
def test_a_copied_sentence_is_kept_only_if_the_page_says_it(
    copied: list[str], kept: list[str]
) -> None:
    assert match_back(copied, PAGE) == kept


def test_markdown_blocks_follow_paragraphs_and_split_long_paragraphs() -> None:
    long = "A long line. " * 100 + "It still ends here."
    text = f"First line\nSecond line\n\n{long}\n\nNext paragraph."

    blocks = split_blocks(text, markdown=True)

    assert blocks[0] == "First line\nSecond line\n\n"
    assert blocks[-1] == "Next paragraph."
    assert len(blocks) == 4
    assert all(len(block.rstrip()) <= MAX_BLOCK_CHARS for block in blocks)
    assert "".join(blocks) == text


def test_a_link_crossing_the_block_limit_keeps_its_label_and_path_together() -> None:
    target = "https://shop.test/products/espresso(matte)?ref=gear"
    text = "x" * 1187 + f" [Read about the espresso mug]({target}) Includes a lid."

    blocks = split_blocks(text, markdown=True)

    assert len(blocks) == 2
    assert blocks[1] == "[Read about the espresso mug](/products/espresso(matte)) Includes a lid."
    assert keep_blocks(blocks, FilterAnswer(distractions=[1], buyers_words=[]), markdown=True) == (
        "Read about the espresso mug Includes a lid.",
        [],
    )


def test_an_image_only_paragraph_does_not_change_later_block_numbers() -> None:
    text = "Free shipping.\n\n![A mug](/mug.png)\n\nOther products"

    blocks = split_blocks(text, markdown=True)

    assert blocks == ["Free shipping.\n\n", " \n\n", "Other products"]


def test_plain_blocks_follow_lines_and_keep_only_the_words_at_selected_numbers() -> None:
    before = "Length shown beside a U.S. quarter."
    after = "Ships from our own studio."
    text = f"{before}\nAd for another mug.\n{after}\nA review.\nAnother review."

    blocks = split_blocks(text, markdown=False)
    flags = FilterAnswer(distractions=[2, 7], buyers_words=[5, 0, 4, 5])

    assert keep_blocks(blocks, flags, markdown=False) == (
        f"{before}\n{after}",
        ["A review.", "Another review."],
    )


def option(title: str, amount: object, currency: object = "USD", **more: object) -> dict[str, Any]:
    """One variant of a Firecrawl product record, with its price."""
    return {"title": title, "price": {"amount": amount, "currency": currency}, **more}


SHADES = [option(f"Shade {n}", 32) for n in range(1, 39)]


@pytest.mark.parametrize(
    ("variants", "prices"),
    [
        pytest.param(
            [option("Full Size (10 fl oz)", 34), option("Travel Size (3 fl oz)", 16)],
            "34.00 USD: Full Size (10 fl oz)\n16.00 USD: Travel Size (3 fl oz)",
            id="one line for each price",
        ),
        pytest.param(
            [option("Cream", 445), option("Navy", 445.0), option("Large", "595.00")],
            "445.00 USD: Cream; Navy\n595.00 USD: Large",
            id="options at one price share its line",
        ),
        pytest.param(
            SHADES,
            "32.00 USD: Shade 1; Shade 2; Shade 3; Shade 4; Shade 5; Shade 6; Shade 7; "
            "Shade 8; Shade 9; Shade 10; and 28 more",
            id="a long list of options is cut short",
        ),
        pytest.param(
            [option("Cream", 445, sale={"originalPrice": {"amount": 675, "currency": "USD"}})],
            "445.00 USD, was 675.00 USD: Cream",
            id="a sale keeps its price before",
        ),
        pytest.param([option("Mug", 1299.5, "JPY")], "1,299.50 JPY: Mug", id="any currency"),
        pytest.param([option("Mug", 24, None)], "24.00: Mug", id="no currency"),
        pytest.param(
            [option("Mug", None), option("Mug", "ask us"), option("Mug", True), {"title": "Mug"}],
            "",
            id="no amount that is a number",
        ),
        pytest.param([], "", id="no variants"),
    ],
)
def test_a_records_prices_are_listed_with_the_options_sold_at_each(
    variants: list[dict[str, Any]], prices: str
) -> None:
    listed = record_prices({"title": "Mug", "variants": variants})
    assert listed == (f"{PRICES_HEADING}{prices}" if prices else "")


def test_a_record_without_a_variants_list_has_no_prices() -> None:
    assert record_prices({"title": "Mug", "variants": "none"}) == ""
    assert record_prices({}) == ""


def test_declared_data_keeps_everything_but_its_prices_and_buyer_reviews() -> None:
    mug = {
        "@type": "Product",
        "name": "Stoneware Mug",
        "brand": {"@type": "Brand", "name": "Kiln & Co"},
        "review": [{"@type": "Review", "reviewBody": "I really like this mug."}],
        "aggregateRating": {"ratingValue": 4.8, "reviewCount": 239},
        "offers": [
            {
                "@type": "Offer",
                "price": "24.00",
                "priceCurrency": "USD",
                "priceValidUntil": "2026-12-31",
                "priceSpecification": {"@type": "UnitPriceSpecification", "price": 24},
                "availability": "https://schema.org/InStock",
            },
            {"@type": "AggregateOffer", "lowPrice": 19, "highPrice": 24, "offerCount": 2},
        ],
    }
    bowl = {"@type": "Product", "name": "Bowl", "offers": {"price": 30, "sku": "B1"}}
    kept = declared_claims([mug, bowl])

    heading, listed = kept[: len(DECLARED_DATA_HEADING)], kept[len(DECLARED_DATA_HEADING) :]
    assert heading == DECLARED_DATA_HEADING
    assert [json.loads(line) for line in listed.split("\n")] == [
        {
            "@type": "Product",
            "name": "Stoneware Mug",
            "brand": {"@type": "Brand", "name": "Kiln & Co"},
            "aggregateRating": {"ratingValue": 4.8, "reviewCount": 239},
            "offers": [
                {"@type": "Offer", "availability": "https://schema.org/InStock"},
                {"@type": "AggregateOffer", "offerCount": 2},
            ],
        },
        {"@type": "Product", "name": "Bowl", "offers": {"sku": "B1"}},
    ]


def declaring(*offers: Any) -> list[dict[str, Any]]:
    """Product data a page declares: one product for each of `offers`, its offers field."""
    return [{"@type": "Product", "name": "Mug", "offers": given} for given in offers]


@pytest.mark.parametrize(
    ("declared", "price"),
    [
        pytest.param(
            declaring(
                {
                    "@type": "AggregateOffer",
                    "lowPrice": 24.99,
                    "highPrice": "24.99",
                    "priceCurrency": "USD",
                }
            ),
            "24.99 USD",
            id="one price written as a range from it to itself",
        ),
        pytest.param(
            declaring({"@type": "Offer", "price": "18", "priceCurrency": "EUR"}),
            "18.00 EUR",
            id="one offer",
        ),
        pytest.param(
            declaring(
                [
                    {"@type": "Offer", "price": 30, "priceCurrency": "USD", "sku": "S"},
                    {"@type": "Offer", "price": "30.00", "priceCurrency": "USD", "sku": "L"},
                ]
            ),
            "30.00 USD",
            id="every offer at one price",
        ),
        pytest.param(
            declaring({"@type": "AggregateOffer", "lowPrice": 19, "highPrice": 24}),
            "",
            id="a real range",
        ),
        pytest.param(
            declaring(
                {
                    "@type": "AggregateOffer",
                    "lowPrice": 19,
                    "highPrice": 24,
                    "priceCurrency": "USD",
                    "offers": [
                        {"price": 19, "name": "Sage"},
                        {"price": 24, "name": "Sale", "itemOffered": {"name": "Cream"}},
                    ],
                }
            ),
            "19.00 USD: Sage\n24.00 USD: Cream",
            id="exact options nested inside a range",
        ),
        pytest.param(
            declaring({"@type": "AggregateOffer", "lowPrice": 19}),
            "",
            id="a range with no top",
        ),
        pytest.param(
            declaring(
                {
                    "@type": "AggregateOffer",
                    "lowPrice": 19,
                    "highPrice": 24,
                    "offers": {"price": 19, "name": "Sage"},
                }
            ),
            "",
            id="one exact option does not replace a range",
        ),
        pytest.param(
            declaring(
                {"@type": "Offer", "price": 24, "priceCurrency": "USD"},
                {"@type": "AggregateOffer", "lowPrice": 19, "highPrice": 24},
            ),
            "",
            id="one price beside a range",
        ),
        pytest.param(
            declaring(
                [{"price": 19, "priceCurrency": "USD"}, {"price": 24, "priceCurrency": "USD"}]
            ),
            "",
            id="options at several prices without names",
        ),
        pytest.param(
            declaring(
                [
                    {"name": "Cream", "price": 19, "priceCurrency": "USD"},
                    {"name": "Cream", "price": 24, "priceCurrency": "USD"},
                ]
            ),
            "",
            id="one option name at several prices",
        ),
        pytest.param(
            declaring({"price": 19, "priceCurrency": "USD"}, {"price": 24, "priceCurrency": "USD"}),
            "",
            id="several products at different prices",
        ),
        pytest.param(
            declaring(None, {"@type": "Offer", "price": 12, "priceCurrency": "USD"}),
            "",
            id="another product priced beside one with no price",
        ),
        pytest.param(
            declaring({"price": 19, "priceCurrency": "USD"}, {"price": 19, "priceCurrency": "GBP"}),
            "",
            id="one amount in two currencies",
        ),
        pytest.param(declaring({"price": "ask us"}, None, "x"), "", id="no price that is a number"),
        pytest.param([], "", id="no declared data"),
    ],
)
def test_with_no_record_the_page_gives_prices_it_declares_unambiguously(
    declared: list[dict[str, Any]], price: str
) -> None:
    assert prices(None, declared) == (f"{PRICES_HEADING}{price}" if price else "")
    # A record with no price for any of its options is the same as none.
    assert prices({"title": "Mug", "variants": [{"title": "Cream"}]}, declared) == prices(
        None, declared
    )


def test_declared_prices_name_every_option_even_when_many_share_a_price() -> None:
    names = [f"Shade {n}" for n in range(1, 12)]
    declared = declaring(
        [
            *[{"name": name, "price": 24, "priceCurrency": "USD"} for name in names],
            {"name": "Shade 1", "price": 24, "priceCurrency": "USD"},
            {"itemOffered": {"name": "Gift set"}, "price": 35, "priceCurrency": "USD"},
        ]
    )

    assert prices(None, declared) == (
        f"{PRICES_HEADING}24.00 USD: {'; '.join(names)}\n35.00 USD: Gift set"
    )


def test_a_records_prices_win_over_the_ones_the_page_declares() -> None:
    record = {"title": "Mug", "variants": [option("Cream", 445)]}
    declared = declaring(
        [
            {"name": "Cream", "price": 99, "priceCurrency": "USD"},
            {"name": "Sage", "price": 119, "priceCurrency": "USD"},
        ]
    )

    assert prices(record, declared) == f"{PRICES_HEADING}445.00 USD: Cream"


def test_no_declared_data_stays_none() -> None:
    assert declared_claims([]) == ""


CLOUDINARY = "https://res.cloudinary.com/shop/image/upload"


@pytest.mark.parametrize(
    ("picture", "biggest"),
    [
        pytest.param(
            {"src": "https://shop.com/cdn/shop/files/front.jpg?v=17&width=200"},
            "https://shop.com/cdn/shop/files/front.jpg?v=17",
            id="Shopify asked for 200 px wide",
        ),
        pytest.param(
            {"src": "https://smartish.com/cdn/shop/files/PT01_1410x580.jpg?v=17"},
            "https://smartish.com/cdn/shop/files/PT01.jpg?v=17",
            id="Shopify's size in the file name",
        ),
        pytest.param(
            {"src": "https://shop.com/cdn/shop/products/front_120x120_crop_center.jpg?v=17"},
            "https://shop.com/cdn/shop/products/front.jpg?v=17",
            id="Shopify's size and crop in the file name",
        ),
        pytest.param(
            {"src": "https://cdn.shopify.com/s/files/1/front_300x@2x.png?v=17"},
            "https://cdn.shopify.com/s/files/1/front.png?v=17",
            id="Shopify's size at twice the pixels",
        ),
        pytest.param(
            {"src": "https://shop.com/cdn/shop/products/front_grande.jpg?v=17"},
            "https://shop.com/cdn/shop/products/front.jpg?v=17",
            id="Shopify's old size name",
        ),
        pytest.param(
            {"src": "https://shop.com/cdn/shop/products/front_x600.jpg?v=17"},
            "https://shop.com/cdn/shop/products/front.jpg?v=17",
            id="Shopify asked for a height only",
        ),
        pytest.param(
            {"src": "https://m.media-amazon.com/images/I/71Q2x._AC_SX300_.jpg"},
            "https://m.media-amazon.com/images/I/71Q2x.jpg",
            id="Amazon's size part",
        ),
        pytest.param(
            {"src": "https://cdn11.bigcommerce.com/s-x/images/stencil/120x120/products/7/9/a.png"},
            "https://cdn11.bigcommerce.com/s-x/images/stencil/original/products/7/9/a.png",
            id="BigCommerce's stencil size",
        ),
        pytest.param(
            {"src": "https://cdn11.bigcommerce.com/s-x/images/stencil/500w/products/7/9/a.jpg"},
            "https://cdn11.bigcommerce.com/s-x/images/stencil/original/products/7/9/a.jpg",
            id="BigCommerce's stencil width",
        ),
        pytest.param(
            {"src": "https://shop.com/wp-content/uploads/2026/01/front-300x300.jpg"},
            "https://shop.com/wp-content/uploads/2026/01/front.jpg",
            id="WordPress's sized copy",
        ),
        pytest.param(
            {
                "src": "https://shop.com/img/front-400.jpg",
                "srcset": "https://shop.com/img/front-400.jpg 400w, "
                "https://shop.com/img/front-1600.jpg 1600w, "
                "https://shop.com/img/front-800.jpg 800w",
            },
            "https://shop.com/img/front-1600.jpg",
            id="the widest in a srcset of several sizes",
        ),
        pytest.param(
            {
                "src": f"{CLOUDINARY}/w_400,h_500,c_fill/front.jpg",
                "srcset": f"{CLOUDINARY}/w_400,h_500,c_fill/front.jpg 400w, "
                f"{CLOUDINARY}/w_1200,h_1500,c_fill/front.jpg 1200w",
            },
            f"{CLOUDINARY}/w_1200,h_1500,c_fill/front.jpg",
            id="links with commas in them",
        ),
        pytest.param(
            {
                "src": "",
                "srcset": "//cdn.shopify.com/s/files/front.jpg?v=3&width=180 180w, "
                "//cdn.shopify.com/s/files/front.jpg?v=3&width=1080 1080w",
            },
            "https://cdn.shopify.com/s/files/front.jpg?v=3",
            id="a link starting //",
        ),
        pytest.param(
            {"src": "https://example.com/img/front.jpg?width=200"},
            "https://example.com/img/front.jpg?width=200",
            id="an unknown shop's link, left as it is",
        ),
    ],
)
def test_a_picture_is_fetched_at_its_biggest_size(picture: dict[str, str], biggest: str) -> None:
    assert best_url(picture) == biggest


def bottle(colour: str, background: str = "white") -> bytes:
    """A bottle on a background, in `colour`: the same photo in another shade."""
    image = PIL.Image.new("RGBA", (200, 300), background)
    PIL.ImageDraw.Draw(image).rectangle((70, 60, 130, 260), fill=colour)
    PIL.ImageDraw.Draw(image).rectangle((90, 30, 110, 60), fill="black")
    file = io.BytesIO()
    image.save(file, "PNG")
    return file.getvalue()


SHOPIFY = "https://cdn.shopify.com/s/files/1/front"


@pytest.mark.parametrize(
    ("photos", "kept"),
    [
        pytest.param(
            [
                ("https://shop.com/front-small.png", photo(1, 64, 80)),
                ("https://shop.com/front-big.png", photo(1, 640, 800)),
            ],
            1,
            id="the same photo at two sizes",
        ),
        pytest.param(
            [(f"{SHOPIFY}.jpg?v=1", photo(1)), (f"{SHOPIFY}_600x.jpg?v=1", photo(2))],
            1,
            id="the same name with a _600x size part",
        ),
        pytest.param(
            [
                (f"{SHOPIFY}.jpg?v=1", photo(1)),
                (f"{SHOPIFY}_120x120_crop_center.jpg?v=1", photo(2)),
            ],
            1,
            id="the same name with a size and crop part",
        ),
        pytest.param(
            [("https://shop.com/front.png", photo(1)), ("https://shop.com/side.png", photo(2))],
            2,
            id="two different photos",
        ),
        # The fingerprint ignores colour, so one product's shades are kept once: accepted.
        pytest.param(
            [
                ("https://shop.com/rose.png", bottle("#c0506a")),
                ("https://shop.com/navy.png", bottle("#1f2a5a")),
            ],
            1,
            id="two shades of one product, differing only in colour",
        ),
        pytest.param(
            [
                ("https://shop.com/rose.png", bottle("#c0506a", "#00000000")),
                ("https://shop.com/rose-on-white.png", bottle("#c0506a")),
            ],
            1,
            id="a see-through background and a white one",
        ),
    ],
)
def test_copies_of_one_photo_are_kept_once(photos: list[tuple[str, bytes]], kept: int) -> None:
    copies = Copies()
    assert sum(copies.is_new(url, content) for url, content in photos) == kept


def test_a_record_photo_at_two_sizes_is_one_official_photo() -> None:
    record = {
        "images": [
            "https://cdn.shopify.com/s/files/1/front_120x120_crop_center.jpg?v=1",
            "https://cdn.shopify.com/s/files/1/front.jpg?v=1",
            "https://cdn.shopify.com/s/files/1/side.jpg?v=1",
        ]
    }
    assert record_photo_urls(record) == [
        "https://cdn.shopify.com/s/files/1/front_120x120_crop_center.jpg?v=1",
        "https://cdn.shopify.com/s/files/1/side.jpg?v=1",
    ]


@pytest.mark.parametrize(
    ("picture", "small"),
    [
        pytest.param(
            {"src": "https://shop.com/img/icon.png", "nw": 99, "nh": 400}, True, id="99 px wide"
        ),
        pytest.param(
            {"src": "https://shop.com/img/front.png", "nw": 100, "nh": 100},
            False,
            id="100 px on each side",
        ),
        pytest.param(
            {"src": "https://shop.com/img/front.png", "nw": 0, "nh": 0},
            False,
            id="not loaded yet, so of unknown size",
        ),
        pytest.param(
            {
                "src": "https://shop.com/img/front-80.jpg",
                "srcset": "https://shop.com/img/front-80.jpg 80w, "
                "https://shop.com/img/front-1600.jpg 1600w",
                "nw": 80,
                "nh": 100,
            },
            False,
            id="loaded small, with a bigger size in its srcset",
        ),
    ],
)
def test_a_picture_under_100_px_on_a_side_is_too_small(
    picture: dict[str, Any], small: bool
) -> None:
    assert too_small(picture) is small


def test_a_picture_measured_at_its_biggest_size_is_judged_by_that_size() -> None:
    # The page reader didn't know its size; fetched at its biggest, it is 50 by 36 px.
    picture = {"src": "https://shop.com/img/next.png", "nw": 0, "nh": 0, "measured": [50, 36]}
    assert too_small(picture) is True
    assert too_small({**picture, "measured": [400, 300]}) is False


def encoded(image: PIL.Image.Image, format: str, **saving: Any) -> bytes:
    file = io.BytesIO()
    image.save(file, format=format, **saving)
    return file.getvalue()


def opened(content: bytes) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(content)) as image:
        image.load()
        return image


def test_a_picture_models_read_is_kept_as_it_is_whatever_it_was_served_as() -> None:
    jpeg = encoded(PIL.Image.new("RGB", (300, 200), (10, 120, 200)), "JPEG")
    assert readable(jpeg) == (jpeg, "image/jpeg")


def test_an_avif_picture_turned_on_its_side_is_kept_upright_as_a_png() -> None:
    # 300 wide and 200 high as stored, with the note a camera leaves to turn it a quarter.
    exif = PIL.Image.Exif()
    exif[0x0112] = 6
    avif = encoded(PIL.Image.new("RGB", (300, 200), (200, 60, 40)), "AVIF", exif=exif)

    made = readable(avif)

    assert made is not None and made.content_type == "image/png"
    image = opened(made.content)
    assert (image.format, image.size) == ("PNG", (200, 300))


def test_a_picture_in_colours_a_png_cant_hold_is_kept_as_an_rgb_png() -> None:
    tiff = encoded(PIL.Image.new("CMYK", (300, 200), (0, 200, 200, 0)), "TIFF")

    made = readable(tiff)

    assert made is not None and made.content_type == "image/png"
    image = opened(made.content)
    assert (image.format, image.mode, image.size) == ("PNG", "RGB", (300, 200))


def test_a_file_pillow_cant_open_is_not_readable() -> None:
    assert readable(b"\x00\x00\x00\x18ftypheic") is None
    assert readable(b"<html>Summer sale!</html>") is None


def test_tiles_are_packed_into_labelled_grids_of_at_most_across_by_across() -> None:
    tiles = [(f"I{n} (hidden)", photo(n)) for n in range(1, 11)]

    packed = picker_grids.grids("Hidden pictures", tiles, 3, 400)

    assert [label for label, _ in packed] == [
        "Hidden pictures: I1 (hidden), I2 (hidden), I3 (hidden), I4 (hidden), I5 (hidden), "
        "I6 (hidden), I7 (hidden), I8 (hidden), I9 (hidden) (each labelled in its black bar)",
        "Hidden pictures: I10 (hidden) (each labelled in its black bar)",
    ]
    assert picker_grids.tiles_of(packed[1][0]) == ["I10 (hidden)"]
    with (
        PIL.Image.open(io.BytesIO(packed[0][1])) as full,
        PIL.Image.open(io.BytesIO(packed[1][1])) as one_row,
    ):
        # Three tiles across with a gap on each side of each; three rows, then one.
        assert full.width == one_row.width == 3 * 400 + 4 * 8
        assert full.height > 3 * 400 > one_row.height > 400


@pytest.mark.django_db
def test_more_pictures_than_the_picker_takes_is_refused_before_it_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from chat.models import Session
    from jobs import work
    from jobs.models import Job

    from .conftest import FIRECRAWL_SCREENSHOT

    job = Job.start(Session.objects.create(), product_url="https://shop.example/p")
    # Three screenshot parts and 48 grids: one more than the model takes.
    monkeypatch.setattr(
        picker_grids,
        "beside_the_screenshot",
        lambda record, marks: picker_grids.Shown(
            grids=[(f"Grid {n}", photo(n)) for n in range(48)], lines=ShownLines()
        ),
    )

    with pytest.raises(ValueError, match="50 pictures, not 51"):
        work._picker_images(job, None, {}, FIRECRAWL_SCREENSHOT)
