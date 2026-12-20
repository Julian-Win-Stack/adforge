"""The producer reads the page and sees the product photos itself (#769, ADR 0016): once a
page is read, the producer's own conversation holds the page's text and its product photos
as real pictures, labelled by library number. Driven through the chat, the producer's model
faked at the gateway and the shop served from a local web server."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents import playbooks
from agents.loop import SHOWN_EARLIER
from agents.models import ToolCall
from agents.page_for_producer import page_view
from agents.producer_history import CUSTOMER_VIDEO_WORDS_HEADING
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter
from jobs.library import (
    CustomerPhoto,
    Made,
    Moment,
    PictureLabel,
    VideoWatch,
    add_to_library,
    keep_watch,
    library_of,
)
from jobs.library_items import library_line
from jobs.library_sheets import CUSTOMER_SHEET
from jobs.models import Job, LibraryItem, ProductVideo
from jobs.real_pictures import CUSTOMER_HEADING

from .conftest import (
    PRODUCT_PAGE,
    READABLE,
    ScriptedProducer,
    given_to_the_producer,
    handoffs,
    photo,
    producer_turns,
    recorded,
    told_text,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def given_tool(tool: str) -> list[dict[str, Any]]:
    """Each call of `tool` as the producer's latest turn was given it, oldest first."""
    return [each for each in given_to_the_producer(producer_turns()) if each.get("tool") == tool]


def shown(answer: dict[str, Any]) -> list[tuple[str, str]]:
    """The pictures a tool's answer gave, as (label, file)."""
    return [(picture["label"], picture["key"]) for picture in answer.get("pictures", [])]


def sheet_labels(answer: dict[str, Any]) -> list[str]:
    return [label for label, _ in shown(answer)]


def developer_told(api: APIClient, session_id: str, about: str) -> list[str]:
    return [text for _, text in recorded(api, session_id) if about in text]


@pytest.fixture
def read(producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str) -> None:
    """The mug's page read from its link: 2 product photos."""
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make an ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        "I read your mug's page.",
    )


def test_after_the_link_is_read_the_producer_holds_the_page_text_and_its_photos(
    read: None, api: APIClient, session_id: str
) -> None:
    (answer,) = given_tool("read_page")
    # The page's own words and its price, in the tool's answer, not only a photo count.
    assert "Hand-thrown, holds 350 ml, dishwasher safe." in answer["result"]
    assert "24.00" in answer["result"]
    # Each photo's library line, so it can be named by number, and the photo itself.
    for item in library_of(Job.objects.get()):
        assert library_line(item, show_photo_side=True) in answer["result"]
    assert sheet_labels(answer) == ["Library pictures 1 to 2 (each numbered and labelled under it)"]
    assert developer_told(api, session_id, "producer") == []


@pytest.mark.parametrize("branded", [True, False])
def test_old_hidden_sale_dates_are_left_out_when_the_producer_sees_the_page_again(
    read: None, producer: ScriptedProducer, branded: bool
) -> None:
    product = Job.objects.get().product
    product.page_text = "Sale ends this Friday.\n" + product.page_text
    product.selling_facts["sale_ends"] = ["2027-01-03"]
    product.save(update_fields=["page_text", "selling_facts"])
    producer.told(
        "Show the library",
        ("see", {"what": "library", "scene": None, "number": None, "ad": None}),
        "Here are the pictures.",
    )
    for earlier in ToolCall.objects.filter(tool__in=["read_page", "see"]):
        before_branding, _, after_branding = earlier.result.partition("\nShop logo:\n")
        suffix = (
            "\nShop logo:\n" + after_branding
            if branded
            else f"\n{CUSTOMER_VIDEO_WORDS_HEADING}\nVideo 2: It fits."
            "\nReviews (buyers' words, separate from the shop's claims):\nFits my shelf."
        )
        earlier.result = before_branding + "\nSale price ends:\n2027-01-03" + suffix
        earlier.save(update_fields=["result"])
    earlier_library = ToolCall.objects.get(tool="see")

    producer.told(
        "When does the sale end?",
        ("see_page", {}),
        ("read_earlier_call", {"call_id": earlier_library.call_id}),
        "The shop page says it ends this Friday.",
    )

    for tool in ("read_page", "see", "see_page", "read_earlier_call"):
        (answer,) = given_tool(tool)
        assert "Sale price ends" not in answer["result"]
        assert "2027-01-03" not in answer["result"]
    (current_page,) = given_tool("see_page")
    assert "Sale ends this Friday." in current_page["result"]
    if not branded:
        (previous_library,) = given_tool("read_earlier_call")
        assert "Video 2: It fits." in previous_library["result"]
        assert "Fits my shelf." in previous_library["result"]


