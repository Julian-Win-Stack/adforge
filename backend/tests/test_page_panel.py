"""The page panel: when the product page can't be read, the shop owner pastes its text and
attaches its photos, and code keeps them as the page before any model sees the paste.
Driven through the chat, with the producer's model faked at the gateway and the shop and
Firecrawl served from a local server."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from adforge.retry import OutsideServiceDown
from agents import page_panel
from agents.models import SystemNote
from chat import messages as chat_messages
from chat.api import (
    ATTACH_A_PHOTO,
    MAX_PASTED_PAGE_CHARACTERS,
    MAX_TEXT_CHARACTERS,
    PAGE_PANEL_NOT_WANTED,
    PASTE_BEING_CHECKED,
    PASTE_THE_PAGE,
    PASTE_TOO_LONG,
)
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import AnswerTookTooLong, BlockedBySafetyFilter
from jobs.models import Job, Product

from .conftest import (
    READABLE,
    FakeFirecrawl,
    checked_plan,
    given_to_the_producer,
    handoffs,
    paid_for,
    photo,
    producer_turns,
    recorded,
    results_of,
)
from .test_write_plan import free_plan_from

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

PASTE = (
    "Stoneware Mug\n"
    "Hand-thrown in our studio from speckled stoneware.\n"
    "Holds 350 ml and is dishwasher safe.\n"
    "Free shipping on orders over $50."
)
FRONT = photo(1)
SIDE = photo(2)
UNREADABLE = {"decision": "unreadable", "reason": "The text is only a cookie banner."}
ASKED = "I couldn't read that page. Paste its text and photos in the panel below."


@pytest.fixture
def unreadable(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> str:
    """A chat whose product page couldn't be read: the shop answered 404. Gives the link."""
    firecrawl.page_read["data"]["metadata"]["statusCode"] = 404
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": shampoo_page_url, "target_seconds": None})]),
        turn(says=ASKED),
    )
    say(f"Make an ad for {shampoo_page_url}")
    return shampoo_page_url


@pytest.fixture
def paste(api: APIClient, session_id: str) -> Callable[..., Any]:
    """Send the page panel's message: the pasted page text and its photos, as (name,
    content). The producer runs before the request returns, so script its turns first."""

    def sending(text: str, *photos: tuple[str, bytes]) -> Any:
        return api.post(
            f"/api/sessions/{session_id}/messages/",
            {
                "text": text,
                "photos": [
                    SimpleUploadedFile(name, content, content_type="image/png")
                    for name, content in photos
                ],
                "pasted_page": "true",
            },
            format="multipart",
        )

    return sending


def messages(api: APIClient, session_id: str) -> list[dict[str, Any]]:
    response = api.get(f"/api/sessions/{session_id}/messages/")
    listed: list[dict[str, Any]] = response.json()
    return listed


def the_paste(api: APIClient, session_id: str) -> dict[str, Any]:
    (pasted,) = [each for each in messages(api, session_id) if each["pasted_page"]]
    return pasted


def given_as_text(conversation: list[dict[str, Any]]) -> str:
    return json.dumps(conversation)


