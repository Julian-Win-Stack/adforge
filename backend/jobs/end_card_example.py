"""Fill an editable end-card example from one ad's saved facts and pictures."""

import re
from colorsys import hls_to_rgb, rgb_to_hls
from dataclasses import dataclass
from decimal import Decimal
from html import escape
from io import BytesIO
from math import dist
from typing import cast

from django.db import transaction
from PIL import Image

from adforge import file_store
from chat.models import Message
from gateway.models import ModelCall

from . import (
    ad_words,
    assembly,
    library,
    notices,
    on_screen_check,
    product_options,
    words_card,
    words_page,
)
from .ad_photos import photos_for_ad
from .card_parts import rgb_of
from .models import Job
from .work import END_CARD_SMALLEST_CROP

EXAMPLE_HEADING = "Working end card for this ad"
EXAMPLE_NOTE = (
    "This is the ad's end card. Put it in the words page as it is. Change a part of it only "
    "when the owner asked for that change, and change only that part."
)

_BOTTOM_STRIP = assembly.FRAME_HEIGHT - assembly.SAFE_BOTTOM
# The stack fills the frame between the covered top and bottom strips, clear of the right
# strip on both sides. Its spacer, as tall as the bottom strip is taller than the top one,
# puts a card that fits on the frame's middle. A taller card squeezes the spacer away first
# and rises; only then does the photo get smaller, keeping its shape.
_STYLE = f"""
@keyframes card-photo {{
  from {{ opacity:0; transform:scale(.94) }} to {{ opacity:1; transform:none }}
}}
@keyframes card-logo {{
  from {{ opacity:0; transform:translateY(-30px) }} to {{ opacity:1; transform:none }}
}}
@keyframes card-rise {{
  from {{ opacity:0; transform:translateY(105%) }} to {{ opacity:1; transform:none }}
}}
@keyframes card-sweep {{
  from {{ transform:translateX(-115%) }} to {{ transform:translateX(115%) }}
}}
#example-card {{ position:absolute; inset:0; text-align:center; font-family:Inter; }}
#example-card .card-stack {{ position:absolute; top:{words_page.SAFE_TOP}px;
  bottom:{_BOTTOM_STRIP}px; left:{assembly.SAFE_RIGHT}px; right:{assembly.SAFE_RIGHT}px;
  display:flex; flex-direction:column; align-items:center; justify-content:center; }}
#example-card .card-stack::before {{ content:"";
  flex:0 1000 {_BOTTOM_STRIP - words_page.SAFE_TOP}px; }}
#example-card .card-stack > * {{ flex-shrink:0; }}
#example-card .card-logo {{ width:280px; height:115px; margin-bottom:26px;
  object-fit:contain; mix-blend-mode:multiply; animation:card-logo .40s ease-out .05s both; }}
#example-card .card-photo {{ position:relative; flex-shrink:1; min-height:240px;
  margin-bottom:23px; border-radius:28px;
  overflow:hidden; box-shadow:0 18px 40px #0006; animation:card-photo .45s ease-out both; }}
#example-card .card-photo img {{ width:100%; height:100%; object-fit:contain; }}
#example-card .card-sweep {{ position:absolute; inset:0;
  background:linear-gradient(104deg,transparent 25%,#fff7 50%,transparent 75%);
  animation:card-sweep .65s ease-in-out 1.15s both; }}
#example-card .card-copy {{ display:grid; gap:13px; justify-items:center; width:100%; }}
#example-card .card-row {{ overflow:hidden; max-width:100%; }}
#example-card .card-row > div {{ animation:card-rise .40s ease-out both; }}
#example-card .card-name > div {{ display:-webkit-box; -webkit-box-orient:vertical;
  -webkit-line-clamp:4; overflow:hidden; }}
#example-card .card-name, #example-card .card-price {{
  font:700 67px/.99 'Cormorant Garamond',serif;
}}
#example-card .card-fact, #example-card .card-trust, #example-card .card-url {{
  font:600 31px/1.15 Inter;
}}
#example-card .card-action > div {{
  border-radius:36px; padding:17px 66px; color:white; font:800 34px/1 Inter;
}}
"""


