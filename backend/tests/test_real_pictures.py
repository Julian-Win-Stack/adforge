"""The Producer's list of real pictures for the ad's chosen product option."""

import pytest
import pytest_django

from adforge import file_store
from gateway.fake import FakeModel
from jobs.library import CustomerPhoto, Made, OwnerPhoto, PagePhoto, Source
from jobs.library_items import PICTURE_SIDE, came_from, not_for_on_screen_use
from jobs.library_sheets import CUSTOMER_SHEET
from jobs.models import Job, LibraryItem, Product
from jobs.on_screen_check import OWN_SCREEN_OR_PAGE
from jobs.real_pictures import CUSTOMER_HEADING, CUSTOMER_ORIGIN_LINE, CUSTOMER_PHOTO_FACT

from .conftest import MUG_FRONT, picture

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_model")]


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
    side: str = "front",
    label: str | None = None,
) -> LibraryItem:
    return job.product.library.create(
        number=number,
        file=file,
        source=(source or PagePhoto(photo=number)).model_dump(),
        kind=kind,
        side=side,
        colour="green",
        alone=alone,
        option=option,
        label=label or f"Photo {number}.",
    )


def test_a_how_to_or_chart_that_passed_as_the_products_own_page_is_listed_to_show_as_it_is(
    job: Job,
) -> None:
    from jobs.real_pictures import (
        AS_IT_IS_HEADING,
        _as_it_is_line,
        _line,
        list_for,
        real_pictures,
        shown_only,
    )

    _keep(job, 1)
    for number, kind, on_screen, note in (
        (2, "how-to", "yes", f"Clear. {OWN_SCREEN_OR_PAGE}"),
        (3, "chart", "yes", f"Clear. {OWN_SCREEN_OR_PAGE}"),
        (4, "chart", "no", "A size chart."),
        (5, "chart", "yes", "A clean line-up of the products."),
        (6, "how-to", "yes", "Clean photos of hands tying the scarf."),
    ):
        _keep(job, number, kind=kind)
        job.product.library.filter(number=number).update(on_screen=on_screen, on_screen_note=note)

    # The drawing sources stay without them.
    assert [item.number for item in real_pictures(job)] == [1]
    how_to, chart = list_for(job).split(AS_IT_IS_HEADING)[1].strip().splitlines()
    listed = {item.number: item for item in shown_only(job)}
    assert how_to.startswith("2. ") and how_to.endswith(_as_it_is_line(listed[2]))
    assert chart.startswith("3. ") and chart.endswith(_as_it_is_line(listed[3]))
    # A how-to is only cropped, so its line offers no extending.
    assert _as_it_is_line(listed[2]) != _as_it_is_line(listed[3])

    # A page photo of any other kind stays among the real pictures and says the same.
    assert _as_it_is_line(listed[3]) not in _line(job, real_pictures(job)[0])
    job.product.library.filter(number=1).update(on_screen="yes", on_screen_note=OWN_SCREEN_OR_PAGE)
    assert _as_it_is_line(listed[3]) in _line(job, real_pictures(job)[0])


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


def test_a_list_line_gives_detail_and_origin_when_known(job: Job, fake_model: FakeModel) -> None:
    from jobs.real_pictures import (
        IN_USE,
        LIST_HEADING,
        PRODUCT_ALONE,
        REAL_PIXEL_WIDTH,
        UNDER_DETAIL_LINE,
        list_for,
    )

    full = file_store.save("full.png", MUG_FRONT)
    small = file_store.save("small.png", picture(399, 300, (100, 100, 100)))
    bad = file_store.save("unreadable.png", b"an unreadable image")
    page_source = PagePhoto(photo=5)
    owner_source = OwnerPhoto(original=small)
    _keep(job, 1, file=full, alone="no", source=page_source, side="back")
    _keep(job, 2, file=small, source=owner_source, side="none")
    _keep(job, 3, file=bad, side="")

    heading, in_use, alone, unmeasured, _fact = list_for(job).splitlines()
    assert heading == LIST_HEADING
    assert in_use.startswith(
        f"1. {IN_USE}. Photo 1. {PICTURE_SIDE.format(side='back')} Colour green."
    )
    assert came_from(page_source) in in_use
    assert f"400 {REAL_PIXEL_WIDTH}" in in_use
    assert alone.startswith(f"2. {PRODUCT_ALONE}. Photo 2. Colour green.")
    assert came_from(owner_source) in alone
    assert UNDER_DETAIL_LINE.format(minimum=400) in alone
    assert unmeasured.startswith(f"3. {PRODUCT_ALONE}. Photo 3. Colour green.")
    assert came_from(PagePhoto(photo=3)) in unmeasured
    assert REAL_PIXEL_WIDTH not in unmeasured
    assert UNDER_DETAIL_LINE.format(minimum=400) not in unmeasured


