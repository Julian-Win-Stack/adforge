"""Picking the photos a shop uses to sell what's on a product page. Firecrawl's marked
screenshot numbers its pictures (I1, I2, ...) and text (T0, T1, ...). The picker sees the
screenshot in parts, the numbered lists and the official gallery photos. It keeps the
page's selling photos and any missing gallery shots. They are fetched at their biggest
size and each distinct photo is kept once.

Ported from the tested scripts: docs/scraping-test/ref-photo-test/scripts/point_ref.py,
fix-test/scripts/photo_rec.py and screen-test/scripts/compare.py."""

import io
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal, NamedTuple, Self
from urllib.parse import urlparse

from PIL import Image, ImageOps, ImageStat
from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from gateway.gateway import IMAGE_TYPES
from gateway.types import Handoff

from . import colours, product_options
from .colours import NONE, entries, entry
from .library import Alone, Kind, PictureLabel, PrintedText, Side
from .models import Job
from .photo_urls import from_reviews as from_reviews
from .photo_urls import full_size as full_size
from .photo_urls import same_key as same_key

# Where a picked picture sits on the page. A picture in a reviews section is a buyer's photo
# and is never kept (picked_links), whatever list the picker put it in.
type Place = Literal["gallery", "description", "reviews", "elsewhere"]

# Old saved answers can omit this field. New calls offer the model the three categories.
type PrintedTextAnswer = PrintedText | SkipJsonSchema[None]

# The picker's label rules for one picture's fixed fields (jobs.library.PictureLabel): the
# picker's own, and the labelling call's for a photo the picker never saw.
LABEL_FIELDS = """\
- kind: side (how the product looks from one side), state (the product in another state of \
its own, such as open, unfolded or another pack size), content (what the product holds, out of \
it), in-use (the product being used or worn), result (what using it leaves, the end state, a \
before/after), line-up (this product itself, shown as a picture, beside other products), chart \
(a chart, table or diagram, even one that compares versions, sizes or bundles of this product), \
how-to (steps, a guide or a recipe card showing how to use, fill, prepare or apply this \
product: what goes in, the steps, their order; a how-to wins over chart).
- side: the side of the product facing the camera: front, back, side or top; none when no one \
side of it shows.
- alone: yes when the product is alone on a plain background, no when anything else is in the \
picture.
- colour: the product's colour in the picture: one of the product's colours, as the answer \
lists them; none when the product's own body isn't in the picture, such as what it holds, a \
result on skin, a chart, a how-to with no product body or a face.
- printed_text: how much text is printed on the product itself in this picture. Choose \
"none", "a few large words" (such as a large name or short slogan), or \
"many words or small print" (several lines, badges, claims, or words a buyer would need to \
come close to read). Ignore words around the product.
- target: for a line-up, where this product stands among the others, so it can be told apart \
from them; empty for every other kind.
- label: one sentence saying what the picture shows, as you would tell someone who can't see \
it: the product, its state, what else is in it. For a before/after, say which part is before \
and which is after."""

# The picker's product option (#780): it finds the options and names one in the same answer.
OPTION_FIELD = """\
- option: which of the product's options the picture shows, as the answer lists them; all \
when it shows no single one: packaging, a size chart, a how-to, or several options together."""