@dataclass(frozen=True)
class _Picture:
    name: str
    data: bytes
    size: tuple[int, int]


def _warn(job: Job, text: str) -> None:
    # Editing tips are appended under the session lock; write the job notice after it.
    transaction.on_commit(
        lambda: notices.post_notice(
            job, notices.END_CARD_EXAMPLE_FALLBACK, text, Message.Level.INFO
        ),
        robust=True,
    )


def _screen_asset(job: Job, name: str, key: str) -> _Picture | None:
    try:
        data = file_store.read(key)
    except OSError:
        _warn(job, f'The end-card example could not read the file for "{name}".')
        return None
    size, problem = words_page.static_picture_size(name, data)
    if size is None:
        _warn(job, f"An end-card example asset was skipped. {problem}")
        return None
    return _Picture(name, data, size)


def _photo(job: Job, assets: ad_words.Assets) -> _Picture | None:
    names = {file: name for name, file in assets.pictures.items() if name.startswith("picture-")}
    # Never offer a picture that fails the on-screen check: it would be seen as itself.
    for failing in on_screen_check.failing_files(job, names):
        del names[failing]
    photos = product_options.usable_photos(
        job, photos_for_ad(job).filter(from_video=None, file__in=names)
    )
    best: tuple[tuple[bool, bool, int, int], _Picture] | None = None
    for photo in photos.filter(has_face=False):
        if picked := _screen_asset(job, names[photo.file], photo.file):
            w, h = picked.size
            rank = (photo.alone == "yes", photo.shows_product_colour, w * h, -photo.position)
            if best is None or rank > best[0]:
                best = (rank, picked)
    if best is not None:
        return best[1]
    faced = {photo.position: photo.shows_product_colour for photo in photos.filter(has_face=True)}
    if crop := _saved_face_free_crop(job, names, faced):
        _warn(job, "The end-card example uses a saved product crop with a face-free check.")
        return crop
    _warn(job, "The end-card example has no readable, static, eligible product photo.")
    return None


def _saved_face_free_crop(
    job: Job, names: dict[str, str], faced: dict[int, bool]
) -> _Picture | None:
    """Reuse a suitable checked crop without asking for a new box or face check."""
    items = library.library_of(job)
    originals = {
        item.number: item.source.photo
        for item in items
        if isinstance(item.source, library.PagePhoto) and item.source.photo in faced
    }
    best: tuple[tuple[bool, int], _Picture] | None = None
    for item in product_options.usable(job, items):
        if not isinstance(item.source, library.TrueCrop) or item.source.of not in originals:
            continue
        if item.file not in names:
            continue
        checked = ModelCall.objects.filter(
            job__product=job.product,
            purpose="note_face",
            outcome=ModelCall.Outcome.SUCCEEDED,
            images__contains=[{"key": item.file}],
        ).last()
        if checked is None or (checked.output or {}).get("has_face") is not False:
            continue
        if picked := _screen_asset(job, names[item.file], item.file):
            if max(picked.size) < END_CARD_SMALLEST_CROP:
                continue
            rank = (faced[originals[item.source.of]], picked.size[0] * picked.size[1])
            if best is None or rank > best[0]:
                best = (rank, picked)
    return best[1] if best is not None else None


def _hex(rgb: tuple[float, float, float]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(round(channel * 255) for channel in rgb))


