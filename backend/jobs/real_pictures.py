"""The shop's usable pictures, as the Producer reads them before planning or a fix."""

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from django.conf import settings
from django.db import connection

from . import (
    cast,
    customer_face,
    cut_and_send,
    frame_words,
    library_items,
    notices,
    photo_people,
    photo_polish,
    photo_quality,
    product_edges,
    product_options,
    scene_references,
)
from .library import (
    CUSTOMER_PHOTO_SOURCE,
    CustomerPhoto,
    LibraryEntry,
    entry,
    library_of,
    only_cropped,
    shown_as_it_is,
)
from .models import Job, Scene
from .picture_rules import BEFORE_PICTURES, LAST_RESORT_FACT

LIST_HEADING = "Real pictures of this product, by library number:"
# After a picture whose own pixels are kept (`library.shown_as_it_is`).
AS_IT_IS_LINE = (
    "It passed the on-screen check and is shown as it is, not redrawn, polished or sharpened: "
    "start a scene from it ({fits}) or lay it over the footage on the words page, which shows "
    "all of it."
)
AS_IT_IS_HEADING = (
    "Charts and how-to pictures the ad may show as they are, by library number. Not "
    "drawing references:"
)
CUSTOMER_HEADING = "Customers' photos of this product, from the page's reviews, by library number:"
CUSTOMER_PHOTO_FACT = (
    "A customer's photo is a buyer's own picture of the product. It passed one automatic look "
    "as this product, which can be wrong; the shop's photos are certain. Use one only when no "
    "shop photo shows the side or the use a shot needs. A shot is drawn from it (its number in "
    "photo_this_way): the product is copied and the person and place are drawn new. It is "
    "never kept as the shot, pasted or shown on screen."
)
CUSTOMER_ORIGIN_LINE = f"From {library_items.CUSTOMER_PHOTO_ORIGIN}."
CUSTOMER_PERSON = "Shows a person."
MOST_LINES = 40
# Edge checks made side by side when the plan card is shown or answered.
CHECKS_AT_ONCE = 8
PLAN_GUIDANCE_VERSION = 2
IN_USE = "In use"
PRODUCT_ALONE = "Product alone"
SHOWS_SHOP_PERSON = "Shows the shop's own person."
SHOP_PERSON_KEPT = (
    "Library picture {number} shows the shop's own person, who is not this ad's cast. It was "
    "kept as asked. To show the ad's person instead, draw the shot from this same picture: "
    "draw_product_shots with photo_this_way {number}."
)
SHOP_PERSON_WHY = "it shows the shop's own person and this ad has its own cast"
SHOP_PERSON_SHOT = (
    "real picture {number} shows the product this way, but {why}. "
    "draw_product_shots draws from it so the picture shows the ad's person."
)
# Sent before Dec 22 2026, while code kept a keepable plan photo and drew the scene around it.
OLD_SHOP_PERSON_PLAN_FACT = (
    'A real picture marked "Shows the shop\'s own person" holds whoever the shop photographed. '
    "Kept as a shot (use_shop_photo, or a plan photo that code keeps) it shows that person, "
    "who will not look like this ad's own cast in the other shots. Drawing the shot from that "
    "same picture (draw_product_shots with its number in photo_this_way) keeps the product as "
    "photographed and shows the ad's own person. In an ad with no cast of its own, keeping it "
    "is fine."
)
SHOP_PERSON_PLAN_FACT = (
    'A real picture marked "Shows the shop\'s own person" holds whoever the shop photographed. '
    "Kept as a shot (use_shop_photo) it shows that person, "
    "who will not look like this ad's own cast in the other shots. Drawing the shot from that "
    "same picture (draw_product_shots with its number in photo_this_way) keeps the product as "
    "photographed and shows the ad's own person. In an ad with no cast of its own, keeping it "
    "is fine."
)
REAL_PIXEL_WIDTH = "real pixels across."
UNDER_DETAIL_LINE = (
    "Under the {minimum} pixel detail line: it can start a drawing, it can't be kept as the shot."
)
MORE_PICTURES = "and {count} more in the library"
DRAW_AROUND_COLOUR = "The ad's colour is {colour}: draw_around changes only the colour."
EXACT_SHOT = "real picture {number} is the shot. use_shop_photo, library_item {number}."
# Sent before Dec 22 2026, while code kept a keepable plan photo and drew the scene around it.
OLD_KEEP_SHOT = (
    "real picture {number} shows the product this way. Code keeps picture {number} "
    "and draws the scene around it when you draw this scene, so write the shot as a "
    "wider view of that picture's own moment. To draw this shot new instead, change "
    "the scene's plan first."
)
KEEP_SHOT = (
    "real picture {number} shows the product this way and is good enough to keep. Drawing "
    "this scene draws a new picture from it. To keep picture {number} itself and have the "
    "scene drawn around it: use_shop_photo, library_item {number}, method draw_around."
)
CUSTOMER_SHOT = (
    "customer's photo {number} shows the product this way: drawing this scene draws a new "
    "picture from it, with the ad's own person and place. Nothing of the photo itself is shown."
)
CUT_SHOT = (
    "real picture {number} shows the product this way but {why}, so code does not draw around "
    "it: drawing this scene draws a new picture starting from it.{whole} To keep the real "
    "product, name a picture that shows the whole product, or start the shot from picture "
    "{number} as it is (use_shop_photo, library_item {number}, method crop)."
)
GUESS_SHOT = "no real picture shows the product this way, so the picture model will guess it."