PICK_INSTRUCTIONS = f"""\
Look at the whole page the way a shopper would. Pick the photos the shop uses to sell what \
is on this page.

You get screenshots of the page from top to bottom, cut into parts. Every picture has a blue \
box with a blue label "I<n>" in its top-left corner. Every piece of text has a red label \
"T<n>" just above its first line: a new piece starts at each heading, at each short bold or \
large line, and after about 1,200 characters (marked "(continued)"). Labels only appear on \
what a visitor can see; some numbers are missing from the screenshots. You also get a list of \
the numbered pictures (alt text, and where the picture links to if it links to another page) \
and a list of the numbered text pieces (the piece's first line or heading, and its text, \
including text a visitor has to click open).

Keep every picture the shop uses to sell: the big photo at the top, the gallery and its \
thumbnails, photos in the description, lifestyle and in-use photos, how-to pictures, size \
charts, packaging and pictures of every version the shopper can choose. If the page sells \
two products together, keep the pictures of both. Keep pictures that show what this page \
sells next to other items and label them as a line-up, with where it stands (see target below).

Leave out only cards made of words alone and distractions: rows sending the shopper to other \
products, any picture linking to another product's page, ads for something else, the shop logo, \
icons, badges, payment marks, and pictures in pop-ups and sign-up forms. If you're unsure \
whether a photo is a distraction, keep it.

Leave out every picture in a reviews, customer photos, buyer, creator, "shop the look", social \
or shoppable section, even when it shows this product: those are buyers' photos, not the \
shop's. A picture inside a review, next to a buyer's name, stars or a review's words is one.

Answer gallery_images with the I numbers you kept from the product's own gallery and \
more_images with the I numbers you kept from elsewhere on the page.

Then note faces: face_images are the I numbers, among the ones you picked, of pictures that \
show a person's face you could recognise. A body, a hand, an arm, lips or a face turned away, \
cut off or too small to recognise doesn't count.

Then page_blocked: true when the screenshots show a block, error, login or "verify you're \
human" page instead of the shop's product page.

Then options: read every chooser on the page, including ones outside the buy area. List the \
choices in the page's own names, each once; leave the list empty when the page sells one \
version only. Give colours in the colour chooser's own names whenever it has one.

Last, pictures: one entry for every picture you picked, in gallery_images, more_images or \
record_images, each with these fields:
- picture: its mark, "I<n>", or "R<n>" for an official photo.
- place: where the picture sits on the page: gallery (the product's own photo gallery or \
its thumbnails), description (the product's description or details), reviews (a reviews, \
customer photos, buyer, creator or social section), or elsewhere. An official photo R<n> is \
gallery.
- copy_group: a number shared by every copy of one photo: the same shot at another size, crop \
or file, on the page or among the official photos. Every other photo gets a number of its own. \
Pick every copy as usual; the group says they are one photo, and one copy is kept.
{LABEL_FIELDS}
{OPTION_FIELD}

Three more kinds of picture come with the screenshots:

- Hidden pictures. Some numbered pictures could not be drawn in the screenshots because they \
sit inside a scroll box or behind a carousel slide, so you only see their number in the lists. \
Those are given to you as their own small pictures, labelled "I<n> (hidden)". The hidden-picture \
list says which box each one sits in and which drawn pictures share that box: a hidden picture \
that shares the gallery's box with gallery pictures is usually another gallery photo. Judge them \
by the same rules and answer with their I numbers in gallery_images or more_images.

- Official photos R1, R2, ... come from the shop's own gallery and can include photos the \
screenshot didn't show. Apply the same keep rules and put each kept R number in record_images \
when no picked I picture is a copy of that shot. Use the page itself to decide which I pictures \
to keep; use the official photos for finding copies and completing the gallery.

- Video players V1, V2, ... are the page's videos, each shown as its poster or first frame, \
with where it sits (box, position, and which pictures share its box). Answer gallery_videos \
with the V numbers of every video that sits in THIS product's own photo gallery: placed with \
the product photos, as one of the gallery's slides or thumbnails. Where a video sits decides, \
not what its frame shows: the frame only tells the players apart and is not used to judge what \
the video shows, which a later step does by watching it. The rules above apply only to pictures. \
Never leave out a gallery video because its frame looks like another product, shade or version. \
Never a video \
in a reviews, customer, creator, "shop the look", social or shoppable-video section, and never \
a muted background banner. Say in video_notes why you left out each video you did not pick."""

# A photo the picker never saw gets its Face note from a call of its own, worded as the
# picker's note (tested on the 8 test products' 74 photos: backend/broll-test/face_notes.py).
NOTE_FACE_INSTRUCTIONS = """\
You look at one product photo from a shop's page, for an advert. Say whether it shows a \
person's face you could recognise: has_face. A body, a hand, an arm, lips or a face turned \
away, cut off or too small to recognise doesn't count."""

# A photo the picker never saw (one the shop owner sent, or one the page declares) is given
# the picker's fixed fields by a call of its own, worded by the picker's label rules.
LABEL_INSTRUCTIONS = f"""\
You look at one photo for an advert of a shop's product, to say what it shows, as the photos \
picked off the product's page are labelled. You get the photo, what it was sent or kept to \
show (shows), and the product's own text off its page. "The product" below is what the photo \
shows. Answer these fields:
{LABEL_FIELDS}"""

