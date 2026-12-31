"""The hard list (spec #247 point 13): the only refusals of the shop owner's or the producer's
wish that live in code. Each is a tool answer, a can't with the reason, never a stop:

- another product's page as this chat's: the read-page tool never replaces a session's product
  page. Nothing the owner wants is refused by it: the app opens a chat of its own for the other
  product (agents.own_chats), or its page is joined (agents.join_product_page) when the owner
  wants the two shown together. The answer names both ways;
- a page's how-to photo sent to the picture model (round 13 hair retest: its posed hands
  were copied); the agent still follows its steps in words;
- the video API's limits: code cuts what a clip is sent to them (jobs.cut_and_send), and the
  clip's answer names what was left out and why.

Nothing else is a code refusal of a wish. A new guard is added only after a graded failure,
as a tool answer with a reason, and lives here only if it refuses a wish."""

from adforge.retry import OutsideServiceDown
from jobs import owner_parts, page, scene_references, work
from jobs.library import library_of, shown_as_it_is
from jobs.models import Job, Scene

from .loop import Refused
from .models import JOIN_PRODUCT_PAGE, OPEN_PRODUCT_CHAT


def refuse_part_picture_elsewhere(scene: Scene, numbers: list[int]) -> None:
    """Refuse naming any of the library items `numbers` for `scene` when it is an owner part's
    picture, or a picture made from one, and `scene` doesn't hold that part: such a picture
    goes only to the scenes holding the part."""
    library = {item.number: item for item in library_of(scene.job, include_customer_photos=True)}
    for number in numbers:
        part = owner_parts.part_not_held(scene, library[number], library)
        if part is not None:
            raise Refused(
                f"library item {number} shows an owner part (pictured in library item "
                f"{part.number}: {part.label}), and scene {scene.number} doesn't hold it. A "
                "part's picture, or one made from it, goes only to the scenes holding the "
                "part: name it there."
            )


def refuse_how_to_photo(job: Job, numbers: list[int], *, filming: bool = False) -> None:
    """Refuse sending any of the library items `numbers` to the picture model when it is one
    of the page's how-to photos, or a version of one (Julian, Nov 10 2026 02:00): its posed
    hands and drape would be copied, so it is followed for its steps in words only. `filming`
    a shot that starts from one draws nothing from it, so one shown as it is goes through."""
    library = {item.number: item for item in library_of(job, include_customer_photos=True)}
    for number in numbers:
        item = library.get(scene_references.original_number(job, number))
        if item is None or (filming and shown_as_it_is(item)):
            continue
        if item.kind == "how-to":
            raise Refused(
                f"Library item {number} is a how-to photo: it is never sent to the picture "
                "model, so its pose can't be copied. Follow its steps in words in what you "
                "write, and pick product photos instead."
            )


def refuse_another_product(job: Job, link: str) -> None:
    """Refuse `link` when the job has a product page already and `link` is another
    product's: one ad never mixes two products by replacing its page. Asked before anything
    is read. A link is this ad's product when it is, or its page says it is (where it answers
    from, or the address it names as its own), the link first given, where that page answered
    from, or the address it named as its own."""
    known = [job.product.product_url, job.product.page_final_url, job.product.page_canonical_url]
    if _among(link, known):
        return
    try:
        theirs = work.page_addresses(link)
    except (page.PageUnreadable, OutsideServiceDown) as error:
        raise Refused(
            f"this ad's page, {job.product.product_url}, has already been read, and {link} "
            "couldn't be "
            f"opened to tell whether it is the same product ({error}). Tell the shop owner, "
            "and ask them for a link that works."
        ) from error
    if any(_among(address, known) for address in theirs):
        return
    raise Refused(
        f"this ad is for the product at {job.product.product_url}, whose page has already "
        f"been read, and {link} is another product's page, and this chat's page can't be "
        f"replaced. For an ad of that product, call {OPEN_PRODUCT_CHAT}: the app opens its own "
        "chat and moves the shop owner there. If they want it shown together with this one in "
        f"the same ad, join it with {JOIN_PRODUCT_PAGE}."
    )


def _among(link: str, known: list[str]) -> bool:
    return any(page.same_product(link, each) for each in known if each)
