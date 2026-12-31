"""What the page panel does with a pasted link, and with a paste that arrives once the page is
already read. Called directly, with no producer around it."""

from typing import Any

import pytest

from adforge import file_store
from agents import page_panel, producer_page
from agents.loop import Failed
from agents.models import SystemNote, ToolCall
from chat import messages
from chat.api import ATTACH_A_PHOTO, _refuse_paste
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel
from jobs import page
from jobs.models import Job, Product

from .conftest import READABLE, photo

pytestmark = pytest.mark.django_db

LINK = "https://shop.example/products/perch-rod"
UNREADABLE = {"decision": "unreadable", "reason": "The text is only a link."}


@pytest.fixture
def job() -> Job:
    """An ad whose page couldn't be read from its first link, asked for as 20 seconds."""
    session = Session.objects.create()
    return Job.start(session, product_url="https://social.example/t/1", target_seconds=20)


def pasted(job: Job, text: str, *photos: bytes) -> Message:
    assert job.session is not None
    files = [
        messages.AttachedFile(Attachment.Kind.PICTURE, file_store.save(f"{number}.png", content))
        for number, content in enumerate(photos)
    ]
    return messages.add(
        job.session, role=Message.Role.USER, text=text, carrying=files, pasted_page=True
    )


def take(message: Message) -> Message:
    """The notice answering `message` once the panel's code has looked at it."""
    page_panel.take_pastes(message.session)
    message.refresh_from_db()
    assert message.pasted_page_result
    return message.session.messages.filter(role=Message.Role.NOTICE).order_by("seq").reverse()[0]


def links_read(job: Job) -> list[Any]:
    calls = ToolCall.objects.filter(session=job.session, tool="read_page")
    return [call.arguments for call in calls]


@pytest.mark.parametrize("text", [LINK, f"  {LINK}\n{LINK}.\n"])
def test_a_link_alone_is_read_without_a_page_check_and_keeps_the_ads_length(
    job: Job, fake_model: FakeModel, text: str
) -> None:
    notice = take(pasted(job, text))

    assert links_read(job) == [{"link": LINK, "target_seconds": 20}]
    assert notice.text == "Got it: I'm reading the page from your link."


def test_a_link_alone_needs_no_photo_and_a_page_does(job: Job) -> None:
    assert job.session is not None
    messages.add(job.session, role=Message.Role.NOTICE, text="", wants_pasted_page=True)

    assert _refuse_paste(job.session, [], LINK) is None
    assert _refuse_paste(job.session, [], f"My perch rod {LINK}") == ATTACH_A_PHOTO


def test_the_read_keeps_the_first_ads_length_when_there_are_several(
    job: Job, fake_model: FakeModel
) -> None:
    assert job.session is not None
    Job.start(job.session, target_seconds=10)

    take(pasted(job, LINK))

    assert links_read(job) == [{"link": LINK, "target_seconds": 20}]


def test_photos_outlive_a_link_that_cant_be_read_and_the_same_ones_are_kept_once(
    job: Job, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cant_read(*_: Any, **__: Any) -> None:
        raise page.PageUnreadable("the shop answered 404")

    monkeypatch.setattr(producer_page, "read_and_check_page", cant_read)
    message = pasted(job, LINK, photo(1), photo(2))
    take(message)
    read = ToolCall.objects.get(tool="read_page")
    with pytest.raises(Failed):
        producer_page.ReadPage(**read.arguments).run(read)

    assert job.product.photos.count() == 2
    assert messages.page_panel_wanted(message.session)

    notice = take(pasted(job, f"{LINK}-2", photo(1), photo(2)))

    assert notice.text.endswith("using these 2 photos as product photos.")
    assert job.product.photos.count() == 2


def test_a_late_paste_stopped_while_its_photos_are_labelled_is_taken_again(
    job: Job, fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    Product.objects.update(page_html_key="jobs/kept/page.html")
    message = pasted(job, LINK, photo(1), photo(2))

    def stopped(_: Job) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as stopping, pytest.raises(KeyboardInterrupt):
        stopping.setattr(page_panel, "add_kept_photos", stopped)
        page_panel.take_pastes(message.session)

    assert take(message).text == "Your page is read. I kept your 2 photos."
    assert job.product.photos.count() == job.product.library.count() == 2


def test_words_around_one_link_are_checked_first_and_then_the_link_is_read(
    job: Job, fake_model: FakeModel
) -> None:
    fake_model.respond("check_page", UNREADABLE)

    notice = take(pasted(job, f"Here is my product {LINK}", photo(1)))

    assert links_read(job) == [{"link": LINK, "target_seconds": 20}]
    assert notice.text == (
        "Got it: I'm reading the page from your link and using this photo as a product photo."
    )
    assert job.product.photos.count() == 1


def test_an_unusable_paste_with_several_links_is_refused(job: Job, fake_model: FakeModel) -> None:
    fake_model.respond("check_page", UNREADABLE)

    notice = take(pasted(job, f"{LINK} {LINK}-2", photo(1)))

    assert notice.text == "I can't use the page you pasted. The text is only a link."
    assert (links_read(job), job.product.photos.count()) == ([], 0)


def test_a_real_page_with_a_link_in_it_stays_the_page(job: Job, fake_model: FakeModel) -> None:
    fake_model.respond("check_page", READABLE)
    text = f"Chicken perch rod. Fits any coop.\nSee also {LINK}"

    take(pasted(job, text, photo(1)))

    assert links_read(job) == []
    assert Product.objects.get().page_text_full == text


@pytest.mark.parametrize(
    ("photos", "says"),
    [
        ((photo(1), photo(2)), "Your page is read. I kept your 2 photos."),
        ((photo(1),), "Your page is read. I kept your photo."),
        ((), producer_page.PANEL_NOT_NEEDED),
    ],
)
def test_a_paste_after_the_page_was_read_keeps_its_photos_and_closes_the_panel(
    job: Job, fake_model: FakeModel, photos: tuple[bytes, ...], says: str
) -> None:
    Product.objects.update(page_html_key="jobs/kept/page.html")

    notice = take(pasted(job, LINK, *photos))

    assert (notice.text, notice.level) == (says, "info")
    assert notice.wants_pasted_page is False
    assert links_read(job) == []
    assert job.product.photos.count() == job.product.library.count() == len(photos)
    assert SystemNote.objects.filter(session=job.session).count() == bool(photos)
