"""The Producer's list of real pictures for the ad's chosen product option."""

import pytest

from adforge import file_store
from jobs.library import Made, OwnerPhoto, PagePhoto, Source
from jobs.models import Job, LibraryItem, Product

from .conftest import MUG_FRONT, picture

pytestmark = pytest.mark.django_db


@pytest.fixture
def job() -> Job:
    product = Product.objects.create(product_options=["Green", "Blue"])
    return Job.objects.create(product=product, product_option="Green")


def test_an_empty_library_gives_no_list(job: Job) -> None:
    from jobs.real_pictures import list_for

    assert list_for(job) == ""


def _keep(
    job: Job,
    number: int,
    *,
    file: str = "test.png",
    source: Source | None = None,
    kind: str = "side",
    alone: str = "yes",
    option: str = "",
) -> LibraryItem:
    return job.product.library.create(
        number=number,
        file=file,
        source=(source or PagePhoto(photo=number)).model_dump(),
        kind=kind,
        side="front",
        colour="green",
        alone=alone,
        option=option,
        label=f"Photo {number}.",
    )


def test_only_usable_real_pictures_are_listed_in_use_first(job: Job) -> None:
    from jobs.real_pictures import real_pictures

    _keep(job, 8, alone="no", option="Green")
    _keep(job, 1)
    _keep(job, 2, option="Blue", alone="no")
    _keep(job, 3, kind="chart")
    _keep(job, 4, kind="how-to")
    _keep(job, 5, source=Made(references=[1]))
    _keep(job, 6, source=OwnerPhoto(original="owner.png"))
    _keep(job, 7, alone="no")

    assert [item.number for item in real_pictures(job)] == [7, 8, 1]


def test_a_list_line_gives_detail_and_origin_when_known(job: Job) -> None:
    from jobs.real_pictures import LIST_HEADING, list_for

    full = file_store.save("full.png", MUG_FRONT)
    small = file_store.save("small.png", picture(399, 300, (100, 100, 100)))
    bad = file_store.save("unreadable.png", b"an unreadable image")
    _keep(job, 1, file=full, alone="no", source=PagePhoto(photo=5))
    _keep(job, 2, file=small, source=OwnerPhoto(original=small))
    _keep(job, 3, file=bad)

    assert list_for(job).splitlines() == [
        LIST_HEADING,
        "1. In use. Photo 1. Colour green. 400 real pixels across. From the page, product photo 5.",
        "2. Product alone. Photo 2. Colour green. Under the 400 pixel detail line: "
        "it can start a drawing, it can't be kept as the shot. From the shop owner's photo "
        "small.png.",
        "3. Product alone. Photo 3. Colour green. From the page, product photo 3.",
    ]


def test_the_list_gives_at_most_40_pictures(job: Job) -> None:
    from jobs.real_pictures import list_for

    file = file_store.save("test.png", MUG_FRONT)
    for number in range(1, 42):
        _keep(job, number, file=file)

    lines = list_for(job).splitlines()
    assert len(lines) == 42
    assert lines[40].startswith("40. Product alone.")
    assert lines[-1] == "and 1 more in the library"
