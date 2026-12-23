"""A second product page joined to the chat's one Product (ADR 0059): the two are shown
together as one product with two pieces. An owner who has no link for the second item can
send its photos instead: their words about it then stand in for the page's.

The joined page's photos are Product photos like any the owner sends, so every step reads
them as the product's own. What is kept here (Product.joined_pages) is which photos are which
piece, and the joined page's words. It is the only gate: a product with no joined page gives
exactly today's calls."""

from collections.abc import Callable, Iterable, Sequence, Set
from dataclasses import dataclass

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field

from . import page
from .library import LibraryEntry, lock_picture_positions
from .models import Product


class JoinedPage(BaseModel):
    """What one joined page says, and the library numbers of its kept photos."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    # Blank when the owner sent the piece's photos, not its link.
    link: str = ""
    name: str
    # The name of the chat's own page's product before the join named both pieces.
    joined_to: str
    page_text: str = ""
    stock: list[str] = Field(default_factory=list)
    rating: str = ""
    reviews: list[str] = Field(default_factory=list)
    photos: list[int] = Field(default_factory=list)
    # The library photos the saved look line was last written from, so a restart after it
    # was saved writes nothing again.
    look_photos: list[int] = Field(default_factory=list)


@dataclass(frozen=True)
class Piece:
    """One piece of a joined product. `photos` is None for the chat's own page: every photo
    no joined page brought."""

    name: str
    photos: frozenset[int] | None = None


def pages_of(product: Product) -> list[JoinedPage]:
    return [JoinedPage.model_validate(kept) for kept in product.joined_pages]


def pieces_of(product: Product) -> list[Piece]:
    """The product's pieces, the chat's own page first; empty when no page was joined."""
    pages = pages_of(product)
    if not pages:
        return []
    return [
        Piece(pages[0].joined_to or "product"),
        *(Piece(each.name, frozenset(each.photos)) for each in pages),
    ]


def names_of(pieces: list[Piece]) -> str:
    return " and ".join(f"the {piece.name}" for piece in pieces)


def piece_with(pieces: list[Piece], number: int | None) -> Piece:
    """The piece library photo `number` shows. `pieces` holds at least the page's own."""
    return next(
        (piece for piece in pieces[1:] if piece.photos and number in piece.photos), pieces[0]
    )


def piece_words(product: Product, piece: Piece) -> str:
    """The page's words about one piece: the chat's own page's, or its joined page's."""
    for joined, other in zip(pages_of(product), pieces_of(product)[1:], strict=True):
        if other == piece:
            return f"{heading(joined)}\n{page.for_model(joined.page_text)}"
    return page.for_model(product.page_text)


@dataclass(frozen=True)
class Alone:
    """One piece of a joined product as the only one a request is about. Requests are worded
    for "the product"; `said` names the piece there, and `kept` keeps the others as they are."""

    name: str
    others: tuple[str, ...] = ()

    def said(self, words: str) -> str:
        for one in ("the product", "The product", "the real product"):
            words = words.replace(one, one.replace("product", self.name))
        return words

    @property
    def kept(self) -> str:
        """For an edit of picture 1 from picture 2, a photo of this piece."""
        others = " and ".join(f"the {name}" for name in self.others)
        return (
            f"Only the {self.name} changes: {others} and everything else in picture 1 stay "
            "exactly as they are, every part, mark and word of them, whatever picture 2 shows "
            "or leaves out."
        )

    def edit(self, words: str) -> str:
        return f"{self.said(words)}\n{self.kept}"


def alone(pieces: list[Piece], piece: Piece) -> Alone:
    return Alone(piece.name, tuple(each.name for each in pieces if each != piece))


def to_drop(
    pieces: list[Piece],
    real: Set[int],
    kept: Iterable[int | None],
    candidates: Sequence[int | None],
    count: int,
) -> list[int]:
    """The first `count` of `candidates` (their positions) a full picture request can leave
    out with every piece still shown by one of its `real` photos, in it or among `kept`."""
    left = [piece_with(pieces, n) for n in (*kept, *candidates) if n in real]
    dropped: list[int] = []
    for at, number in enumerate(candidates):
        if len(dropped) >= count:
            break
        if number in real:
            piece = piece_with(pieces, number)
            if left.count(piece) < 2:
                continue
            left.remove(piece)
        dropped.append(at)
    return dropped


def by_piece(pieces: list[Piece], items: Iterable[LibraryEntry]) -> list[list[LibraryEntry]]:
    """The library `items` each of `pieces` shows, in the order given."""
    items = list(items)
    return [
        [item for item in items if piece_with(pieces, item.number) == piece] for piece in pieces
    ]


def same_piece(product: Product, one: int | None, other: int | None) -> bool:
    """Whether two library photos show the same piece; always so with no joined page."""
    pieces = pieces_of(product)
    return not pieces or piece_with(pieces, one) == piece_with(pieces, other)


def heading(joined: JoinedPage) -> str:
    if not joined.link:
        return f"What the owner said of {joined.name}, joined to this product from their photos:"
    return f"The page joined to this product, for {joined.name} ({joined.link}):"


def added_words(product: Product) -> str:
    """What the joined pages add after the page text a model call reads, each capped on its
    own; "" when no page was joined."""
    return "".join(
        f"\n\n{heading(joined)}\n{page.for_model(joined.page_text)}" for joined in pages_of(product)
    )


def _is(kept: JoinedPage, link: str, name: str) -> bool:
    """Whether `kept` is the piece at `link`; by its name when either has no link."""
    if kept.link and link:
        return page.same_product(kept.link, link)
    return kept.name.casefold() == name.casefold()


def free_name(product: Product, link: str, name: str) -> str:
    """`name`, numbered when another piece has it: requests and rulings know a piece by it."""
    pages = pages_of(product)
    mine = next((each for each in pages if _is(each, link, name)), None)
    first = pages[0].joined_to if pages else product.product_name
    taken = {each.casefold() for each in (first, *(p.name for p in pages if p != mine))}
    free, number = name, 2
    while free.casefold() in taken:
        free, number = f"{name} ({number})", number + 1
    return free


def keep(
    product: Product, link: str, name: str, change: Callable[[JoinedPage | None], JoinedPage]
) -> JoinedPage:
    """Save what `change` makes of the record kept for the piece at `link`, or named `name`
    when it has no link (None when there is none yet), in its place."""
    with transaction.atomic():
        kept = lock_picture_positions(product.pk)
        pages = pages_of(kept)
        at = next((n for n, each in enumerate(pages) if _is(each, link, name)), None)
        changed = change(None if at is None else pages[at])
        if at is None:
            pages.append(changed)
        else:
            pages[at] = changed
        kept.joined_pages = [each.model_dump() for each in pages]
        kept.save(update_fields=["joined_pages"])
    product.joined_pages = kept.joined_pages
    return changed