def _colours(rgb: words_card.Colour, main: words_card.Colour) -> tuple[str, str, str]:
    hue, _, saturation = rgb_to_hls(*(part / 255 for part in rgb))
    tint = hls_to_rgb(hue, 0.95, min(saturation, 0.58))
    neutral = saturation < 0.20
    ground = "#f4f1ea" if neutral else _hex(tint)
    if dist(main, rgb_of(ground)) < 52:
        return _hex(hls_to_rgb(hue, 0.32, min(saturation, 0.40))), "#ffffff", "#292b3a"
    if neutral:
        return ground, "#242123", "#242123"
    return (
        ground,
        "#242123",
        _hex(hls_to_rgb(hue, 0.28, min(saturation, 0.75))),
    )


def _product_colours(data: bytes) -> tuple[words_card.Colour, words_card.Colour]:
    main = words_card.main_colour(data)
    if min(main) >= 229 or max(main) - min(main) < 18:
        return main, main
    swatches = [
        (int(hex_rgb[1:3], 16), int(hex_rgb[3:5], 16), int(hex_rgb[5:7], 16))
        for hex_rgb in ad_words.photo_colours(data)
    ]
    colourful = [rgb for rgb in swatches if max(rgb) - min(rgb) >= 18]
    return max(colourful, key=lambda rgb: max(rgb) - min(rgb), default=main), main


def _logo(job: Job, assets: ad_words.Assets, *, light_ink: bool) -> str:
    name = next((name for name in assets.pictures if name.startswith("shop-logo.")), None)
    if name is None:
        if job.product.shop_logo or job.product.selling_facts.get("shop_logo"):
            _warn(job, "The saved logo is not available as a static words-page picture.")
        return ""
    picture = _screen_asset(job, name, assets.pictures[name])
    if picture is None:
        return ""
    with Image.open(BytesIO(picture.data)) as logo:
        rgba = logo.convert("RGBA")
        corners = [
            cast(tuple[int, int, int, int], rgba.getpixel((x, y)))
            for x in (0, rgba.width - 1)
            for y in (0, rgba.height - 1)
        ]
    white_back = all(min(pixel) >= 240 for pixel in corners)
    style = ""
    if white_back:
        style = (
            ' style="filter:invert(1);mix-blend-mode:screen"'
            if light_ink
            else ' style="mix-blend-mode:multiply"'
        )
    return f'<img class="card-logo" src="{escape(name)}" alt=""{style}>'


def working_card(job: Job) -> str:
    """Build an editable example with the best eligible photo of the product option.

    The end card shows the product even when the filmed shots exclude people, hands or faces.
    A worn photo can be cropped to the product. If no library photo can be shown, the example
    tells the Producer to make one from the shop's photos.
    """
    assets = ad_words.assets_for(job)
    chosen = _photo(job, assets)
    photo_html = (
        "<!-- No library photo of the product can be shown. The end card always shows the "
        "product. Make a product picture with make_picture from the shop's photos and show "
        "it here. -->"
    )
    colour = main = (70, 70, 70)
    if chosen is not None:
        w, h = chosen.size
        try:
            colour, main = _product_colours(chosen.data)
        except OSError, ValueError, Image.DecompressionBombError:
            _warn(
                job,
                "The end-card example uses a neutral tint because the product colour "
                "could not be measured.",
            )
        scale = min(1.0, 570 / w, 520 / h)
        width, height = round(w * scale), round(h * scale)
        photo_html = (
            f'<div class="card-photo" style="height:{height}px;aspect-ratio:{width}/{height}">'
            f'<img src="{escape(chosen.name)}" alt="">'
            '<!-- The light sweep is optional. --><div class="card-sweep"></div></div>'
        )
    ground, ink, accent = _colours(colour, main)
    logo_html = _logo(job, assets, light_ink=ink == "#ffffff")
    rating = job.product.selling_facts.get("rating")
    rows = (
        ("name", job.product.product_name, 0.15),
        ("fact", job.end_card_line, 0.21),
        ("price", ad_words.display_card_price(job), 0.27),
        ("trust", rating.replace("; ", " · ") if isinstance(rating, str) else "", 0.33),
        ("action", "Shop now", 0.39),
        ("url", assembly.website_of(job.product.product_url), 0.45),
    )
    parts = "\n".join(
        f'<div class="card-row card-{part}"><div style="animation-delay:{delay:g}s;'
        f'{f"background:{accent}" if part == "action" else ""}">{escape(text)}</div></div>'
        for part, text, delay in rows
        if text
    )
    return (
        f"<style>{_STYLE}</style>\n"
        '<section id="example-card" data-start="end-card:start" data-end="end-card:end" '
        f'style="background:{ground};color:{ink}">\n<div class="card-stack">\n{logo_html}\n'
        f'{photo_html}\n<div class="card-copy">\n{parts}\n</div>\n</div></section>'
    )


