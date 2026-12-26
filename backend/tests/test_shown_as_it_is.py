"""A picture of a screen or paper product's own screen or pages is shown as it is
(`library.shown_as_it_is`): what the on-screen check is told, and what keeps the picture's own
pixels."""

from typing import Any

import pytest

from agents import hard_list
from agents.loop import Refused
from agents.scene_agent.silent import PhotoFit
from jobs import frame_words, library, on_screen_check
from jobs.models import Job, Product


@pytest.mark.parametrize(
    ("page_words", "answer", "shown"),
    [
        (
            "Sewing patterns to print at home.",
            {"on_screen": "yes", "own_screen_or_page": "yes", "reason": "Clear pattern pages."},
            True,
        ),
        (
            "A linen shirt in six sizes.",
            {"on_screen": "no", "own_screen_or_page": "no", "reason": "A size chart."},
            False,
        ),
        # An answer saved before the question was asked.
        ("A linen shirt in six sizes.", {"on_screen": "yes", "reason": "A clean photo."}, False),
    ],
    ids=["pattern-page", "clothing-size-chart", "saved-before"],
)
@pytest.mark.django_db
def test_a_paper_products_page_is_shown_as_it_is_and_a_clothing_size_chart_is_not(
    monkeypatch: pytest.MonkeyPatch, page_words: str, answer: dict[str, str], shown: bool
) -> None:
    product = Product.objects.create(product_name="It", page_text=page_words)
    job = Job.objects.create(product=product)
    row = product.library.create(
        number=1,
        file="page.png",
        source=library.PagePhoto(photo=1).model_dump(),
        kind="chart",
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
    call = PhotoFit(method=asked, real_product_in_scene=True).as_it_is(page)

    assert (call.method, call.sharpen, call.real_product_in_scene) == (fit, False, False)
    # The page's words are what it shows, so they are not erased as a caption would be.
    assert not frame_words.needs_erase(page, None)
    failed = page.model_copy(update={"on_screen": "no"})
    assert PhotoFit(method=asked).as_it_is(failed).method == asked
    assert frame_words.needs_erase(failed, None)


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
    hard_list.refuse_how_to_photo(job, [1], filming=True)
    with pytest.raises(Refused):
        hard_list.refuse_how_to_photo(job, [1])

    job.product.library.update(on_screen="no")
    with pytest.raises(Refused):
        hard_list.refuse_how_to_photo(job, [1], filming=True)