def detail_line() -> int:
    from agents.shop_photo_detail import MIN_REAL_PIXELS

    return MIN_REAL_PIXELS


def real_pictures(
    job: Job, *, inventory: Iterable[LibraryEntry] | None = None
) -> list[LibraryEntry]:
    """The ad's usable original pictures, with photos of the product in use first."""
    usable = product_options.usable(job, library_of(job)) if inventory is None else inventory
    originals = (
        item
        for item in usable
        if library_items.is_original_shop_photo(item) and item.kind not in ("chart", "how-to")
    )
    return sorted(originals, key=lambda item: (item.alone != "no", item.number))


def shown_only(job: Job) -> list[LibraryEntry]:
    """The chart and how-to pictures `real_pictures` leaves out that may be shown as they are."""
    return [
        item
        for item in product_options.usable(job, library_of(job))
        if library_items.is_original_shop_photo(item)
        and item.kind in ("chart", "how-to")
        and shown_as_it_is(item)
    ]


def _as_it_is_line(item: LibraryEntry) -> str:
    fits = "use_shop_photo, method crop" + ("" if only_cropped(item) else " or extend")
    return AS_IT_IS_LINE.format(fits=fits)


def customer_photos(job: Job, *, option: str | None = None) -> list[LibraryEntry]:
    """The customer's real photos usable for this option, apart from the shop's group."""
    return [
        item
        for item in product_options.usable(job, customer_pictures(job), option=option)
        if item.kind not in ("chart", "how-to")
    ]


def real_width(job: Job, item: LibraryEntry) -> float | None:
    """The frame's width in real pixels, without enlargement."""
    measurement = photo_quality.measure_file(job, item.file)
    if measurement is None:
        return None
    return measurement.measured_width / measurement.enlargement


def prepare(job: Job, *, mark_people: bool = False) -> None:
    """Make the list's model checks now, for every real picture of every option and several
    at once, so a later list inside a held transaction (the owner's plan card answer) only
    reads saved answers."""
    items = real_pictures(job)
    if frame_words.look_at_photos(job, items):
        items = real_pictures(job)
    if connection.in_atomic_block:
        # Another connection can't see this transaction's rows.
        for item in items:
            _prepare_one(job, item)
        return
    _prepare_in_parallel(job, items, mark_people=mark_people)


def prepare_customer_photos(job: Job) -> None:
    """Prepare photos that arrived after the card's background checks started."""
    _prepare_in_parallel(job, customer_pictures(job), mark_people=True)


def _prepare_in_parallel(job: Job, items: list[LibraryEntry], *, mark_people: bool) -> None:
    with ThreadPoolExecutor(max_workers=CHECKS_AT_ONCE) as pool:
        list(pool.map(partial(_prepare_in_thread, job, mark_people=mark_people), items))


def _prepare_in_thread(job: Job, item: LibraryEntry, *, mark_people: bool) -> None:
    try:
        if mark_people or isinstance(item.source, CustomerPhoto):
            photo_people.mark(job, item)
        _prepare_one(job, item)
    finally:
        connection.close()


def _prepare_one(job: Job, item: LibraryEntry) -> None:
    product_edges.mark(job, item)
    if not isinstance(item.source, CustomerPhoto):
        photo_polish.product_pixels(job, item)


def customer_pictures(job: Job) -> list[LibraryEntry]:
    """The saved customer photos before filtering to an ad option."""
    if not settings.CUSTOMER_PHOTOS:
        return []
    return [
        entry(row) for row in job.product.library.filter(source__came_from=CUSTOMER_PHOTO_SOURCE)
    ]


def list_for(job: Job, *, saved_only: bool = False) -> str:
    """List usable photos. A caller holding an ad lock uses saved visual checks only."""
    return plan_list(job, saved_only=saved_only)[0]