# At most this many of the record's official photos are shown, each picture once.
MOST_RECORD_PHOTOS = 24
# The hidden pictures shown: the biggest this many, at least LEAST_HIDDEN_SIDE px a side on the
# page, in page order.
MOST_HIDDEN = 40
LEAST_HIDDEN_SIDE = 100
# The video players shown, in page order, each video once.
MOST_VIDEOS = 20
# A hidden picture's or video player's line names at most this many drawn pictures in its box.
MOST_BOX_MATES = 8
# The screenshot is cut into parts this tall, from the top, and at most this many are shown.
PART_HEIGHT = 1_200
MOST_PARTS = 14
# A part whose colours vary less than this is blank, and isn't shown.
LEAST_COLOUR_RANGE = 12
# A text piece longer than this is cut to its start and end.
LONGEST_TEXT_PIECE = 2_000
# Two photos whose fingerprints differ in at most this many of their 256 bits are copies.
MOST_BITS_APART = 12
# A picture under this many pixels on either side is never a product photo.
SMALLEST_PHOTO = 100
# A picked picture the picker saw drawn under this many px on a side (or not at all) is
# labelled again from its own file, and its copies found by comparing files: what the picker
# said of it was a guess (round 13, root cause 1).
SEEN_BIG = 150


class PickHandoff(Handoff):
    page_url: str
    page_title: str
    numbered_pictures: str
    numbered_text_pieces: str
    hidden_pictures: str
    official_photos: str
    video_players: str