@pytest.mark.without_end_card_rules
def test_a_pasted_page_with_photos_is_kept_as_the_page_and_the_ad_is_planned_from_it(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
) -> None:
    raw = PASTE + "\nCustomers also bought: the stoneware bowl.\nI love my mug."
    fake_model.respond("check_page", READABLE)
    fake_model.respond("filter_page_text", {"distractions": [5], "buyers_words": [6]})
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", free_plan_from(checked_plan(product_colour=None)))]),
        turn(says="Here's the plan."),
    )

    sent = paste(raw, ("front.png", FRONT), ("side.png", SIDE))

    assert sent.status_code == 201, sent.json()
    # The page check judged the paste, as the page at the shop's link with 2 photos.
    (checked,) = handoffs("check_page")
    assert (checked["product_url"], checked["page_url"]) == (unreadable, unreadable)
    assert (checked["page_text"], checked["photo_count"]) == (raw, 2)
    job = Job.objects.get()
    assert job.product.page_text == PASTE
    assert job.product.page_text_full == raw
    assert job.product.page_reviews == ["I love my mug."]
    assert job.product.page_html_key
    # The owner's photos are the product photos, kept where the chat stored them.
    photos = list(job.product.photos.all())
    attached = Attachment.objects.order_by("position").values_list("file", flat=True)
    assert [(photo.position, photo.file) for photo in photos] == list(enumerate(attached, 1))
    assert [photo.has_face for photo in photos] == [False, False]
    # Each owner photo is labelled for the job's library, as the picker never saw it.
    assert paid_for(including_card=False) == [
        "check_page",
        "filter_page_text",
        "note_face",
        "note_face",
        "label_photo",
        "label_photo",
    ]
    # The chat says what was kept, and both the paste and that line carry the result.
    chat = messages(api, session_id)
    confirmed = [each for each in chat if each["pasted_page_result"] and not each["pasted_page"]]
    assert [(each["role"], each["text"]) for each in confirmed] == [
        (
            "notice",
            "Got it: I'm using your text as the page and these 2 photos as the product photos.",
        )
    ]
    assert confirmed[0]["pasted_page_result"] == "accepted"
    assert confirmed[0]["wants_more_photos"] is False
    assert the_paste(api, session_id)["pasted_page_result"] == "accepted"
    # The producer was told by the app, never given the paste, and planned.
    assert results_of("write_plan")[0].startswith("Saved 3 scenes")
    told = given_as_text(given_to_the_producer(3))
    assert "Free shipping on orders over $50." not in told
    assert "sent the product page's text (32 words) and 2 photos through the page panel" in told
    assert producer_turns() == 4


def test_the_pasted_page_reaches_the_active_ad_and_is_shared_with_the_first_ad(
    fake_model: FakeModel,
    unreadable: str,
    paste: Callable[..., Any],
) -> None:
    first = Job.objects.get()
    assert first.session is not None
    active = Job.start(first.session)
    fake_model.respond("check_page", READABLE)
    fake_model.answer_unscripted("produce", lambda _: turn(says="I have the page."))

    response = paste(PASTE, ("front.png", FRONT), ("side.png", SIDE))

    assert response.status_code == 201, response.json()
    assert handoffs("check_page")[0]["product_url"] == unreadable
    first.refresh_from_db()
    active.refresh_from_db()
    assert active.status == Job.Status.PAGE_READ
    assert first.product.page_text == active.product.page_text == PASTE
    assert first.product.photos.count() == active.product.photos.count() == 2


def test_a_paste_that_fails_its_check_keeps_nothing_and_says_why_until_a_link_is_pasted(
    api: APIClient,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
) -> None:
    fake_model.respond("check_page", UNREADABLE, READABLE)

    sent = paste("Accept all cookies", ("front.png", FRONT), ("side.png", SIDE))

    assert sent.status_code == 201, sent.json()
    job = Job.objects.get()
    assert (job.product.page_text, job.product.page_html_key, job.product.photos.count()) == (
        "",
        "",
        0,
    )
    failed = [
        each
        for each in messages(api, session_id)
        if each["role"] == "notice" and each["pasted_page_result"]
    ]
    assert [(each["level"], each["text"], each["pasted_page_result"]) for each in failed] == [
        (
            "problem",
            "I can't use the page you pasted. The text is only a cookie banner.",
            "The text is only a cookie banner.",
        )
    ]
    assert the_paste(api, session_id)["pasted_page_result"] == "The text is only a cookie banner."
    # Nothing new for the producer: the chat already told the shop owner why.
    assert producer_turns() == 2
    assert paid_for() == ["check_page"]

    # A link pasted instead is read as one sent in the chat, and its photos are kept beside
    # the page's own.
    firecrawl.page_read["data"]["metadata"]["statusCode"] = 200
    fake_model.respond("write_first_reply", {"text": "This is a detox shampoo."})
    fake_model.respond("produce", turn(says="Thanks, I've got your page."))
    again = paste(unreadable, ("front.png", FRONT), ("side.png", SIDE))

    assert again.status_code == 201, again.json()
    product = Product.objects.get()
    assert product.page_html_key
    assert "Detox Clarifying Hair Shampoo" in product.page_text
    sent = Attachment.objects.filter(message__text=unreadable).values_list("file", flat=True)
    assert set(sent) < set(product.photos.values_list("file", flat=True))
    assert product.photos.exclude(source_url="").exists()
    assert not chat_messages.page_panel_wanted(Session.objects.get(pk=session_id))
    said = [each["text"] for each in messages(api, session_id) if each["role"] == "notice"]
    assert said[-1] == (
        "Got it: I'm reading the page from your link and using these 2 photos as product photos."
    )
    # The producer has the page and which photos were kept, on its one new turn.
    assert producer_turns() == 3
    assert "3 and 4" in SystemNote.objects.get(kind=SystemNote.Kind.PAGE_PASTED).text


