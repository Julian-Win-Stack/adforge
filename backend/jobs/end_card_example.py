"""The app's end card for one ad, drawn from its saved facts and pictures and the changes the
owner asked for."""

import re
from colorsys import hls_to_rgb, rgb_to_hls
from dataclasses import dataclass
from html import escape
from io import BytesIO
from math import dist
from typing import cast

from bs4 import BeautifulSoup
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

CARD_HEADING = "The end card the app puts on this ad"
CHANGE_TOOL = "change_end_card"

# The parts the change tool can set, hide or put back, by the name the Producer passes.
PHOTO, NAME, FACT, PRICE, RATING, BUTTON, WEBSITE, LOGO = (
    "photo",
    "name",
    "fact",
    "price",
    "rating",
    "button",
    "website",
    "logo",
)
GROUND_COLOUR, WORDS_COLOUR, BUTTON_COLOUR, WHOLE_CARD = (
    "ground_colour",
    "words_colour",
    "button_colour",
    "whole_card",
)
PARTS = (
    PHOTO,
    NAME,
    FACT,
    PRICE,
    RATING,
    BUTTON,
    WEBSITE,
    LOGO,
    GROUND_COLOUR,
    WORDS_COLOUR,
    BUTTON_COLOUR,
    WHOLE_CARD,
)
# Parts that can be hidden; the rest can only be set or put back.
HIDEABLE = frozenset((PRICE, RATING, BUTTON, WEBSITE, LOGO))
# Parts whose only change is to hide them.
HIDE_ONLY = frozenset((RATING, WEBSITE, LOGO))
COLOURS = frozenset((GROUND_COLOUR, WORDS_COLOUR, BUTTON_COLOUR))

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


@dataclass(frozen=True)
class AppCard:
    """The card's HTML and, in plain words, each part it shows on this ad."""

    html: str
    shows: tuple[str, ...]
    has_photo: bool


def _chosen_photo(job: Job, assets: ad_words.Assets, changes: dict[str, str]) -> _Picture | None:
    named = changes.get(PHOTO)
    if named and (key := assets.pictures.get(named)):
        if picked := _screen_asset(job, named, key):
            return picked
    elif named:
        _warn(job, f"The end card's saved photo {named} is not in the ad's library any more.")
    return _photo(job, assets)


def _wrapped(html: str) -> str:
    return (
        '<section id="example-card" data-start="end-card:start" data-end="end-card:end">\n'
        f"{html}\n</section>"
    )


