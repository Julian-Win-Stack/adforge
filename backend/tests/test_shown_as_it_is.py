"""A picture of a screen or paper product's own screen or pages is shown as it is
(`library.shown_as_it_is`): what the on-screen check is told, and what keeps the picture's own
pixels."""

from typing import Any

import pytest

from agents import reusable_media, shop_photo_detail
from agents.loop import Refused
from agents.models import ToolCall
from agents.product_shots import _captionless_file
from agents.scene_agent import new_place_photo
from agents.scene_agent.silent import PhotoFit
from chat.models import Session
from jobs import frame_words, library, on_screen_check, real_photo
from jobs.models import Job, ProducedItem, Product, Scene


@pytest.mark.parametrize(
    ("page_words", "kind", "answer", "shown"),
    [
        (
            "Sewing patterns to print at home.",
            "chart",
            {"on_screen": "yes", "own_screen_or_page": "yes", "reason": "Clear pattern pages."},
            True,
        ),
        (
            "A linen shirt in six sizes.",
            "chart",
            {"on_screen": "no", "own_screen_or_page": "no", "reason": "A size chart."},
            False,
        ),
        # A how-to photo that passed is still not the product's own page.
        (
            "A silk scarf.",
            "how-to",
            {"on_screen": "yes", "own_screen_or_page": "no", "reason": "Clean photos of hands."},
            False,
        ),
        # An answer saved before the question was asked.
        ("A silk scarf.", "how-to", {"on_screen": "yes", "reason": "A clean photo."}, False),
        # Its own page, but nothing on it can be read.
        (
            "Sewing patterns to print at home.",
            "chart",
            {"on_screen": "no", "own_screen_or_page": "yes", "reason": "Too blurry to read."},
            False,
        ),
    ],
    ids=["pattern-page", "clothing-size-chart", "scarf-how-to", "saved-before", "unreadable"],
)
@pytest.mark.django_db
def test_a_paper_products_page_is_shown_as_it_is_and_a_clothing_size_chart_is_not(
    monkeypatch: pytest.MonkeyPatch, page_words: str, kind: str, answer: dict[str, str], shown: bool
) -> None:
    product = Product.objects.create(product_name="It", page_text=page_words)
    job = Job.objects.create(product=product)
    row = product.library.create(
        number=1,
        file="page.png",
        source=library.PagePhoto(photo=1).model_dump(),
        kind=kind,
        side="none",
        alone="no",
        colour="none",
        label="A page.",
    )
    asked: list[on_screen_check.OnScreenHandoff] = []

    def call(**request: Any) -> on_screen_check.OnScreenAnswer:
        asked.append(request["handoff"])
        return on_screen_check.OnScreenAnswer.model_validate(
            {"taken_by": "shop", "problems": []} | answer
        )

    monkeypatch.setattr(on_screen_check, "call_model", call)
    on_screen_check.check(job, row)

    assert asked[0].page_words == page_words
    [item] = library.library_of(job)
    assert item.on_screen == answer["on_screen"]
    assert library.shown_as_it_is(item) is shown


@pytest.mark.parametrize(
    ("kind", "asked", "fit"),
    [
        ("how-to", "extend", "crop"),
        ("how-to", "draw_around", "crop"),
        ("content", "draw_around", "extend"),
        ("content", None, "extend"),
        ("content", "crop", "crop"),
    ],
)
def test_a_picture_shown_as_it_is_keeps_its_pixels_and_a_how_to_never_reaches_the_picture_model(
    kind: str, asked: Any, fit: str
) -> None:
    page = library.LibraryEntry(
        number=1,
        file="page.png",
        kind=kind,
        side="none",
        alone="yes",
        colour="none",
        label="A page.",
        source=library.PagePhoto(photo=1),
        on_screen="yes",
        on_screen_note=on_screen_check.OWN_SCREEN_OR_PAGE,
        words=library.FrameWords(
            blocks=[library.WordBlock(left=0, top=0, right=50, bottom=20, on_product=False)]
        ),
    )
    call = PhotoFit(method=asked, real_product_in_scene=True, match_scenes=[2]).as_it_is(page)

    assert (call.method, call.sharpen, call.real_product_in_scene) == (fit, False, False)
    assert call.match_scenes == []
    # A second pass (the background step's) changes nothing.
    assert call.as_it_is(page) is call
    assert call.as_it_is_note(page)
    # Never set in a new place, though it is the product alone in a shot of the product.
    scene = Scene(on_screen="product")
    assert not new_place_photo.is_new_place(page, scene)
    assert not new_place_photo.is_new_place(page, scene, asked=True)
    # The page's words are what it shows, so they are not erased as a caption would be.
    assert not frame_words.needs_erase(page, None)
    assert not frame_words.note(page)
    failed = page.model_copy(update={"on_screen": "no"})
    assert PhotoFit(method=asked).as_it_is(failed).method == asked
    assert not PhotoFit(method=asked).as_it_is_note(failed)
    assert new_place_photo.is_new_place(failed, scene)
    assert frame_words.needs_erase(failed, None)
    assert frame_words.note(failed)