def test_a_pasted_page_is_refused_once_the_page_was_read_from_its_link(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    paste: Callable[..., Any],
    page_read: str,
) -> None:
    refused = paste(PASTE, ("front.png", FRONT))

    assert refused.status_code == 400
    assert refused.json() == {"detail": PAGE_PANEL_NOT_WANTED}
    assert not Message.objects.filter(pasted_page=True).exists()


def test_a_pasted_page_with_no_photo_or_no_text_is_refused(
    api: APIClient, unreadable: str, paste: Callable[..., Any]
) -> None:
    no_photo = paste(PASTE)
    link_with_words = paste(f"My mug: {unreadable}")
    no_text = paste("  ", ("front.png", FRONT))

    assert (no_photo.status_code, no_photo.json()) == (400, {"detail": ATTACH_A_PHOTO})
    assert (link_with_words.status_code, link_with_words.json()) == (
        400,
        {"detail": ATTACH_A_PHOTO},
    )
    assert (no_text.status_code, no_text.json()) == (400, {"text": [PASTE_THE_PAGE]})
    assert not Message.objects.filter(pasted_page=True).exists()


def test_a_pasted_page_that_cant_be_checked_keeps_nothing_and_says_so_once(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
) -> None:
    fake_model.respond("check_page", *[OutsideServiceDown("503 from the provider")] * 3)

    paste(PASTE, ("front.png", FRONT), ("side.png", SIDE))

    # The shop owner is told plainly; the service's error is the developer's.
    why = "I couldn't check it, so nothing was kept. Send it again."
    assert [
        (each["text"], each["pasted_page_result"])
        for each in messages(api, session_id)
        if each["role"] == "notice" and each["pasted_page_result"]
    ] == [(f"I can't use the page you pasted. {why}", why)]
    assert (
        "problem",
        "Checking the page the shop owner pasted failed (The model provider was still down "
        "after 3 tries: 503 from the provider), so nothing was kept; they are asked to send it "
        "again.",
    ) in recorded(api, session_id)
    assert Job.objects.get().product.page_html_key == ""
    assert producer_turns() == 2