def test_what_the_shop_says_in_its_videos_is_part_of_the_page(
    read: None, producer: ScriptedProducer
) -> None:
    job = Job.objects.get()
    watched = ProductVideo.objects.create(
        product=job.product,
        position=1,
        kind="file",
        transcript="Every mug is thrown by hand in Leeds.",
    )
    keep_watch(
        watched,
        VideoWatch(
            moments=[
                Moment(
                    number=1,
                    start=1.5,
                    end=3.5,
                    happens="The potter turns the mug.",
                    on_screen="A cream handle.",
                ),
            ],
            look_frames=[],
            colour="cream",
            transcript=watched.transcript,
        ),
    )
    ProductVideo.objects.create(
        product=job.product, position=2, kind="file", transcript="music only"
    )
    ProductVideo.objects.create(
        product=job.product,
        position=3,
        kind="video",
        place=ProductVideo.Place.CUSTOMER,
        transcript="It fits on my small shelf.",
    )

    producer.told("Show me", ("see_page", {}), "Here it is.")

    (answer,) = given_tool("see_page")
    assert (
        "What the shop says in its product videos:\n"
        "Video 1: Every mug is thrown by hand in Leeds.\n"
        f"{CUSTOMER_VIDEO_WORDS_HEADING}\n"
        "Video 3: It fits on my small shelf."
    ) in answer["result"]
    moment = "Video 1, moment 1, 1.5-3.5 s: The potter turns the mug. On screen: A cream handle."
    assert moment in answer["result"]
    assert "music only" not in answer["result"]


def test_a_photo_that_cannot_be_loaded_is_left_out_with_a_developer_notice(
    read: None, api: APIClient, session_id: str
) -> None:
    # Photo 1's file is spoiled on disk. Read straight from the view: once a photo is in an
    # earlier answer, every later turn sends it, so only a photo broken from the start is
    # ever left out of the producer's conversation.
    job = Job.objects.get()
    spoiled = library_of(job)[0]
    Path(default_storage.path(spoiled.file)).write_bytes(b"not a picture")
    (first_sheet,) = shown(given_tool("read_page")[0])
    default_storage.delete(first_sheet[1])

    words, pictures = page_view(job)

    assert [picture.label for picture in pictures] == [
        "Library picture 2 (numbered and labelled under it)"
    ]
    assert library_line(spoiled, show_photo_side=True) not in words
    (told,) = developer_told(api, session_id, "couldn't be shown to the producer")
    assert told.startswith("Library item 1 couldn't be shown to the producer")


def test_a_partially_written_sheet_is_drawn_again(read: None) -> None:
    ((_, key),) = shown(given_tool("read_page")[0])
    Path(default_storage.path(key)).write_bytes(b"partial sheet")

    _, sheets = page_view(Job.objects.get())

    assert [sheet.key for sheet in sheets] == [key]
    assert file_store.whole_picture(file_store.read(key))


def test_photos_the_shop_owner_adds_are_shown_with_the_newest_page(
    read: None, producer: ScriptedProducer
) -> None:
    producer.told(
        "Use this one too",
        ("use_photos", {"photos": [{"photo": 1, "shows": "the product"}]}),
        "Added.",
        photos=[("mine.png", photo(7))],
    )

    (added,) = given_tool("use_photos")
    assert "Hand-thrown, holds 350 ml, dishwasher safe." in added["result"]
    assert sheet_labels(added) == ["Library pictures 1 to 3 (each numbered and labelled under it)"]