class PickedPicture(BaseModel):
    """The picker's fields for one picture it kept: its mark, its copy group and the
    library's picture label. The call's schema checks the fixed values; the label's own rules
    (one colour word, a target for a line-up only, a sentence) are the library's, checked
    picture by picture in `label_of`, so one picture that breaks them loses only its own
    fields, never the whole pick."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    picture: str = Field(
        description='The picture\'s mark: "I<n>", or "R<n>" for an official photo.'
    )
    place: Place = Field(
        default="gallery",
        description="Where the picture sits on the page: gallery, description, reviews or "
        "elsewhere.",
    )
    copy_group: int = Field(
        description="The same number for every copy of one photo (another size, crop or file "
        "of the same shot); a different number for every other photo."
    )
    kind: Kind
    side: Side
    alone: Alone
    colour: str = Field(
        description="The product's colour in the picture: one entry of colours, or none when "
        "the product's own body isn't in it."
    )
    target: str = Field(
        description='For a line-up, where this product stands among the others; "" for any '
        "other kind."
    )
    label: str = Field(description="One sentence saying what the picture shows.")
    printed_text: PrintedTextAnswer = None
    # The picker discovers the names in this same call. label_of checks its option against
    # the list it returned.
    option: str = Field(
        default=product_options.ALL,
        description='The product option it shows: one entry of options, or "all" when it '
        "shows no single one.",
    )

    def label_of(self, colours: list[str], options: list[str] | None = None) -> PictureLabel:
        """The picture's label as the library keeps it, its colour as an entry and its
        option as the page names it. Raises ValueError when it breaks the library's rules,
        names a colour that is neither one of `colours`, the picker's list, nor none (a list
        it gave none of takes any), or names an option not in `options` when there are two or
        more (with fewer, every picture is of the one option)."""
        colour = entry(self.colour)
        if colours and colour not in [*colours, NONE]:
            raise ValueError(f"{self.colour!r} isn't one of the product's colours")
        options = options or []
        option = product_options.kept_as(self.option, options) if len(options) > 1 else ""
        return PictureLabel(
            kind=self.kind,
            side=self.side,
            alone=self.alone,
            colour=colour,
            target=self.target,
            option=option,
            label=self.label,
            printed_text=self.printed_text or "",
        )


class PickedPhotos(BaseModel):
    product: str
    gallery_images: list[int]
    more_images: list[int]
    notes: str
    # After the others, as the picker was tested with it: the marks of picked pictures with a
    # face.
    face_images: list[int]
    # Last, so the answers above come as the picker was tested with them.
    page_blocked: bool
    # After it, as the picker was tested with them on hidden pictures and video players.
    record_images: list[int] = []
    gallery_videos: list[int] = []
    video_notes: str = ""
    # After every answer the picker was tested with, before the pictures, whose colours are
    # entries of it (#273 point 2).
    colours: list[str] = Field(
        default=[],
        description="The colours the shop sells this product in, in the page's own names when "
        "it has them, each once; one entry when it is sold in one colour.",
    )
    # After the colours, before the pictures, whose options are entries of it (#780).
    options: list[str] = Field(
        default=[],
        description="The choices in every product chooser on this page, in the page's own "
        "names, each once; empty when it sells one version only.",
    )
    # Last, after every answer the picker was tested with: one entry per picture kept.
    pictures: list[PickedPicture] = []

    @field_validator("colours")
    @classmethod
    def _as_entries(cls, colours: list[str]) -> list[str]:
        return entries(colours)

    @field_validator("options")
    @classmethod
    def _as_names(cls, options: list[str]) -> list[str]:
        return product_options.names(options)


class FaceNoteHandoff(Handoff):
    # Where the photo came from: its link on the page, or its key in the file store when the
    # shop owner attached it. Not a page photo's key, which changes when the page is read again.
    photo: str


class FaceNote(BaseModel):
    has_face: bool


class LabelPhotoHandoff(Handoff):
    # Where the photo came from: its link on the page, or its key in the file store when the
    # shop owner sent it. Not a page photo's key, which changes when the page is read again.
    photo: str
    # What the photo was sent or kept to show, such as the product the ad sells.
    shows: str
    # The product's own text off its page, so the product in the photo can be told apart.
    product_text: str


class PhotoLabel(BaseModel):
    """The labelling call's answer: a photo's fixed fields, as the picker gives them, held to
    the library's label rules by the call itself, as one photo's answer is all there is."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Kind
    side: Side
    alone: Alone
    colour: str = Field(
        description="The product's colour in the picture, one word; two joined by a hyphen."
    )
    target: str = Field(
        description='For a line-up, where this product stands among the others; "" for any '
        "other kind."
    )
    label: str = Field(description="One sentence saying what the picture shows.")
    printed_text: PrintedTextAnswer = None

    # The label's rules (jobs.library.PictureLabel) as validators, which OpenAI's strict
    # schema leaves out: an answer that breaks one is a failed call, asked again, never kept.
    @field_validator("colour", "label")
    @classmethod
    def _said(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("it is empty")
        return value

    @model_validator(mode="after")
    def _a_target_for_a_line_up_only(self) -> Self:
        if (self.kind == "line-up") != bool(self.target.strip()):
            raise ValueError("a line-up names its target, and nothing else has one")
        return self

    def label_of(self, options: list[str] | None = None) -> PictureLabel:
        """The photo's label as the library keeps it, its colour as an entry and its option
        as `options`, the job's, names it: asked only when there are two or more (#780)."""
        answered = getattr(self, "option", product_options.ALL)
        return PictureLabel(
            kind=self.kind,
            side=self.side,
            alone=self.alone,
            colour=entry(self.colour),
            target=self.target,
            option=product_options.kept_as(answered, options or []),
            label=self.label,
            printed_text=self.printed_text or "",
        )


# The labelling call's colour, held to the product's colour list (#273 point 2).
COLOUR_ANSWERED = (
    "The product's colour in the picture: one of the product's colours, or none when its own "
    "body isn't in it."
)


# The labelling call's option, held to the product's options (#780).
OPTION_ANSWERED = (
    "The number of the product option the photo shows, or 0 when it shows no single one: "
    "packaging, a size chart, a how-to, or several options together."
)


def photo_label_for(job: Job) -> type[PhotoLabel]:
    """The labelling call's answer for a photo of `job`'s product: its colour one of the
    product's colours or none, by the answer's schema (colours.answer); and, when the page
    sells two or more options, the option it shows, one of them or all."""
    fields: dict[str, Any] = {
        "colour": (colours.answer(job, none=True), Field(description=COLOUR_ANSWERED))
    }
    if product_options.offered(job):
        fields["option"] = (product_options.answer(job), Field(description=OPTION_ANSWERED))
    return create_model(PhotoLabel.__name__, __base__=PhotoLabel, **fields)


def label_instructions(job: Job) -> str:
    """The labelling call's instructions and the names of the numbered choices."""
    instructions = LABEL_INSTRUCTIONS + colours.instructions(job, none=True)
    if not product_options.offered(job):
        return instructions
    return f"{instructions}\n{OPTION_ANSWERED}\n{product_options.listing(job)}"


def handoff(marks: dict[str, Any], title: str, shown: ShownLines) -> PickHandoff:
    """The page, its numbered pictures and text, and the lines for the pictures shown beside
    the screenshot."""
    page_url = str(marks.get("url") or "")
    pictures = []
    for picture in numbered(marks):
        line = f'I{picture["n"]}: alt="{str(picture.get("alt") or "")[:80]}"'
        link = other_page(str(picture.get("href") or ""), page_url)
        pictures.append(line + (f" links to {link}" if link else ""))
    pieces = []
    for piece in marks.get("secs") or []:
        text = str(piece.get("text") or "")
        if len(text) > LONGEST_TEXT_PIECE:
            text = text[:900] + " … " + text[-300:]
        pieces.append(f"T{piece.get('i')} [{piece.get('heading')}]\n{text}")
    return PickHandoff(
        page_url=page_url,
        page_title=" ".join(title.split()),
        numbered_pictures="\n".join(pictures),
        numbered_text_pieces="\n\n".join(pieces),
        hidden_pictures=shown.hidden_pictures or "(none: every numbered picture was drawn)",
        official_photos=shown.official_photos or "(none)",
        video_players=shown.video_players or "(none)",
    )


class ShownLines(BaseModel):
    """The lines naming the pictures shown beside the screenshot, one per picture shown."""

    hidden_pictures: str = ""
    official_photos: str = ""
    video_players: str = ""


def numbered(marks: dict[str, Any]) -> list[dict[str, Any]]:
    """The pictures the marking script numbered, those a visitor can see, that are big
    enough to be a product photo."""
    return [
        picture
        for picture in marks.get("imgs") or []
        if isinstance(picture, dict)
        and isinstance(picture.get("n"), int)
        and not too_small(picture)
    ]


def too_small(picture: dict[str, Any]) -> bool:
    """Whether a numbered picture is under SMALLEST_PHOTO px on a side: at its biggest size
    when it was `measured` (picker_grids.measured), else as the browser loaded it. A picture
    of unknown size isn't, and nor is one with a bigger size to fetch: in its srcset, or by
    taking a size off its link."""
    measured = picture.get("measured")
    if measured:
        return bool(min(measured) < SMALLEST_PHOTO)
    if size_unknown(picture):
        return False
    if best_url(picture) != _link(picture.get("src")):
        return False
    return bool(min(picture["nw"], picture["nh"]) < SMALLEST_PHOTO)


def size_unknown(picture: dict[str, Any]) -> bool:
    """Whether the page reader doesn't know a numbered picture's size, as for a CSS
    background or a picture not loaded yet (0 by 0)."""
    width, height = picture.get("nw"), picture.get("nh")
    return not isinstance(width, int) or not isinstance(height, int) or not width or not height


class PickedLink(NamedTuple):
    """A picked photo's link at its biggest size, the link as the page or record gave it,
    whether the picker marked it with a face: None for an official photo, which it doesn't
    note; and its mark, I<n> or R<n>."""

    url: str
    as_given: str
    has_face: bool | None
    mark: str


def picked_links(
    picked: PickedPhotos, marks: dict[str, Any], record_urls: list[str]
) -> list[PickedLink]:
    """The picked photos' links, the gallery's, then the rest of the page's, then the
    record's official photos. Numbers the page or record didn't show are dropped, and so are
    marks of pictures that weren't picked, pictures the picker placed in a reviews section and
    links known to be buyers' review photos (photo_urls.from_reviews)."""
    by_number = {picture["n"]: picture for picture in numbered(marks)}
    in_reviews = {picture.picture for picture in picked.pictures if picture.place == "reviews"}
    links = [
        PickedLink(
            best_url(by_number[number]),
            widest_url(by_number[number]),
            number in picked.face_images,
            f"I{number}",
        )
        for number in [*picked.gallery_images, *picked.more_images]
        if number in by_number
    ] + [
        PickedLink(full_size(record_urls[number - 1]), record_urls[number - 1], None, f"R{number}")
        for number in picked.record_images
        if 1 <= number <= len(record_urls)
    ]
    return [
        link
        for link in links
        if link.mark not in in_reviews
        and not from_reviews(link.url)
        and not from_reviews(link.as_given)
    ]


def seen_small(mark: str, marks: dict[str, Any], shown_tiles: set[str]) -> bool:
    """Whether the picker saw the picture it knows as `mark` only small, or not at all: a
    picture drawn in the screenshot under SEEN_BIG px on a side (when its drawn size is
    known), or a hidden picture or official photo whose tile isn't among the `shown_tiles` of
    the grids it was shown (as when the safety filter left its grid out)."""
    if mark.startswith("R"):
        return mark not in shown_tiles
    picture = next((picture for picture in numbered(marks) if f"I{picture['n']}" == mark), None)
    if picture is None:
        return True
    if picture.get("shown") is False:
        return f"{mark} (hidden)" not in shown_tiles
    # A drawn picture whose drawn size the page reader didn't give is taken at the picker's
    # word, as before.
    drawn = (_side(picture, "w"), _side(picture, "h"))
    return 0 < min(drawn) < SEEN_BIG


def record_photo_urls(record: dict[str, Any]) -> list[str]:
    """Every official photo in the record, each picture once: its variants' photos, then the
    product's own, at most MOST_RECORD_PHOTOS. The picker knows them as R1, R2, ..."""
    names: set[str] = set()
    urls: list[str] = []
    images = [image for variant in _variants(record) for image in variant.get("images") or []]
    for image in [*images, *(record.get("images") or [])]:
        url = _link(image.get("url") if isinstance(image, dict) else image)
        if url and _name(url) not in names:
            names.add(_name(url))
            urls.append(url)
    return urls[:MOST_RECORD_PHOTOS]


def hidden(marks: dict[str, Any]) -> list[dict[str, Any]]:
    """The numbered pictures the screenshot couldn't draw that the picker is shown: the
    MOST_HIDDEN biggest at least LEAST_HIDDEN_SIDE px a side, in page order."""
    undrawn = [
        picture
        for picture in numbered(marks)
        if picture.get("shown") is False
        and _side(picture, "w") >= LEAST_HIDDEN_SIDE
        and _side(picture, "h") >= LEAST_HIDDEN_SIDE
    ]
    biggest = sorted(undrawn, key=lambda p: -_side(p, "w") * _side(p, "h"))[:MOST_HIDDEN]
    return sorted(biggest, key=lambda picture: picture["n"])


def hidden_line(picture: dict[str, Any], marks: dict[str, Any]) -> str:
    """What the picker is told of a hidden picture: how much of it shows, its size, where it
    is, what hides it and which drawn pictures share its box."""
    box = picture.get("box") or 0
    mates = box_mates(marks, box)
    return (
        f"I{picture['n']} (hidden): {round(float(picture.get('vis') or 0) * 100)}% visible, "
        f"{_side(picture, 'w')}x{_side(picture, 'h')} px at {_side(picture, 'y')} px down the "
        "page, "
        + (
            f"cut off by box {box}, "
            if box and picture.get("disp", True)
            else "not displayed at all (a collapsed menu, popup or inactive tab), "
        )
        + (
            f"box shared with drawn pictures {', '.join(mates)}"
            if mates
            else "no drawn picture shares its box"
        )
    )


def box_mates(marks: dict[str, Any], box: int) -> list[str]:
    """The drawn pictures in `box`, by their labels, at most MOST_BOX_MATES."""
    if not box:
        return []
    return [
        f"I{picture['n']}"
        for picture in numbered(marks)
        if picture.get("box") == box and picture.get("shown", True)
    ][:MOST_BOX_MATES]


def _side(picture: dict[str, Any], key: str) -> int:
    value = picture.get(key)
    return round(value) if isinstance(value, int | float) else 0


def _variants(record: dict[str, Any]) -> list[dict[str, Any]]:
    variants = record.get("variants")
    return [v for v in variants if isinstance(v, dict)] if isinstance(variants, list) else []


def _link(url: Any) -> str:
    if not isinstance(url, str):
        return ""
    if url.startswith("//"):
        url = "https:" + url
    return url if url.startswith(("http://", "https://")) else ""


def _name(url: str) -> str:
    """A picture's file name without its type or size part, so one picture at two sizes
    has one name."""
    name = urlparse(full_size(url)).path.rstrip("/").split("/")[-1]
    name = re.sub(r"\.[a-z0-9]{2,5}$", "", name, flags=re.I)
    name = re.sub(r"(_\d+x\d*|_\d+x|-\d+x\d+|\._[A-Z0-9_,]+_)$", "", name)
    return name.casefold()


def other_page(href: str, page_url: str) -> str:
    """Where a picture links to, when it links to another page: its path, with its host if
    that is another site. "" if it links nowhere, to this page or to a picture."""
    if not href:
        return ""
    link, page = urlparse(href), urlparse(page_url)
    if link.scheme not in ("http", "https") or (
        link.path.rstrip("/") == page.path.rstrip("/") and link.netloc == page.netloc
    ):
        return ""
    if link.path.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")):
        return ""
    return (link.netloc if link.netloc != page.netloc else "") + link.path


def best_url(picture: dict[str, Any]) -> str:
    """The link to a picture at its biggest size: the widest in its srcset, else its src,
    with any size the shop's image server was asked for taken off."""
    return full_size(widest_url(picture))


def widest_url(picture: dict[str, Any]) -> str:
    """The link to the widest size of a picture its srcset offers, else its src, as the
    page gives it."""
    url, widest = str(picture.get("src") or ""), 0
    # Split at a comma followed by a space: some image links hold commas.
    for candidate in re.split(r",\s+", str(picture.get("srcset") or "").strip()):
        bits = candidate.strip().split()
        if (
            len(bits) == 2
            and bits[0].startswith(("http", "//"))
            and bits[1].endswith("w")
            and bits[1][:-1].isdigit()
            and int(bits[1][:-1]) > widest
        ):
            widest, url = int(bits[1][:-1]), bits[0]
    if url.startswith("//"):
        url = "https:" + url
    return url


# A kept page photo smaller than this on its longest side is posted as TINY_PAGE_PHOTO.
TINY_SIDE = 400


class Readable(NamedTuple):
    """A picture in a format the models read: its bytes and its type."""

    content: bytes
    content_type: str


def readable(content: bytes) -> Readable | None:
    """The picture `content` holds, judged by its bytes, in a format the models read
    (IMAGE_TYPES): a PNG, JPEG, WebP or GIF as it is; any other picture Pillow opens, such as
    AVIF, turned upright and saved as PNG. None when Pillow can't open it as a picture."""
    try:
        with Image.open(io.BytesIO(content)) as image:
            content_type = Image.MIME.get(image.format or "", "")
            if content_type in IMAGE_TYPES:
                return Readable(content, content_type)
            upright = ImageOps.exif_transpose(image)
            if upright.mode not in PNG_MODES:
                upright = upright.convert("RGBA" if "A" in upright.getbands() else "RGB")
            png = io.BytesIO()
            upright.save(png, format="PNG")
    except OSError, ValueError, Image.DecompressionBombError:
        return None
    return Readable(png.getvalue(), "image/png")


# The picture modes a PNG holds as they are; a picture in any other is turned into RGB(A).
PNG_MODES = frozenset({"1", "L", "LA", "I", "I;16", "P", "RGB", "RGBA"})


def size_of(content: bytes) -> tuple[int, int] | None:
    """A photo's width and height in pixels, or None when it can't be read as an image."""
    try:
        with Image.open(io.BytesIO(content)) as image:
            return image.size
    except OSError:
        return None


def dhash(content: bytes) -> int:
    """A photo's fingerprint: 256 bits, each saying whether a spot of the photo, in black and
    white at 17 by 16, is lighter than the spot to its right. The same photo at another size
    gets nearly the same bits. It ignores colour, so the same product photographed in two
    shades gets nearly the same bits too: that is accepted."""
    with Image.open(io.BytesIO(content)) as image:
        # A see-through background counts as white, as in the photos it was tested on.
        flat = Image.new("RGBA", image.size, "white")
        flat.alpha_composite(image.convert("RGBA"))
        pixels = flat.convert("L").resize((17, 16)).tobytes()
    bits = 0
    for y in range(16):
        for x in range(16):
            bits = (bits << 1) | (pixels[y * 17 + x] > pixels[y * 17 + x + 1])
    return bits


# Two pictures are the same photo at two sizes only when their average colours are at most
# this far apart on every channel (0 to 255), since the fingerprint ignores colour.
MOST_COLOUR_APART = 10
# A smaller picture is tried as a crop of the bigger one at this many places along the side it
# was cut from, as a thumbnail is often a crop of the photo (Etsy's 340 x 270 of a square).
CROP_PLACES = 9
# Pictures whose shapes (width / height) differ by at most this much are compared whole.
SAME_SHAPE = 0.03


class Look(NamedTuple):
    """What is kept of a picture to tell whether another is the same photo at another size:
    its size in pixels and a small copy of it."""

    size: tuple[int, int]
    small: Image.Image


def look_of(content: bytes) -> Look | None:
    """A picture's Look, or None when it can't be read as a picture."""
    try:
        with Image.open(io.BytesIO(content)) as image:
            flat = Image.new("RGBA", image.size, "white")
            flat.alpha_composite(image.convert("RGBA"))
            small = flat.convert("RGB")
            small.thumbnail((256, 256))
            return Look(image.size, small)
    except OSError, ValueError, Image.DecompressionBombError:
        return None


def _bits(image: Image.Image) -> int:
    pixels = image.convert("L").resize((17, 16)).tobytes()
    bits = 0
    for y in range(16):
        for x in range(16):
            bits = (bits << 1) | (pixels[y * 17 + x] > pixels[y * 17 + x + 1])
    return bits


def _crops(image: Image.Image, shape: float) -> Iterator[Image.Image]:
    """`image` whole when its shape is near `shape`, else cut to `shape` at CROP_PLACES places
    along its longer side."""
    width, height = image.size
    if abs(width / height - shape) <= SAME_SHAPE * shape:
        yield image
        return
    if width / height > shape:
        cut = max(1, round(height * shape))
        for place in range(CROP_PLACES):
            left = round((width - cut) * place / (CROP_PLACES - 1))
            yield image.crop((left, 0, left + cut, height))
    else:
        cut = max(1, round(width / shape))
        for place in range(CROP_PLACES):
            top = round((height - cut) * place / (CROP_PLACES - 1))
            yield image.crop((0, top, width, top + cut))


def _colours_near(one: Image.Image, other: Image.Image) -> bool:
    means = zip(ImageStat.Stat(one).mean, ImageStat.Stat(other).mean, strict=True)
    return all(abs(a - b) <= MOST_COLOUR_APART for a, b in means)


def same_photo(one: Look, other: Look) -> bool:
    """Whether two pictures are one photo at two sizes, or the smaller a crop of the bigger
    (a thumbnail): the smaller one's fingerprint is near the bigger one's, whole or cut to
    the smaller one's shape, and their colours are near. Judged by the pictures alone, not
    their links or what the picker said."""
    small, big = sorted((one, other), key=lambda look: look.size[0] * look.size[1])
    shape = small.size[0] / small.size[1]
    small_bits = _bits(small.small)
    return any(
        alike(small_bits, _bits(crop)) and _colours_near(small.small, crop)
        for crop in _crops(big.small, shape)
    )


def bigger(one: Look, other: Look) -> bool:
    """Whether `one` has more pixels than `other`."""
    return one.size[0] * one.size[1] > other.size[0] * other.size[1]


def fingerprint_of(content: bytes) -> int | None:
    """The photo's fingerprint (dhash), or None when it can't be read as a photo."""
    try:
        return dhash(content)
    except OSError, ValueError, Image.DecompressionBombError:
        return None


def alike(one: int, other: int) -> bool:
    """Whether two fingerprints are of copies of one photo: at most MOST_BITS_APART apart."""
    return (one ^ other).bit_count() <= MOST_BITS_APART


class Copies:
    """Photos seen so far, to keep each photo once: two are copies when their links differ
    only in size, or their fingerprints differ in at most MOST_BITS_APART bits. Kept photos
    are numbered from 0 in the order kept."""

    def __init__(self) -> None:
        self._keys: dict[str, int] = {}
        self._hashes: list[tuple[int, int]] = []

    def seen_link(self, url: str) -> bool:
        """Whether a photo at this link, at any size, was already kept."""
        return self.kept_at_link(url) is not None

    def kept_at_link(self, url: str) -> int | None:
        """The number of the kept photo at this link, at any size, if one was kept."""
        return self._keys.get(same_key(url))

    def is_new(self, url: str, content: bytes) -> bool:
        """Whether the photo isn't a copy of one already kept; if so, it counts as kept."""
        return self.copy_of(url, content) is None

    def copy_of(self, url: str, content: bytes) -> int | None:
        """The number of the kept photo this one is a copy of, or None if it is new; if so,
        it counts as kept."""
        kept = self.kept_at_link(url)
        if kept is not None:
            return kept
        fingerprint = fingerprint_of(content)
        if fingerprint is not None:
            for kept_hash, number in self._hashes:
                if alike(fingerprint, kept_hash):
                    return number
        number = len(self._keys)
        self._keys[same_key(url)] = number
        if fingerprint is not None:
            self._hashes.append((fingerprint, number))
        return None


@contextmanager
def any_size() -> Iterator[None]:
    """Let Pillow open a picture of any size: a full-page screenshot is far taller than its
    guard against picture bombs allows. Only for pictures that came from Firecrawl. The
    guard is Pillow's own setting, so it is off for the whole process meanwhile; nothing
    else opens pictures while the screenshot is cut, as the copy call shows none."""
    limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None
    try:
        yield
    finally:
        Image.MAX_IMAGE_PIXELS = limit


def parts(screenshot: bytes) -> list[tuple[int, bytes]]:
    """The screenshot cut into parts PART_HEIGHT tall from the top, blank ones left out, at
    most MOST_PARTS: each part's top, in pixels down the page, and the part as a JPEG."""
    with any_size(), Image.open(io.BytesIO(screenshot)) as opened:
        page = opened.convert("RGB")
    cut: list[tuple[int, bytes]] = []
    for top in range(0, page.height, PART_HEIGHT):
        part = page.crop((0, top, page.width, min(top + PART_HEIGHT, page.height)))
        small = part.resize((96, max(1, part.height // 20)))
        if max(high - low for low, high in ImageStat.Stat(small).extrema) < LEAST_COLOUR_RANGE:
            continue
        file = io.BytesIO()
        part.save(file, "JPEG", quality=80)
        cut.append((top, file.getvalue()))
        if len(cut) >= MOST_PARTS:
            break
    return cut