@dataclass(frozen=True)
class ExampleParts:
    """What the example end card shows for one ad: each part, or blank when it has none."""

    name: str
    price: str
    prices: tuple[frozenset[Decimal], frozenset[Decimal]]
    fact: bool
    rating: bool
    website: str
    logo: str


def example_parts(job: Job) -> ExampleParts:
    """The parts `working_card` puts on this ad's example, read without drawing it."""
    logo = next(
        (name for name in ad_words.assets_for(job).pictures if name.startswith("shop-logo.")), ""
    )
    rating = job.product.selling_facts.get("rating")
    return ExampleParts(
        name=job.product.product_name,
        price=ad_words.display_card_price(job),
        prices=ad_words.card_prices(job),
        fact=bool(job.end_card_line),
        rating=bool(rating) and isinstance(rating, str),
        website=assembly.website_of(job.product.product_url),
        logo=logo,
    )


_ACTION = "shop now"
_WORD = re.compile(r"[^\W\d_]{2,}")
# Words that ride along with the website or price and are not a line of their own.
_PART_WORDS = re.compile(r"\b(?:www|from|off)\b")


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def _shows(texts: list[str], part: str) -> bool:
    return any(_plain(part) in text for text in texts)


def _other_line(texts: list[str], parts: ExampleParts) -> bool:
    """Whether the card shows any words besides the name, price, button and website."""
    known = [_plain(part) for part in (parts.name, parts.price, _ACTION, parts.website) if part]
    for text in texts:
        for part in known:
            text = text.replace(part, " ")
        if _WORD.search(_PART_WORDS.sub(" ", ad_words.without_prices(text))):
            return True
    return False


def left_out(parts: ExampleParts, review: words_page.ReviewRecord, html: str) -> list[str]:
    """Name each part the example card had that the drawn end card does not show.

    The fact line and rating may be reworded: any other line on the card counts for both.
    The logo is read from the page's HTML, since the drawing review sees only product pictures.
    """
    texts = [_plain(text) for text in review["card_text"]]
    missing = []
    if parts.logo and parts.logo not in html:
        missing.append("the shop logo")
    if not review["product_picture"]:
        missing.append("the product photo")
    if parts.name and not _shows(texts, parts.name):
        missing.append("the product name")
    other = _other_line(texts, parts)
    if parts.fact and not other:
        missing.append("the fact line")
    if (
        parts.price
        and parts.prices[0]
        and not ad_words.shows_price(review["card_text"], parts.prices)
    ):
        missing.append("the price")
    if parts.rating and not other:
        missing.append("the rating")
    if not _shows(texts, _ACTION):
        missing.append("the Shop now button")
    if parts.website and not _shows(texts, parts.website):
        missing.append("the website")
    return missing


def left_out_line(missing: list[str]) -> str:
    """Tell the Producer which example parts its card left out, to put back."""
    named = missing[0] if len(missing) == 1 else f"{', '.join(missing[:-1])} and {missing[-1]}"
    them = "it" if len(missing) == 1 else "them"
    return (
        f"Your end card left out {named}, which the example card has. "
        f"Put {them} back unless the owner asked to remove {them}."
    )