def test_the_whole_page_library_is_shown_on_numbered_sheets_and_can_be_refreshed(
    producer: ScriptedProducer, fake_model: FakeModel, httpserver: HTTPServer
) -> None:
    link = httpserver.url_for("/products/mug")
    urls = [f"/cdn/mug-{n}.png" for n in range(1, 21)]
    page = PRODUCT_PAGE.format(side=urls[-1]).replace(
        f'"/cdn/mug-front.png", "{urls[-1]}"', ", ".join(f'"{url}"' for url in urls)
    )
    httpserver.expect_request("/products/mug").respond_with_data(page, content_type="text/html")
    for number, url in enumerate(urls, 1):
        httpserver.expect_request(url).respond_with_data(photo(number), content_type="image/png")
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make an ad for {link}",
        ("read_page", {"link": link, "target_seconds": None}),
        "I read your mug's page.",
    )

    (first,) = given_tool("read_page")
    assert sheet_labels(first) == [
        "Library pictures 1 to 4 (each numbered and labelled under it)",
        "Library pictures 5 to 8 (each numbered and labelled under it)",
        "Library pictures 9 to 12 (each numbered and labelled under it)",
        "Library pictures 13 to 16 (each numbered and labelled under it)",
        "Library pictures 17 to 20 (each numbered and labelled under it)",
    ]
    job = Job.objects.get()
    for item in library_of(job):
        assert library_line(item, show_photo_side=True) in first["result"]

    turns_before = producer_turns()
    add_to_library(
        job,
        file_store.save(f"jobs/{job.pk}/drawn.png", photo(21)),
        PictureLabel(kind="side", side="front", alone="yes", label="A new mug view.", colour="red"),
        Made(references=[]),
    )
    for number in (22, 23):
        add_to_library(
            job,
            file_store.save(f"jobs/{job.pk}/review-{number}.png", photo(number)),
            PictureLabel(
                kind="side", side="front", alone="yes", label="A buyer's mug.", colour="red"
            ),
            CustomerPhoto(photo=number),
        )
    assert producer_turns() == turns_before
    producer.told("Show the library again", ("see_page", {}), "Here it is.")

    (first_after_refresh,) = given_tool("read_page")
    (refreshed,) = given_tool("see_page")
    assert sheet_labels(refreshed) == ["Library picture 21 (numbered and labelled under it)"]
    assert "21. A new mug view." in refreshed["result"]
    assert first_after_refresh == first
    assert all(f"{label} {SHOWN_EARLIER}" in refreshed["result"] for label, _ in shown(first))

    (customer_note,) = _customer_photo_notes()
    assert customer_note["text"].count("A buyer's mug.") == 2
    assert sheet_labels(customer_note) == [CUSTOMER_SHEET.format(numbers="22 to 23")]

    producer.told("What stood out?", "The different views of the mug.")
    assert shown(given_tool("read_page")[0]) == shown(first)
    assert shown(given_tool("see_page")[0]) == shown(refreshed)
    assert _customer_photo_notes() == [customer_note]


def _customer_photo_notes() -> list[dict[str, Any]]:
    return [
        item
        for item in given_to_the_producer(producer_turns())
        if item.get("kind") == "step_finished" and CUSTOMER_HEADING in item.get("text", "")
    ]


def test_a_large_library_still_uses_picture_pages(read: None, producer: ScriptedProducer) -> None:
    (page_at_start,) = given_tool("read_page")
    job = Job.objects.get()
    file = file_store.save(f"jobs/{job.pk}/drawn.png", photo(21, 16, 20))
    LibraryItem.objects.bulk_create(
        LibraryItem(
            product=job.product,
            number=number,
            file=file,
            kind="side",
            side="front",
            alone="yes",
            label=f"Mug view {number}.",
            colour="red",
            source=Made(references=[]).model_dump(),
        )
        for number in range(3, 113)
    )
    producer.told("Show the library", ("see_page", {}), "Here is the first part.")

    (first,) = given_tool("see_page")
    assert len(shown(first)) == 25
    assert "Call see_page with from_library_number 101" in first["result"]

    producer.told(
        "Show the newer pictures",
        ("see", {"what": "library", "scene": None, "number": 97}),
        "Here is the rest, with the last sheet from the first view for context.",
    )
    producer.told("Do you have the pictures?", "I have the latest views.")
    producer.told("And the new one?", "I can see the newest mug view.")

    (read_page,) = given_tool("read_page")
    assert read_page == page_at_start
    (earlier,) = given_tool("see_page")
    (latest,) = given_tool("see")
    assert earlier == first
    last_label, _ = shown(first)[-1]
    assert f"{last_label} {SHOWN_EARLIER}" in latest["result"]
    assert len(shown(latest)) == 3
    assert "112. Mug view 112." in latest["result"]
    assert len({key for _, key in shown(earlier) + shown(latest)}) == 28