def app_card(job: Job) -> AppCard:
    """Draw this ad's end card: the best eligible photo of the product option, its name, fact
    line, price, rating, Shop now button, website and logo, with the saved changes applied.

    The end card shows the product even when the filmed shots exclude people, hands or faces.
    A worn photo can be cropped to the product.
    """
    changes: dict[str, str] = job.end_card_changes or {}
    if whole := changes.get(WHOLE_CARD):
        return AppCard(
            _wrapped(whole), ("your own whole card, saved with the owner's words",), True
        )
    assets = ad_words.assets_for(job)
    chosen = _chosen_photo(job, assets, changes)
    photo_html = ""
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
            f'<img src="{escape(chosen.name)}" alt=""><div class="card-sweep"></div></div>'
        )
    ground, ink, accent = _colours(colour, main)
    ground = changes.get(GROUND_COLOUR) or ground
    ink = changes.get(WORDS_COLOUR) or ink
    accent = changes.get(BUTTON_COLOUR) or accent
    logo_html = "" if LOGO in changes else _logo(job, assets, light_ink=_light(ink))
    rating = job.product.selling_facts.get("rating")
    texts = {
        NAME: changes.get(NAME) or job.product.product_name,
        FACT: changes.get(FACT, job.end_card_line),
        PRICE: changes.get(PRICE, ad_words.display_card_price(job)),
        RATING: ""
        if RATING in changes or not isinstance(rating, str)
        else rating.replace("; ", " · "),
        BUTTON: changes.get(BUTTON, "Shop now"),
        WEBSITE: "" if WEBSITE in changes else assembly.website_of(job.product.product_url),
    }
    rows = (
        ("name", texts[NAME], 0.15),
        ("fact", texts[FACT], 0.21),
        ("price", texts[PRICE], 0.27),
        ("trust", texts[RATING], 0.33),
        ("action", texts[BUTTON], 0.39),
        ("url", texts[WEBSITE], 0.45),
    )
    parts = "\n".join(
        f'<div class="card-row card-{part}"><div style="animation-delay:{delay:g}s;'
        f'{f"background:{accent}" if part == "action" else ""}">{escape(text)}</div></div>'
        for part, text, delay in rows
        if text
    )
    html = (
        f"<style>{_STYLE}</style>\n"
        '<section id="example-card" data-start="end-card:start" data-end="end-card:end" '
        f'style="background:{ground};color:{ink}">\n<div class="card-stack">\n{logo_html}\n'
        f'{photo_html}\n<div class="card-copy">\n{parts}\n</div>\n</div></section>'
    )
    shows = [
        f"the shop logo ({_logo_name(logo_html)})" if logo_html else "",
        f"the product photo {chosen.name}"
        if chosen is not None
        else (
            "no product photo yet: no library photo of the product may be shown. Make a "
            f"product picture with make_picture from the shop's photos and set it with "
            f"{CHANGE_TOOL} as the photo; this one change needs no owner's words"
        ),
        *(
            f"the {label} “{texts[part]}”"
            for part, label in (
                (NAME, "product name"),
                (FACT, "fact line"),
                (PRICE, "price"),
                (RATING, "rating"),
                (BUTTON, "button"),
                (WEBSITE, "website"),
            )
            if texts[part]
        ),
    ]
    if not texts[FACT]:
        shows.append("no fact line yet: write_words_page sets it")
    return AppCard(html, tuple(line for line in shows if line), chosen is not None)


def is_colour(text: str) -> bool:
    return bool(_HEX.fullmatch(text))


def _light(ink: str) -> bool:
    return is_colour(ink) and sum(rgb_of(ink)) > 3 * 200


def _logo_name(logo_html: str) -> str:
    found = re.search(r'src="([^"]+)"', logo_html)
    return found.group(1) if found else "shop logo"


_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def working_card(job: Job) -> str:
    """The HTML of this ad's end card, as the app puts it on the ad."""
    return app_card(job).html


def without_typed_card(html: str) -> tuple[str, bool]:
    """Leave out every part of the page that starts on the end card, and end anything that
    lasts to the card's end as the card starts, keeping its words over the scenes: the app
    draws the card."""
    soup = BeautifulSoup(html, "html.parser")
    changed = False
    for tag in soup.find_all(True):
        if tag.decomposed:
            continue
        if str(tag.get("data-start", "")).strip().startswith("end-card:"):
            tag.decompose()
            changed = True
        elif str(tag.get("data-end", "")).strip().startswith("end-card:end"):
            tag["data-end"] = "end-card:start"
            changed = True
    return (str(soup), True) if changed else (html, False)


def with_app_card(words_html: str, card: AppCard) -> str:
    """The page the app draws: the Producer's words over the scenes, then the app's card."""
    return f"{words_html}\n{card.html}"


def told(card: AppCard, changes: dict[str, str] | None) -> str:
    """What the Producer is told about the card on every words page answer and at editing."""
    saved = (
        " Changes saved with the owner's words: "
        + "; ".join(
            f"{part.replace('_', ' ')} {'hidden' if value == '' else 'set'}"
            for part, value in changes.items()
        )
        + "."
        if changes
        else ""
    )
    return (
        f"{CARD_HEADING}: {'; '.join(card.shows)}.{saved} The app puts this card on the ad "
        "after the last scene, so leave the end card out of your words page. A part of it "
        f"changes only through {CHANGE_TOOL}, with the owner's words that asked for it."
    )