def test_a_pasted_page_counts_each_line_end_once_and_says_plainly_when_too_long(
    fake_model: FakeModel, unreadable: str, paste: Callable[..., Any]
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond("produce", turn(says="Got your page."))
    # A browser sends each line end of the text box as two characters.
    lines = MAX_PASTED_PAGE_CHARACTERS // 10
    just_fits = "\r\n".join(["Mug line."] * lines)
    assert len(just_fits) > MAX_PASTED_PAGE_CHARACTERS >= len(just_fits.replace("\r\n", "\n"))
    # A whole page pasted may be longer than a typed message.
    assert len(just_fits.replace("\r\n", "\n")) > MAX_TEXT_CHARACTERS

    too_long = paste(just_fits + "\r\nOne more line.", ("front.png", FRONT))
    sent = paste(just_fits, ("front.png", FRONT), ("side.png", SIDE))

    assert (too_long.status_code, too_long.json()) == (400, {"text": [PASTE_TOO_LONG]})
    assert sent.status_code == 201, sent.json()
    kept = Message.objects.get(pasted_page=True)
    assert (kept.text, kept.pasted_page_result) == (just_fits.replace("\r\n", "\n"), "accepted")


def test_a_second_pasted_page_is_refused_while_the_first_is_checked(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
) -> None:
    second: list[Any] = []

    def checked_while_pasted_again() -> dict[str, Any]:
        second.append(paste(PASTE, ("front.png", FRONT)))
        return READABLE

    fake_model.respond("check_page", checked_while_pasted_again)
    fake_model.respond("produce", turn(says="Got your page."))

    sent = paste(PASTE, ("front.png", FRONT), ("side.png", SIDE))

    assert sent.status_code == 201, sent.json()
    assert (second[0].status_code, second[0].json()) == (400, {"detail": PASTE_BEING_CHECKED})
    assert [
        each["pasted_page_result"] for each in messages(api, session_id) if each["pasted_page"]
    ] == ["accepted"]


def test_a_page_pasted_while_the_producer_answers_a_question_is_kept_without_another_message(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
    say: Callable[..., None],
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        meanwhile(
            lambda: paste(PASTE, ("front.png", FRONT), ("side.png", SIDE)),
            turn(says="Paste it in the panel below."),
        ),
        turn(says="Got your page."),
    )

    say("Where do I paste my page?")

    assert Job.objects.get().product.page_text == PASTE
    assert the_paste(api, session_id)["pasted_page_result"] == "accepted"


@pytest.mark.usefixtures("messages_wait")
def test_a_pasted_page_stays_waiting_until_checked_even_after_a_later_message_is_read(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
    say: Callable[..., None],
) -> None:
    messages_url = f"/api/sessions/{session_id}/messages/"
    pending: list[tuple[str | None, str | None, int, int]] = []

    def send_the_page_and_a_later_message() -> None:
        sent = paste(PASTE, ("front.png", FRONT), ("side.png", SIDE))
        assert sent.status_code == 201, sent.json()
        say("Make it cheerful.")

    def poll_before_the_paste_is_checked() -> None:
        response = api.get(messages_url)
        chat = response.json()
        pasted = next(message for message in chat if message["pasted_page"])
        later = next(message for message in chat if message["text"] == "Make it cheerful.")
        pending.append(
            (
                response.headers.get("X-Pending-Pasted-Pages"),
                response.headers.get("X-Producer-Read-Up-To"),
                pasted["seq"],
                later["seq"],
            )
        )

    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        meanwhile(send_the_page_and_a_later_message, turn(calls=[("see_page", {})])),
        meanwhile(poll_before_the_paste_is_checked, turn(says="Cheerful works.")),
        turn(says="Got your page."),
    )

    say("Where do I paste my page?")

    (pending_paste, read_mark, paste_seq, later_seq) = pending[0]
    assert paste_seq < later_seq
    assert pending_paste == str(paste_seq)
    assert read_mark == str(later_seq)
    assert the_paste(api, session_id)["pasted_page_result"] == "accepted"
    assert api.get(messages_url, {"after": later_seq}).headers.get("X-Pending-Pasted-Pages") == ""