def test_a_how_to_with_too_little_detail_is_not_offered_the_extend_it_never_gets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(real_photo, "cut_instead_of_extended", lambda *_: False)
    how_to = library.LibraryEntry(
        number=1,
        file="page.png",
        kind="how-to",
        side="none",
        alone="no",
        colour="none",
        label="A page.",
        source=library.PagePhoto(photo=1),
        on_screen="yes",
        on_screen_note=on_screen_check.OWN_SCREEN_OR_PAGE,
    )
    assert shop_photo_detail.fit_used(how_to, "extend") == "crop"
    of_a_scarf = how_to.model_copy(update={"on_screen_note": "Clean photos of hands."})
    assert shop_photo_detail.fit_used(of_a_scarf, "extend") == "extend"


@pytest.mark.django_db
def test_a_how_to_page_shown_as_it_is_can_be_filmed_but_not_drawn_from() -> None:
    job = Job.objects.create(product=Product.objects.create())
    job.product.library.create(
        number=1,
        file="page.png",
        source=library.PagePhoto(photo=1).model_dump(),
        kind="how-to",
        side="none",
        alone="no",
        colour="none",
        label="A page.",
        on_screen="yes",
        on_screen_note=on_screen_check.OWN_SCREEN_OR_PAGE,
    )
    scene = job.scenes.create(number=1)
    reusable_media.check_ancestry(scene, ["page.png"], filming=True)
    with pytest.raises(Refused):
        reusable_media.check_ancestry(scene, ["page.png"])

    # A clip filmed from it can be used again.
    session = Session.objects.create()
    clip = ProducedItem.objects.create(
        job=job,
        scene=scene,
        kind=ProducedItem.Kind.CLIP,
        file="clip.mp4",
        seconds=4,
        sent={"starting_picture": {"file": "page.png"}},
    )
    call = ToolCall.objects.create(
        session=session, job=job, agent="producer", tool="reuse_clip", arguments={}
    )
    assert reusable_media.use_clip(call, job.scenes.create(number=2), clip).file == clip.file

    # A how-to photo of a product with a body is refused though it passed the check.
    job.product.library.update(on_screen_note="Clean photos of hands.")
    with pytest.raises(Refused):
        reusable_media.check_ancestry(scene, ["page.png"], filming=True)


@pytest.mark.django_db
def test_drawing_from_the_products_own_page_sends_it_with_its_words() -> None:
    job = Job.objects.create(product=Product.objects.create())
    words = library.FrameWords(
        blocks=[library.WordBlock(left=0, top=0, right=50, bottom=20, on_product=False)]
    )
    job.product.library.create(
        number=1,
        file="page.png",
        source=library.PagePhoto(photo=1).model_dump(),
        kind="content",
        side="none",
        alone="no",
        colour="none",
        label="A page.",
        words=words.model_dump(mode="json"),
        on_screen="yes",
        on_screen_note=on_screen_check.OWN_SCREEN_OR_PAGE,
    )
    [page] = library.library_of(job)
    scene = job.scenes.create(number=1)
    # Starting a scene from it neither erases them nor asks the Producer to.
    assert frame_words.ready(job, page, None) == ("page.png", "")
    assert _captionless_file(scene, page) == "page.png"
    assert _captionless_file(scene, page, saved_only=True) == "page.png"