def plan_list(
    job: Job, *, saved_only: bool = True, include_customer_fact: bool = True
) -> tuple[str, bool]:
    """The list's text and whether one of the listed shop photos shows a person."""
    items = real_pictures(job)
    if not saved_only and frame_words.look_at_photos(job, items[:MOST_LINES]):
        items = real_pictures(job)
    customer = product_options.usable(job, customer_pictures(job))
    shown = shown_only(job)
    if not items and not customer and not shown:
        return "", False
    listed = items[:MOST_LINES]
    customer_listed = customer[: MOST_LINES - len(listed)]
    lines = (
        [LIST_HEADING, *(_line(job, item, saved_only=saved_only) for item in listed)]
        if listed
        else []
    )
    hidden = len(items) + len(customer) - len(listed) - len(customer_listed)
    if customer_listed:
        if listed:
            lines.append(product_edges.LIST_FACT)
        lines.extend(customer_lines(job, customer_listed, include_fact=include_customer_fact))
    if hidden:
        lines.append(MORE_PICTURES.format(count=hidden))
    if listed and not customer_listed:
        lines.append(product_edges.LIST_FACT)
    if shown:
        lines.append(AS_IT_IS_HEADING)
        lines.extend(
            f"{item.number}. {' '.join(item.label.split())} {_as_it_is_line(item)}"
            for item in shown[:MOST_LINES]
        )
    return "\n".join(lines), any(item.person == "body" for item in listed)


def customer_lines(
    job: Job, items: Iterable[LibraryEntry], *, include_fact: bool = True
) -> list[str]:
    """The customer group, using saved checks for an ad plan or a new evidence note."""
    lines = [CUSTOMER_HEADING]
    if include_fact:
        lines.append(CUSTOMER_PHOTO_FACT)
    for item in items:
        facts = _description(item)
        if item.person == "body":
            facts.append(CUSTOMER_PERSON)
        facts.append(f"Colour {item.colour}.")
        if (width := real_width(job, item)) is not None:
            facts.append(f"{round(width)} {REAL_PIXEL_WIDTH}")
        edge = product_edges.saved_mark(job, item) or product_edges.UNKNOWN
        facts.extend((edge.line(), CUSTOMER_ORIGIN_LINE))
        lines.append(" ".join(facts))
    return lines


def _description(item: LibraryEntry) -> list[str]:
    use = IN_USE if item.alone == "no" else PRODUCT_ALONE
    label = " ".join(item.label.split())
    facts = [f"{item.number}. {use}. {label}"]
    if side := library_items.photo_side_label(item.side):
        facts.append(side)
    return facts


def _line(job: Job, item: LibraryEntry, *, saved_only: bool = False) -> str:
    facts = _description(item)
    if item.person == "body":
        facts.append(SHOWS_SHOP_PERSON)
    elif not item.person:
        notices.post_once(
            job, notices.PHOTO_PERSON_UNANSWERED, f"Library photo {item.number}: no person label."
        )
    facts.append(f"Colour {item.colour}.")
    width = real_width(job, item)
    if width is not None:
        minimum = detail_line()
        if width < minimum:
            facts.append(UNDER_DETAIL_LINE.format(minimum=minimum))
        else:
            facts.append(f"{round(width)} {REAL_PIXEL_WIDTH}")
    origin = " ".join(library_items.came_from(item.source).split())
    facts.append(f"From {origin}.")
    on_screen = library_items.not_for_on_screen_use(item.on_screen, item.on_screen_note).strip()
    if on_screen:
        facts.append(on_screen if on_screen.endswith((".", "!", "?")) else on_screen + ".")
    if shown_as_it_is(item):
        facts.append(_as_it_is_line(item))
    if polish := photo_polish.list_line(job, item, prepared_only=saved_only):
        facts.append(polish)
    colour = cut_and_send.ad_colour(job)
    if colour and item.colour not in ("", "none", colour):
        facts.append(DRAW_AROUND_COLOUR.format(colour=colour))
    if library_items.from_customer(item):
        facts.append(customer_face.SOURCE_FACT)
    if words := frame_words.note(item):
        facts.append(words if words.endswith(".") else f"{words}.")
    mark = product_edges.saved_mark(job, item) if saved_only else product_edges.mark(job, item)
    facts.append((mark or product_edges.UNKNOWN).line())
    return " ".join(facts)


def shows_the_product(scene: Scene) -> bool:
    return (
        scene.on_screen != "text"
        and scene.kind != Scene.Kind.TEXT
        and scene.product_motion != "not shown"
        and scene.owner_video is None
    )


def photo_number(saved: str) -> int | None:
    return int(saved) if saved.isdecimal() else None