def test_a_question_typed_while_a_one_photo_paste_is_checked_doesnt_answer_the_pause(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
    say: Callable[..., None],
) -> None:
    def checked_while_asked() -> dict[str, Any]:
        say("How long will my ad be?")
        return READABLE

    fake_model.respond("check_page", checked_while_asked)
    fake_model.respond(
        "produce", turn(calls=[("write_plan", free_plan_from(checked_plan(product_colour=None)))])
    )
    fake_model.answer_unscripted("produce", lambda _: turn(says="I'm using the photo you sent."))

    paste(PASTE, ("front.png", FRONT))

    assert results_of("write_plan")[0].startswith("Saved 3 scenes")
    assert Job.objects.get().scenes.count() == 3


def test_the_same_photo_attached_twice_with_a_pasted_page_is_kept_once(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.answer_unscripted("produce", lambda _: turn(says="I'm using this product photo."))

    paste(PASTE, ("front.png", FRONT), ("front-copy.png", FRONT))

    assert Job.objects.get().product.photos.count() == 1
    assert "Got it: I'm using your text as the page and this photo as the product photo." in [
        each["text"] for each in messages(api, session_id)
    ]


@pytest.mark.parametrize(
    "fails",
    [
        pytest.param(
            BlockedBySafetyFilter("The provider's filter refused it."), id="safety filter"
        ),
        pytest.param(AnswerTookTooLong("check_page took too long."), id="too slow"),
    ],
)
def test_a_pasted_page_whose_check_is_refused_is_answered_and_can_be_sent_again(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
    fails: Exception,
) -> None:
    fake_model.respond("check_page", fails, READABLE)
    fake_model.answer_unscripted("produce", lambda _: turn(says="Got your page."))

    first = paste(PASTE, ("front.png", FRONT), ("side.png", SIDE))
    again = paste(PASTE, ("front.png", FRONT), ("side.png", SIDE))

    assert (first.status_code, again.status_code) == (201, 201)
    results = [
        each["pasted_page_result"] for each in messages(api, session_id) if each["pasted_page"]
    ]
    assert results[0] == page_panel.CHECK_FAILED
    assert results[1] == "accepted"
    assert not any(each["text"].startswith("I had to stop") for each in messages(api, session_id))


def test_the_photos_of_a_pasted_page_join_the_library_as_the_pages_labelled(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
) -> None:
    from jobs.library import PagePhoto, library_of

    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", free_plan_from(checked_plan(product_colour=None)))]),
        turn(says="Here's the plan."),
    )

    paste(PASTE, ("front.png", FRONT), ("side.png", SIDE))

    attached = list(Attachment.objects.order_by("position").values_list("file", flat=True))
    # The page's photos, as the page at the shop's link would give them.
    assert [(item.number, item.source, item.file) for item in library_of(Job.objects.get())] == [
        (number, PagePhoto(photo=number), file) for number, file in enumerate(attached, 1)
    ]
    labelled = handoffs("label_photo")
    assert sorted(each["photo"] for each in labelled) == sorted(attached)
    assert {each["product_text"] for each in labelled} == {PASTE}
    told = (
        "info",
        "The photo picker didn't say what 2 of the page's photos show, so a call of its own "
        "looked at each and labelled them for the ad's picture library, as the picker labels "
        "the photos it picks.",
    )
    assert told in recorded(api, session_id)
    # Only recorded for the developer: the shop owner's chat doesn't show it.
    assert told not in [(each["level"], each["text"]) for each in messages(api, session_id)]


@pytest.mark.without_end_card_rules
def test_one_pasted_product_photo_plans_without_asking_for_more(
    api: APIClient,
    fake_model: FakeModel,
    unreadable: str,
    session_id: str,
    paste: Callable[..., Any],
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", free_plan_from(checked_plan(product_colour=None)))]),
        turn(says="I planned with your product photo."),
    )

    paste(PASTE, ("front.png", FRONT))

    confirmed = [
        each
        for each in messages(api, session_id)
        if each["pasted_page_result"] == "accepted" and each["role"] == "notice"
    ]
    assert confirmed and confirmed[0]["wants_more_photos"] is False
    assert results_of("write_plan")[0].startswith("Saved 3 scenes")
    assert not results_of("ask_owner")