def test_the_list_gives_at_most_40_pictures(job: Job, fake_model: FakeModel) -> None:
    from jobs.real_pictures import MORE_PICTURES, PRODUCT_ALONE, list_for

    file = file_store.save("test.png", MUG_FRONT)
    for number in range(1, 42):
        _keep(job, number, file=file)

    lines = list_for(job).splitlines()
    assert len(lines) == 43
    assert lines[40].startswith(f"40. {PRODUCT_ALONE}.")
    assert lines[-2] == MORE_PICTURES.format(count=1)


def test_the_list_puts_usable_customer_photos_after_the_shop_photos(
    job: Job, fake_model: FakeModel
) -> None:
    from jobs.real_pictures import plan_list

    file = file_store.save("test.png", MUG_FRONT)
    _keep(job, 1, file=file)
    before, _ = plan_list(job)
    for number, option in ((2, "Green"), (3, ""), (4, "Blue")):
        row = _keep(job, number, file=file, source=CustomerPhoto(photo=number), option=option)
        row.on_screen = "no"
        row.on_screen_note = "a customer's photo"
        row.save(update_fields=["on_screen", "on_screen_note"])

    after, shows_shop_person = plan_list(job)
    previous = before.splitlines()
    lines = after.splitlines()
    assert lines[:2] == previous[:2]
    assert lines[2] == previous[2]
    heading, fact, first, second = lines[3:7]
    assert heading == CUSTOMER_HEADING
    assert fact == CUSTOMER_PHOTO_FACT
    assert first.startswith("2. Product alone. Photo 2. Side front. Colour green.")
    assert second.startswith("3. Product alone. Photo 3.")
    assert all(line.endswith(CUSTOMER_ORIGIN_LINE) for line in (first, second))
    assert "Photo 4" not in after
    assert not shows_shop_person
    assert fake_model.asked == []


def test_customer_photos_take_only_the_space_left_by_shop_photos(job: Job) -> None:
    from jobs.real_pictures import MORE_PICTURES, plan_list

    for number in range(1, 45):
        source = CustomerPhoto(photo=number) if number >= 40 else PagePhoto(photo=number)
        _keep(job, number, source=source)

    text, _ = plan_list(job)
    lines = text.splitlines()
    assert lines[39].startswith("39. ")
    assert any(line.startswith("40. ") for line in lines)
    assert MORE_PICTURES.format(count=4) in lines
    assert not any(line.startswith("41. ") for line in lines)