def not_kept_why(scene: Scene, item: LibraryEntry | None, *, polish: bool = True) -> str:
    """Why the real pixels are unavailable before checking the product's edges and its face."""
    if item is None:
        return "it is not a real picture"
    if why := picture_reference_why(scene, item):
        return why
    if frame_words.not_real(item):
        return frame_words.note(item) or "it has burned-in words code can't take off"
    if not library_items.is_original_shop_photo(item):
        return "it is not a real picture"
    width = real_width(scene.job, item)
    if width is None:
        return "its real width could not be measured"
    if width < detail_line():
        return f"under the {detail_line()} pixel detail line"
    pixels = photo_polish.too_few(scene.job, item) if polish else None
    return photo_polish.not_kept_why(item, pixels) if pixels is not None else ""


def picture_reference_why(scene: Scene, item: LibraryEntry) -> str:
    from agents import hard_list
    from agents.loop import Refused

    if scene_references.excluded_among(scene, [item.number]):
        return "the owner excluded it for this scene"
    try:
        hard_list.refuse_part_picture_elsewhere(scene, [item.number])
        hard_list.refuse_how_to_photo(scene.job, [item.number])
    except Refused as refusal:
        return str(refusal)
    return ""


def customer_face_why(scene: Scene, item: LibraryEntry, person: str | None) -> str:
    if customer_face.must_replace(scene.job, item):
        portrait = cast.portrait(scene.job, person) if person else None
        if portrait is None or not customer_face.has_portrait_or_swap(
            scene.job, item, portrait.file
        ):
            return "a customer's face, and no cast member with a portrait to give it"
    return ""


def shop_person_why(job: Job, item: LibraryEntry) -> str:
    """Whether keeping the shop's person would clash with the ad's existing cast."""
    if item.person != "body" or customer_face.must_replace(job, item):
        return ""
    members = cast.members(job)
    if members and all(member.worn_photo != item.number for member in members):
        return SHOP_PERSON_WHY
    return ""


def whole_pictures(scene: Scene, *, exclude: int) -> str:
    excluded = scene_references.excluded(scene) | {exclude}
    numbers = [
        item.number
        for item in real_pictures(scene.job)[:MOST_LINES]
        if item.number not in excluded and product_edges.mark(scene.job, item).whole
    ]
    if not numbers:
        return ""
    named = ", ".join(map(str, numbers))
    if len(numbers) == 1:
        return f" Real picture {named} shows the whole product."
    return f" Real pictures {named} show the whole product."


def before_pictures(job: Job, scenes: Iterable[Scene]) -> str:
    """One line from each new product scene's saved boxes."""
    shown = sorted(
        (scene for scene in scenes if shows_the_product(scene)), key=lambda scene: scene.number
    )
    if not shown:
        return ""
    library = {item.number: item for item in library_items.drawing_photos(job)}
    lines = [BEFORE_PICTURES]
    guesses = False
    for scene in shown:
        line, guessed = _shot_line(scene, library)
        guesses |= guessed
        lines.append(f"Scene {scene.number}: {line}")
    if guesses:
        lines.append(LAST_RESORT_FACT)
    return "\n".join(lines)


def _shot_line(scene: Scene, library: dict[int, LibraryEntry]) -> tuple[str, bool]:
    if (number := scene.start_photo) is not None:
        return EXACT_SHOT.format(number=number), False
    if (number := photo_number(scene.planned_product_photo)) is not None:
        item = library.get(number)
        if item is not None and isinstance(item.source, CustomerPhoto):
            if why := picture_reference_why(scene, item):
                return _unavailable_plan_line(number, why), False
            return CUSTOMER_SHOT.format(number=number), False
        why = not_kept_why(scene, item)
        if why:
            return _unavailable_plan_line(number, why), False
        assert item is not None
        mark = product_edges.mark(scene.job, item)
        if mark.cut_off:
            return (
                CUT_SHOT.format(
                    number=number, why=mark.why(), whole=whole_pictures(scene, exclude=number)
                ),
                False,
            )
        if customer_face.must_replace(scene.job, item):
            people = cast.visible(scene)
            if not people or all(customer_face_why(scene, item, name) for name in people):
                why = customer_face_why(scene, item, None)
                return _unavailable_plan_line(number, why), False
        if why := shop_person_why(scene.job, item):
            return SHOP_PERSON_SHOT.format(number=number, why=why), False
        return KEEP_SHOT.format(number=number), False
    if (number := photo_number(scene.photo_showing_shot)) is not None:
        from agents.one_agent_note import is_people_shot

        if not is_people_shot(scene):
            return (
                f"real picture {number} shows this shot. use_shop_photo, library_item {number}.",
                False,
            )
        return (
            f"real picture {number}'s product goes into a drawn scene. use_shop_photo "
            "with real_product_in_scene.",
            False,
        )
    return GUESS_SHOT, True


def _unavailable_plan_line(number: int, why: str) -> str:
    return (
        f"picture {number} shows the product this way but can't be kept as the shot "
        f"({why}). A drawing can start from it when the picture is available."
    )
