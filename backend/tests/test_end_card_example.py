"""The working end card handed to the Producer, drawn for real and measured."""

import io
from pathlib import Path

import PIL.Image
import PIL.ImageChops
import pytest

from adforge import file_store
from gateway.fake import FakeModel
from jobs import ad_words, assembly, end_card_example, words_page
from jobs.models import Job

from .conftest import ScriptedProducer
from .test_ad_words import _ready_ad

pytestmark = pytest.mark.django_db(transaction=True)

MIDDLE_ACROSS = assembly.FRAME_WIDTH / 2
MIDDLE_DOWN = assembly.FRAME_HEIGHT / 2
COVERED_BOTTOM = assembly.SAFE_BOTTOM  # where the bottom strip begins
LOGO_COLOUR = (10, 200, 10)

# Each part is painted one solid colour, so its drawn box can be found in the frame.
PARTS = {
    "logo": LOGO_COLOUR,
    "photo": (200, 10, 10),
    "name": (10, 10, 200),
    "fact": (200, 200, 10),
    "price": (10, 200, 200),
    "trust": (200, 10, 200),
    "action": (120, 60, 10),
    "url": (10, 60, 120),
}
WORDS = ("name", "fact", "price", "trust", "action", "url")


def _rgb(colour: tuple[int, int, int]) -> str:
    return "rgb({},{},{})".format(*colour)


def _painted(html: str) -> str:
    rows = "\n".join(
        f"#example-card .card-{part} > div {{ background:{_rgb(PARTS[part])} !important;"
        " color:transparent !important; }"
        for part in WORDS
    )
    paint = f"""<style>
#example-card {{ background:transparent !important; }}
#example-card .card-sweep {{ display:none; }}
#example-card .card-photo {{ box-shadow:none; background:{_rgb(PARTS["photo"])}; }}
#example-card .card-photo img {{ visibility:hidden; }}
#example-card .card-logo {{ background:{_rgb(LOGO_COLOUR)}; object-position:-9999px 0;
  mix-blend-mode:normal !important; filter:none !important; }}
{rows}
</style>"""
    return html.replace("</section>", "</section>" + paint)


def _boxes(frame: bytes) -> dict[str, tuple[int, int, int, int]]:
    """Each painted part's drawn box as left, top, right and bottom edges."""
    with PIL.Image.open(io.BytesIO(frame)) as drawn:
        channels = drawn.convert("RGBA").split()
    opaque = channels[3].point(lambda value: 255 if value == 255 else 0)
    boxes = {}
    for part, colour in PARTS.items():
        found = opaque
        for channel, wanted in zip(channels[:3], colour, strict=True):
            exact = channel.point(lambda value, wanted=wanted: 255 if value == wanted else 0)
            found = PIL.ImageChops.multiply(found, exact)
        if box := found.getbbox():
            boxes[part] = box
    return boxes


def _replace_pictures(job: Job, width: int, height: int) -> None:
    """Give every library picture of the ad the asked shape, kept under its own name."""
    for name, key in ad_words.assets_for(job).pictures.items():
        if not name.startswith("picture-"):
            continue
        size, _ = words_page.static_picture_size(name, file_store.read(key))
        if size is None:
            continue
        data = io.BytesIO()
        kind = "JPEG" if name.lower().endswith((".jpg", ".jpeg")) else "PNG"
        PIL.Image.new("RGB", (width, height), (230, 200, 150)).save(data, kind)
        file_store.delete(key)
        assert file_store.save(key, data.getvalue()) == key


def _drawn_card(job: Job) -> dict[str, tuple[int, int, int, int]]:
    html = end_card_example.working_card(job)
    assets = ad_words.assets_for(job)
    files = {
        name: file_store.read(key) for name, key in assets.pictures.items() if f'"{name}"' in html
    }
    drawn = words_page.draw_words_frame(
        "",
        seconds=3,
        at=2.9,
        cuts=(words_page.Cut(0, 1),),
        files=files,
        card=_painted(html),
    )
    assert drawn.value is not None, drawn.problems
    return _boxes(drawn.value)


@pytest.mark.real_words_page
@pytest.mark.parametrize(
    ("shape", "logo", "long_name"),
    [
        ((900, 900), False, False),
        ((1600, 800), False, False),
        ((700, 1400), False, False),
        ((900, 900), True, False),
        ((700, 1400), True, True),
        ((700, 1400), True, "longest"),
    ],
    ids=["square", "wide", "tall", "with-logo", "long-name", "longest-name"],
)
def test_the_working_end_card_sits_on_the_frames_middle(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    shape: tuple[int, int],
    logo: bool,
    long_name: bool | str,
) -> None:
    job = _ready_ad(producer, fake_model, product_page_url, tmp_path)
    _replace_pictures(job, *shape)
    product = job.product
    if logo:
        logo_picture = io.BytesIO()
        PIL.Image.new("RGB", (400, 160), LOGO_COLOUR).save(logo_picture, "PNG")
        product.shop_logo = file_store.save("shop-logo.png", logo_picture.getvalue())
    if long_name == "longest":
        # As long as the shop's product name can be.
        field = type(product)._meta.get_field("product_name")
        product.product_name = ("Freshwater Pearl Necklace " * 10)[: field.max_length].strip()
    elif long_name:
        product.product_name = (
            "Hand Knotted Freshwater Pearl Necklace with Sterling Silver Clasp, "
            "Gift Boxed for Bridesmaids, Mothers and Graduates"
        )
    product.save()
    product.selling_facts["rating"] = "4.9 stars; 1,200 reviews"
    product.save(update_fields=["selling_facts"])

    boxes = _drawn_card(job)

    expected = {"photo", *WORDS} | ({"logo"} if logo else set())
    assert set(boxes) == expected
    for part, (left, top, right, bottom) in boxes.items():
        assert abs((left + right) / 2 - MIDDLE_ACROSS) <= 1, (part, left, right)
        assert right <= assembly.FRAME_WIDTH - assembly.SAFE_RIGHT, part
        if part in WORDS:
            assert top >= words_page.SAFE_TOP and bottom <= COVERED_BOTTOM, part
    left, top, right, bottom = boxes["photo"]
    assert abs((right - left) / (bottom - top) - shape[0] / shape[1]) < 0.02
    block_top = min(box[1] for box in boxes.values())
    block_bottom = max(box[3] for box in boxes.values())
    assert block_top >= words_page.SAFE_TOP and block_bottom <= COVERED_BOTTOM
    if long_name:
        # Too tall to centre on the middle and stay clear of the bottom strip.
        assert block_bottom - block_top > 2 * (COVERED_BOTTOM - MIDDLE_DOWN)
        # It keeps clear of the bottom strip and rises only as far as it must.
        assert block_bottom >= COVERED_BOTTOM - 20, block_bottom
    else:
        assert abs((block_top + block_bottom) / 2 - MIDDLE_DOWN) <= 2, (block_top, block_bottom)