def test_the_first_page_giving_includes_the_customer_sheet_once(
    job: Job, settings: pytest_django.Settings
) -> None:
    from agents.models import SystemNote
    from agents.page_for_producer import PAGE_HEADING, give_customer_photos
    from chat.models import Session
    from gateway.types import ToolUse
    from jobs.models import PageCustomerPhotoRun

    session = Session.objects.create()
    job.session = session
    job.save(update_fields=["session"])
    job.product.session = session
    job.product.page_html_key = "accepted-page.html"
    job.product.save(update_fields=["session", "page_html_key"])
    scan = PageCustomerPhotoRun.objects.create(
        job=job, product=job.product, page_key=job.product.page_html_key
    )
    file = file_store.save("customer.png", MUG_FRONT)
    _keep(job, 1, file=file, source=CustomerPhoto(photo=1), option="Green")
    _keep(job, 2, file=file, source=CustomerPhoto(photo=2), option="Blue")
    page = ToolUse(call_id="page", tool="read_page", arguments={}, result=PAGE_HEADING)

    assert not give_customer_photos(session, [page])
    scan.status = PageCustomerPhotoRun.Status.DONE
    scan.save(update_fields=["status"])
    assert give_customer_photos(session, [page])
    note = session.system_notes.get(kind=SystemNote.Kind.CUSTOMER_PHOTOS)
    assert "Photo 1." in note.text
    assert "Photo 2." not in note.text
    assert [image["label"] for image in note.pictures] == [CUSTOMER_SHEET.format(numbers="1")]
    assert not give_customer_photos(session, [page])

    from agents.plan_card import _plan_guidance
    from jobs.real_pictures import plan_list

    guidance = _plan_guidance(job, [])
    assert CUSTOMER_HEADING in guidance
    assert CUSTOMER_PHOTO_FACT not in guidance

    # A copy of the same numbered file keeps its identity even if the DB row changes.
    job.product.library.get(number=1).delete()
    row = _keep(job, 1, file=file, source=CustomerPhoto(photo=1), option="Green")
    assert not give_customer_photos(session, [page])
    row.file = file_store.save("replacement.png", MUG_FRONT)
    row.save(update_fields=["file"])
    settings.CUSTOMER_PHOTOS = False
    assert not give_customer_photos(session, [page])
    assert not plan_list(job)[0]
    settings.CUSTOMER_PHOTOS = True
    assert give_customer_photos(session, [page])
    latest = session.system_notes.filter(kind=SystemNote.Kind.CUSTOMER_PHOTOS).last()
    assert latest is not None
    assert latest.fact == {"photos": [[1, row.file]]}
    assert CUSTOMER_PHOTO_FACT not in latest.text


@pytest.mark.django_db(transaction=True)
def test_sync_preparation_skips_customer_photos(job: Job, fake_model: FakeModel) -> None:
    from agents.plan_card import prepare_for_answer
    from chat.models import Session
    from jobs import product_edges

    session = Session.objects.create()
    job.session = session
    job.save(update_fields=["session"])
    file = file_store.save("customer.png", MUG_FRONT)
    _keep(job, 1, file=file, source=CustomerPhoto(photo=1), option="Green")
    prepare_for_answer(session)
    assert not any(request.purpose == product_edges.PURPOSE for request in fake_model.asked)


def test_a_multiline_label_keeps_one_line_per_picture(job: Job, fake_model: FakeModel) -> None:
    from jobs.real_pictures import list_for

    file = file_store.save("multi-line.png", MUG_FRONT)
    _keep(job, 1, file=file, label="A mug.\r\n\n Its handle is on the left.")
    _keep(job, 2, file=file)

    _, first, second, _fact = list_for(job).splitlines()
    assert "A mug. Its handle is on the left." in first
    assert second.startswith("2. ")


def test_the_list_reports_the_screen_check_reason_on_the_failed_pictures_line(
    job: Job, fake_model: FakeModel
) -> None:
    from jobs.real_pictures import list_for

    file = file_store.save("test.png", MUG_FRONT)
    reason = "A snapshot\r\nin dim light"
    failed = _keep(job, 1, file=file)
    failed.on_screen = "no"
    failed.on_screen_note = reason
    failed.save(update_fields=["on_screen", "on_screen_note"])
    _keep(job, 2, file=file)

    _, first, second, _fact = list_for(job).splitlines()
    assert not_for_on_screen_use(failed.on_screen, reason) + "." in first
    assert "A snapshot in dim light." in first
    assert "A snapshot" not in second