def test_a_page_pasted_in_the_panel_is_shown_to_the_producer_when_it_looks(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    session_id: str,
    unreadable_page: str,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond("produce", turn(calls=[("see_page", {})]), turn(says="Got your page."))
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "text": "Stoneware Mug\nHand-thrown in our studio from speckled stoneware.",
            "photos": [SimpleUploadedFile("front.png", photo(1), content_type="image/png")],
            "pasted_page": "true",
        },
        format="multipart",
    )
    assert sent.status_code == 201, sent.json()

    # The note of the paste points the producer at the page's view, and with one photo it is
    # told to look before it plans.
    note = str(given_to_the_producer(producer_turns() - 1))
    assert "Call see_page to read the page and see its photos." in note
    assert "Call see_page, then plan" in note
    (seen,) = given_tool("see_page")
    assert "Hand-thrown in our studio from speckled stoneware." in seen["result"]
    assert sheet_labels(seen) == ["Library picture 1 (numbered and labelled under it)"]
    before, after = handoffs("produce")[-2:]
    advice = playbooks.read("planning")
    assert advice not in str(before["conversation"])
    assert seen["result"].count(advice) == 1
    assert told_text(after).count(advice) == 1


def test_see_page_fits_a_library_start_before_one(
    read: None, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    producer.told(
        "Show the page and the first library photos.",
        ("see_page", {"from_library_number": 0}),
        "Here they are.",
    )
    call = ToolCall.objects.get(tool="see_page")
    assert call.answer == "made"
    assert "Code changed: the library starts at 1." in call.result
    assert any("Library pictures 1" in picture["label"] for picture in call.pictures)
    offered = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    product_fields = offered["correct_product_card"].arguments.model_fields
    part_fields = offered["correct_owner_part"].arguments.model_fields
    assert "A name or brand fits in 200 characters, a real size in 300." in (
        product_fields["value"].description or ""
    )
    assert "Only a scene that holds an owner part (set_owner_part)" in (
        part_fields["scene"].description or ""
    )
    assert "Wait until the scene's clip finishes before correcting it." in " ".join(
        offered["correct_owner_part"].description.split()
    )
    assert "scene note goes in that scene's picks, or this tool says why not" in " ".join(
        offered["cant_use_owner_files"].description.split()
    )


def test_see_page_before_any_page_is_read_is_refused(producer: ScriptedProducer) -> None:
    producer.told("Hi", ("see_page", {}), "Send me your product link.")

    (seen,) = ToolCall.objects.filter(tool="see_page")
    assert seen.answer == "cant"
    assert seen.pictures == []


def test_a_turn_the_filter_stops_is_taken_again_with_the_same_photos(
    read: None, producer: ScriptedProducer, api: APIClient, session_id: str, settings: Any
) -> None:
    settings.PRODUCER_MOST_NUDGES = 0
    settings.PRODUCER_FILTER_RETRY_SECONDS = [0, 0]

    producer.told("Carry on", BlockedBySafetyFilter("content_policy_violation"), "Carrying on.")

    assert producer.said()[-1] == "Carrying on."
    refused, retried_attempt = [
        request for request in producer.fake_model.turns_taken if request.purpose == "produce"
    ][-2:]
    assert refused.handoff.conversation == retried_attempt.handoff.conversation
    assert refused.images == retried_attempt.images and retried_attempt.images
    assert recorded(api, session_id, kind="producer_retried")
    assert not recorded(api, session_id, kind="left_out_by_the_filter")

    (retried,) = given_tool("read_page")
    assert sheet_labels(retried) == [
        "Library pictures 1 to 2 (each numbered and labelled under it)"
    ]


@pytest.fixture
def unreadable_page(
    fake_model: FakeModel, firecrawl: Any, shampoo_page_url: str, say: Callable[..., None]
) -> str:
    """A chat whose product page couldn't be read: the shop answered 404."""
    firecrawl.page_read["data"]["metadata"]["statusCode"] = 404
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": shampoo_page_url, "target_seconds": None})]),
        turn(says="Paste the page below."),
    )
    say(f"Make an ad for {shampoo_page_url}")
    return shampoo_page_url
