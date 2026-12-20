"""A tiny product: one whose main part's longest side, as the look line's writer read it from
the page or the photos (`Product.longest_side_mm`), is above 0 and under TINY_MM. The Producer
is told, with the Look line, what the picture and video models do to a product that small
(model facts with their reasons; see spec #1623)."""

from .models import Job, Product

# A starting number from one 9 mm product (spec #1623): its shape drifted in wide frames and
# thinned on film. A hint, not a proof.
TINY_MM = 30

# What the video model does to a tiny product. Measured on one 9 mm product in filmed ads: thin
# and flat by about 3 s at 36 to 73 px tall in a 1920 px frame; it held at 82 px and up, and it
# held with the clip's last frame pinned to a close picture of the product. Kept apart so other
# steps can tell the same fact in the same words.
VIDEO_FACT = (
    "The video model redraws a small product in every frame and thins it within seconds. It "
    "holds when the product is about twice as big in the frame, or when the clip's last frame is "
    "pinned to a close picture of the product. With a pinned last frame, keep the action small: "
    "everything that moves must end where that picture shows it."
)

TINY_LINE = (
    "Size in the picture: this product is about {mm} mm at its longest. The picture model draws "
    "a product this small exactly only when the frame is about a hand wide or closer, where it "
    "gets enough pixels; in a wider frame it gets a few dozen pixels and its shape drifts (parts "
    f"thinner, added or missing). {VIDEO_FACT} Wide shots still work for the moment between "
    "people when the product is not what the shot is there to show."
)


# `Product.longest_side_from` when the size was read from the shop's own photos of the product
# worn or held (jobs.body_measure.size_from_photos), and the words the tiny line then says it with.
FROM_PHOTOS = "photos"
FROM_BESIDE = "beside"
FROM_OWNER = "owner"
AT_ITS_LONGEST = "at its longest."
FROM_PHOTOS_WORDS = (
    "at its longest, read from the shop's own photos of it worn (the page gives no size)."
)


BESIDE_SOURCE = (
    "measured roughly against a person or a thing beside the product in the shop's photos "
    "(the page gives no size)"
)
FROM_BESIDE_WORDS = f"at its longest, {BESIDE_SOURCE}."
ROUGH_SIZE_LINE = f"Size in the picture: this product is about {{mm}} mm {FROM_BESIDE_WORDS}"
ROUGH_SIZE_NOTE = f"The product's size was {BESIDE_SOURCE}."
OWNER_SIZE_LINE = "Size in the picture: the owner gave {mm} mm as the product's longest side."


def is_tiny(product: Product) -> bool:
    """Whether the product is tiny; a product of no known size is not."""
    mm = product.longest_side_mm
    return mm is not None and 0 < mm < TINY_MM


def job_is_tiny(job: Job) -> bool:
    """Whether the ad's product is tiny, read from the database: another step may have written
    the product's size since `job.product` was loaded."""
    return is_tiny(Product.objects.only("longest_side_mm").get(pk=job.product_id))


def tiny_line(product: Product) -> str:
    """The tiny-product line the Producer reads after the Look line, or nothing."""
    if not is_tiny(product):
        return ""
    line = TINY_LINE.format(mm=f"{product.longest_side_mm:g}")
    if product.longest_side_from == FROM_PHOTOS:
        line = line.replace(AT_ITS_LONGEST, FROM_PHOTOS_WORDS, 1)

    elif product.longest_side_from == FROM_BESIDE:
        line = line.replace(AT_ITS_LONGEST, FROM_BESIDE_WORDS, 1)
    return line


def size_line(product: Product) -> str:
    """The line about a tiny product, a rough measurement or a size the owner gave."""
    if line := tiny_line(product):
        return line
    if product.longest_side_from == FROM_BESIDE and product.longest_side_mm is not None:
        return ROUGH_SIZE_LINE.format(mm=f"{product.longest_side_mm:g}")
    if product.longest_side_from == FROM_OWNER and product.longest_side_mm is not None:
        return OWNER_SIZE_LINE.format(mm=f"{product.longest_side_mm:g}")
    return ""


def rough_note(job: Job) -> str:
    """The source caveat to append where a picture uses a rough product size."""
    product = Product.objects.only("longest_side_from").get(pk=job.product_id)
    return ROUGH_SIZE_NOTE if product.longest_side_from == FROM_BESIDE else ""