def test_draw_around_colour_note_only_describes_a_different_colour(
    job: Job, fake_model: FakeModel
) -> None:
    from jobs.product_edges import LIST_FACT
    from jobs.real_pictures import list_for

    job.product_colour = "green"
    file = file_store.save("test.png", MUG_FRONT)
    _keep(job, 1, file=file)
    other_colour = _keep(job, 2, file=file)
    other_colour.colour = "blue"
    other_colour.on_screen = "no"
    other_colour.on_screen_note = "A snapshot in dim light"
    other_colour.save(update_fields=["colour", "on_screen", "on_screen_note"])

    _, ad_colour, other, edge_fact = list_for(job).splitlines()

    assert edge_fact == LIST_FACT

    assert "draw_around" not in ad_colour
    assert "draw_around" in other
    assert "green" in other
    assert not_for_on_screen_use(other_colour.on_screen, other_colour.on_screen_note) in other


@pytest.mark.parametrize("face", ["face_in_view", "no_one"])
def test_the_real_picture_list_comes_before_the_shot_guidance(job: Job, face: str) -> None:
    from agents import plan_card
    from jobs.picture_rules import (
        LAST_RESORT_FACT,
        ONE_PHOTO_PLAN_FACT,
        PEOPLE_BEFORE_PLAN,
        REAL_PICTURE_FACTS,
        REAL_PICTURE_ORDER,
    )
    from jobs.real_pictures import LIST_HEADING, list_for

    _keep(job, 1, file=file_store.save("front.png", MUG_FRONT), label="The front of the mug.")

    guidance = plan_card._plan_guidance(job, [{"face_on_screen": face}])

    lines = guidance.splitlines()
    before_plan, heading, photo = lines[:3]
    assert before_plan == plan_card.BEFORE_PLAN
    assert heading == LIST_HEADING
    assert "The front of the mug." in photo
    expected = [
        before_plan,
        *list_for(job, saved_only=True).splitlines(),
        ONE_PHOTO_PLAN_FACT,
        REAL_PICTURE_ORDER,
        REAL_PICTURE_FACTS,
        LAST_RESORT_FACT,
        plan_card.CLOSEST_PHOTO_SHOT,
        plan_card.PICK_PICTURES_NOTE,
        plan_card.SHOOTING_NOTE,
    ]
    if face == "face_in_view":
        expected.append(PEOPLE_BEFORE_PLAN)
    assert lines == expected


def test_the_list_explains_polish_even_when_the_screen_check_has_no_reason(
    job: Job, fake_model: FakeModel
) -> None:
    from jobs.photo_polish import KEPT_LINE
    from jobs.real_pictures import list_for

    failed = _keep(job, 1, file=file_store.save("test.png", MUG_FRONT))
    failed.on_screen = "no"
    failed.save(update_fields=["on_screen"])

    assert KEPT_LINE in list_for(job).splitlines()[1]


def test_picture_checks_that_cant_be_queued_are_recorded(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kombu.exceptions import OperationalError

    from jobs import notices, tasks

    def refuse(*_: object, **__: object) -> None:
        raise OperationalError("broker down")

    monkeypatch.setattr(tasks.prepare_real_pictures, "apply_async", refuse)

    tasks._queue_real_pictures(str(job.pk))

    job.refresh_from_db()
    assert [warning["kind"] for warning in job.ad_warnings] == [
        notices.REAL_PICTURES_NOT_PREPARED.name
    ]


def test_prepared_checks_cover_every_option_and_every_picture(fake_model: FakeModel) -> None:
    """The owner's answer lists the chosen option's pictures inside its transaction, so
    preparing before the choice must leave nothing for that list to ask."""
    from jobs import product_edges
    from jobs.real_pictures import list_for, prepare

    product = Product.objects.create(product_options=["Green", "Blue"])
    job = Job.objects.create(product=product)
    for number in range(1, 46):
        file = file_store.save(f"photo-{number}.png", MUG_FRONT)
        _keep(job, number, file=file, option="Green" if number > 20 else "Blue")
    fake_model.respond(product_edges.PURPOSE, {"edges_cut": [], "whole_product": True})

    prepare(job)
    asked = len(fake_model.asked)
    job.product_option = "Green"
    job.save(update_fields=["product_option"])
    listed = list_for(job)

    assert "40. " in listed
    assert len(fake_model.asked) == asked
