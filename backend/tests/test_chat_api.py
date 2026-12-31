"""The chat, tested the way the browser uses it: start a session, send a message, attach a
photo, poll for what is new, rename, and come back to the whole conversation."""

import io
import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import PIL.Image
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from chat import messages
from chat.api import MAX_TEXT_CHARACTERS
from chat.models import Attachment, Message, Session
from chat.sent import NOTHING_SENT
from gateway.fake import FakeModel, turn
from jobs import library
from jobs.cards import CARD_PICTURE_SIDE, card_key
from jobs.library import SentList
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.notices import warnings_for_ad

from .conftest import (
    MUG_FRONT,
    MUG_SIDE,
    SENT_LIST_FIXTURE,
    picture,
    sent_list_in_the_store,
    served,
    shop_owner,
)

# Each request commits on its own, as on the real server. The default wraps the whole test
# in one transaction, which would hide code that only works inside one.
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def start_session(api: APIClient) -> Callable[..., str]:
    """Start a session through the API and give back its id."""

    def start() -> str:
        response = api.post("/api/sessions/", {}, format="json")
        assert response.status_code == 201, response.json()
        session_id: str = response.json()["id"]
        return session_id

    return start


@pytest.fixture
def send(api: APIClient, fake_model: FakeModel) -> Callable[..., Any]:
    """Send a user's message, with photos when there are any, as the browser does. These
    tests are about the chat itself, so the producer it starts says nothing back."""

    def sending(session_id: str, text: str = "", *photos: tuple[str, bytes]) -> Any:
        fake_model.respond("produce", turn())
        if photos:
            data: dict[str, object] = {
                "text": text,
                "photos": [
                    SimpleUploadedFile(name, content, content_type="image/png")
                    for name, content in photos
                ],
            }
            return api.post(f"/api/sessions/{session_id}/messages/", data, format="multipart")
        return api.post(f"/api/sessions/{session_id}/messages/", {"text": text}, format="json")

    return sending


def test_a_new_session_is_named_from_the_users_first_message(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    assert api.get(f"/api/sessions/{session_id}/").json()["name"] == ""

    sent = send(session_id, "Make me a 15 second ad for https://shop.example/products/mug")

    assert sent.status_code == 201, sent.json()
    # The name comes back with the message, so the sidebar shows it without asking again.
    assert sent.json()["session"]["name"] == (
        "Make me a 15 second ad for https://shop.example/products/mug"
    )
    assert sent.json()["message"] == {
        "seq": 1,
        "role": "user",
        "level": "",
        "text": "Make me a 15 second ad for https://shop.example/products/mug",
        "passages": [],
        "fixes": None,
        "text_after_passages": "",
        "created_at": sent.json()["message"]["created_at"],
        "attachments": [],
        "step": None,
        "suggested_note": None,
        "tries": None,
        "pasted_page": False,
        "pasted_page_result": "",
        "wants_pasted_page": None,
        "other_product": None,
        "wants_more_photos": False,
        "wants_more_ads": False,
        "plan_card": None,
        "answers_plan_card": None,
        "question": None,
        "watch": None,
        "sending_now": False,
    }
    # Who sent it is kept, for telling a shop's words from staff's.
    assert Message.objects.get(session_id=session_id, role="user").sent_by is not None


def test_a_session_started_with_only_photos_is_named_by_the_first_words_the_user_types(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    session = Session.objects.get(pk=session_id)

    assert send(session_id, "", ("front.png", MUG_FRONT)).json()["session"]["name"] == ""
    messages.add(session, role=Message.Role.AGENT, text="Nice mug. What should the ad be?")
    assert api.get(f"/api/sessions/{session_id}/").json()["name"] == ""

    named = send(session_id, "A 15 second ad for it")

    assert named.json()["session"]["name"] == "A 15 second ad for it"
    assert send(session_id, "Make it warmer").json()["session"]["name"] == "A 15 second ad for it"


def test_a_long_first_message_is_cut_short_for_the_name(
    start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()

    sent = send(session_id, "Make me an ad for my mug. " * 10)

    name = sent.json()["session"]["name"]
    assert len(name) <= messages.NAME_LENGTH
    assert name.startswith("Make me an ad for my mug.")
    # Only the first message names the session.
    send(session_id, "Actually, make it 20 seconds")
    assert Session.objects.get(pk=session_id).name == name


def test_a_session_the_user_named_keeps_its_name(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    renamed = api.patch(f"/api/sessions/{session_id}/", {"name": "Mug ad"}, format="json")

    assert renamed.status_code == 200
    sent = send(session_id, "Make me an ad for my mug")

    assert sent.json()["session"]["name"] == "Mug ad"


def test_a_session_can_be_renamed_after_it_has_been_talked_to(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")

    renamed = api.patch(f"/api/sessions/{session_id}/", {"name": "Kiln & Co mug"}, format="json")

    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Kiln & Co mug"
    assert api.get("/api/sessions/").json()[0]["name"] == "Kiln & Co mug"


def test_sessions_are_listed_newest_first(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    first = start_session()
    send(first, "An ad for my mug")
    second = start_session()
    send(second, "An ad for my kettle")

    listed = api.get("/api/sessions/").json()

    assert [session["name"] for session in listed] == ["An ad for my kettle", "An ad for my mug"]
    assert [session["id"] for session in listed] == [second, first]


def test_a_reopened_session_gives_back_its_whole_conversation(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)
    messages.add(session, role=Message.Role.AGENT, text="How long should it be?")
    send(session_id, "15 seconds")

    reopened = api.get(f"/api/sessions/{session_id}/").json()

    assert reopened["name"] == "Make me an ad for my mug"
    assert [
        (message["seq"], message["role"], message["text"]) for message in reopened["messages"]
    ] == [
        (1, "user", "Make me an ad for my mug"),
        (2, "agent", "How long should it be?"),
        (3, "user", "15 seconds"),
    ]


def test_a_photo_attached_to_a_message_is_kept_through_the_file_store(
    start_session: Callable[..., str], send: Callable[..., Any], settings: Settings
) -> None:
    session_id = start_session()

    sent = send(session_id, "Use these photos", ("front.png", MUG_FRONT), ("side.png", MUG_SIDE))

    assert sent.status_code == 201, sent.json()
    attachments = sent.json()["message"]["attachments"]
    # The shop owner's own photos belong to no scene.
    assert [(one["position"], one["kind"], one["scene"]) for one in attachments] == [
        (1, "picture", None),
        (2, "picture", None),
    ]
    kept = Attachment.objects.order_by("position")
    assert [file_store.read(one.file) for one in kept] == [MUG_FRONT, MUG_SIDE]
    # The browser is given a link to each one, and the file is really there.
    assert [served(one["url"], settings) for one in attachments] == [MUG_FRONT, MUG_SIDE]


def test_a_message_has_to_say_or_carry_something(
    start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()

    sent = send(session_id, "")

    assert sent.status_code == 400
    assert sent.json() == {"text": ["Type something, or attach a photo."]}
    assert Message.objects.count() == 0


def test_a_message_longer_than_the_chat_takes_is_refused_and_one_exactly_as_long_is_taken(
    start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()

    refused = send(session_id, "m" * (MAX_TEXT_CHARACTERS + 1))

    assert refused.status_code == 400
    assert refused.json() == {
        "text": [f"Ensure this field has no more than {MAX_TEXT_CHARACTERS} characters."]
    }
    assert Message.objects.count() == 0

    taken = send(session_id, "m" * MAX_TEXT_CHARACTERS)

    assert taken.status_code == 201, taken.json()
    assert Message.objects.get().text == "m" * MAX_TEXT_CHARACTERS


@pytest.mark.parametrize(
    ("unusable", "refused"),
    [
        pytest.param(
            SimpleUploadedFile("notes.txt", b"not a photo", content_type="text/plain"),
            "notes.txt isn't a PNG, JPEG, WebP or GIF image.",
            id="a file that isn't an image",
        ),
        pytest.param(
            SimpleUploadedFile(
                "side.tiff", picture(10, 10, (0, 0, 0), "TIFF"), content_type="image/tiff"
            ),
            "side.tiff isn't a PNG, JPEG, WebP or GIF image.",
            id="a TIFF",
        ),
        pytest.param(
            SimpleUploadedFile("side.heic", b"ftypheic", content_type="image/heic"),
            "side.heic isn't a PNG, JPEG, WebP or GIF image.",
            id="a HEIC",
        ),
        pytest.param(
            SimpleUploadedFile(
                "huge.png", b"\x89PNG" + bytes(15_000_001), content_type="image/png"
            ),
            "huge.png is over 15 MB.",
            id="a photo over 15 MB",
        ),
    ],
)
def test_a_file_that_cant_be_kept_as_a_photo_is_refused_by_name(
    api: APIClient, start_session: Callable[..., str], unusable: SimpleUploadedFile, refused: str
) -> None:
    session_id = start_session()

    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "text": "Here they are",
            "photos": [
                SimpleUploadedFile("front.png", MUG_FRONT, content_type="image/png"),
                unusable,
            ],
        },
        format="multipart",
    )

    assert sent.status_code == 400
    assert sent.json() == {"photos": [refused]}
    # Not even the photo that could be used is kept.
    assert Message.objects.count() == 0
    assert Attachment.objects.count() == 0


def test_each_poll_asks_only_for_what_has_happened_since_the_last_one(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)

    seen = api.get(f"/api/sessions/{session_id}/messages/?after=0").json()
    assert [message["seq"] for message in seen] == [1]

    messages.add(session, role=Message.Role.AGENT, text="Reading the product page")
    messages.add(session, role=Message.Role.AGENT, text="The page has what the ad needs")

    since = api.get(f"/api/sessions/{session_id}/messages/?after=1").json()
    assert [(message["seq"], message["text"]) for message in since] == [
        (2, "Reading the product page"),
        (3, "The page has what the ad needs"),
    ]
    # Nothing new since then, so the poll comes back empty rather than repeating itself.
    assert api.get(f"/api/sessions/{session_id}/messages/?after=3").json() == []


def test_two_messages_can_never_share_a_place_in_the_conversation(
    start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)

    with pytest.raises(IntegrityError, match='unique constraint "one_message_per_seq"'):
        Message.objects.create(session=session, seq=1, role=Message.Role.AGENT, text="Hello")


def test_an_agent_message_can_carry_a_picture_a_sound_and_a_video(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)

    portrait = file_store.save("portrait.png", MUG_FRONT)
    voice = file_store.save("voice.mp3", b"ID3 a spoken line")
    advert = file_store.save("ad.mp4", b"a finished ad")
    messages.add(
        session,
        role=Message.Role.AGENT,
        text="Here's your presenter",
        carrying=[
            messages.AttachedFile(Attachment.Kind.PICTURE, portrait),
            messages.AttachedFile(Attachment.Kind.SOUND, voice),
            messages.AttachedFile(Attachment.Kind.VIDEO, advert),
        ],
    )

    polled = api.get(f"/api/sessions/{session_id}/messages/?after=1").json()

    assert polled[0]["role"] == "agent"
    assert polled[0]["attachments"] == [
        {
            "position": 1,
            "kind": "picture",
            "url": "/media/portrait.png",
            "scene": None,
            "version": "",
            "sent": None,
            "note_scene": None,
            "scene_times": None,
            "seconds": None,
            "finished_ad": False,
        },
        {
            "position": 2,
            "kind": "sound",
            "url": "/media/voice.mp3",
            "scene": None,
            "version": "",
            "sent": None,
            "note_scene": None,
            "scene_times": None,
            "seconds": None,
            "finished_ad": False,
        },
        # A video posted without a stored clip or ad carries no sent list.
        {
            "position": 3,
            "kind": "video",
            "url": "/media/ad.mp4",
            "scene": None,
            "version": "",
            "sent": None,
            "note_scene": None,
            "scene_times": None,
            "seconds": None,
            "finished_ad": False,
        },
    ]


def test_a_reopened_session_says_which_scene_each_file_and_step_message_is_about(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)
    clip = file_store.save("clip.mp4", b"scene 2's clip")
    messages.add(
        session,
        role=Message.Role.NOTICE,
        level=Message.Level.INFO,
        text="Making scene 2's clip.",
        step=messages.StepSignal(2, Message.StepKind.CLIP, Message.StepState.STARTED),
    )
    messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, clip, scene=2)],
        step=messages.StepSignal(2, Message.StepKind.CLIP, Message.StepState.MADE),
    )

    reopened = api.get(f"/api/sessions/{session_id}/").json()["messages"]

    assert [(message["step"], message["attachments"]) for message in reopened] == [
        (None, []),
        ({"scene": 2, "kind": "clip", "state": "started"}, []),
        (
            {"scene": 2, "kind": "clip", "state": "made"},
            # Shown without its clip, as before the chat kept which clip it was.
            [
                {
                    "position": 1,
                    "kind": "video",
                    "url": "/media/clip.mp4",
                    "scene": 2,
                    "version": "",
                    "sent": NOTHING_SENT,
                    "note_scene": None,
                    "scene_times": None,
                    "seconds": None,
                    "finished_ad": False,
                }
            ],
        ),
    ]


def test_a_worker_on_code_from_before_scene_steps_can_still_add_a_message(
    api: APIClient, start_session: Callable[..., str]
) -> None:
    session_id = start_session()

    # As the code from before saves a message: without the step's columns.
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO chat_message (session_id, seq, role, level, text, trace_id, created_at)"
            " VALUES (%s, 1, 'agent', '', 'Still here.', '', now())",
            [session_id],
        )

    (said,) = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert (said["text"], said["step"]) == ("Still here.", None)


def test_a_session_holds_its_jobs_and_a_job_points_at_the_one_it_varies() -> None:
    session = Session.objects.create(owner=shop_owner())
    first = Job.start(session, product_url="https://shop.example/products/mug")
    variant = Job.objects.create(session=session, product=first.product, number=2, variant_of=first)

    assert list(session.jobs.order_by("created_at")) == [first, variant]
    assert list(first.variants.all()) == [variant]
    assert variant.variant_of == first


# A message sent to the session whose producer is working is taken straight away, as an
# interrupt: test_producer_messages.py
# ::test_an_interrupt_is_taken_and_read_by_the_producer_already_working.
def test_talking_to_a_session_that_isnt_there_says_so(api: APIClient) -> None:
    missing = "00000000-0000-0000-0000-000000000000"

    assert api.get(f"/api/sessions/{missing}/").status_code == 404
    assert api.patch(f"/api/sessions/{missing}/", {"name": "Mug"}).status_code == 404
    assert api.get(f"/api/sessions/{missing}/messages/").status_code == 404
    assert api.post(f"/api/sessions/{missing}/messages/", {"text": "Hi"}).status_code == 404


# What the user is told when another session is making an ad.
ANOTHER_SESSION_IS_BUSY = "Another ad is being made right now. Please try again once it's finished."


def test_a_message_is_refused_while_another_sessions_producer_is_working(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    working = start_session()
    Session.objects.filter(pk=working).update(producer_running=True)
    waiting = start_session()

    refused = send(waiting, "Make me an ad for my mug")

    assert refused.status_code == 409
    assert refused.json() == {"detail": ANOTHER_SESSION_IS_BUSY}
    # Not kept, and nothing started.
    assert api.get(f"/api/sessions/{waiting}/messages/").json() == []
    assert not Session.objects.get(pk=waiting).producer_running


def _running_step(session_id: str, seen_ago: timedelta) -> None:
    """A scene step running in the session, last seen `seen_ago`."""
    session = Session.objects.get(pk=session_id)
    job = Job.start(session, product_url="https://shop.example/products/mug")
    scene = Scene.objects.create(job=job, number=1, line="It holds 350 ml.")
    call = ToolCall.objects.create(
        session=session, agent="producer", tool="make_starting_picture", call_id="c1", arguments={}
    )
    SceneStep.objects.create(
        scene=scene,
        kind=SceneStep.Kind.STARTING_PICTURE,
        tool_call=call,
        line=scene.line,
        seen_at=timezone.now() - seen_ago,
    )


def test_a_message_is_refused_while_another_session_has_a_scene_step_working(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    working = start_session()
    _running_step(working, seen_ago=timedelta(seconds=30))
    waiting = start_session()

    refused = send(waiting, "Make me an ad for my mug")

    assert refused.status_code == 409
    assert refused.json() == {"detail": ANOTHER_SESSION_IS_BUSY}
    assert api.get(f"/api/sessions/{waiting}/messages/").json() == []


def test_a_scene_step_whose_worker_died_no_longer_keeps_its_session_busy(
    start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    crashed = start_session()
    # Still marked running, but not seen for longer than a working step ever goes unseen.
    _running_step(crashed, seen_ago=timedelta(seconds=121))
    waiting = start_session()

    taken = send(waiting, "Make me an ad for my mug")

    assert taken.status_code == 201, taken.json()


def _a_clip(session: Session, *, sent: SentList | None) -> ProducedItem:
    """Scene 2's clip of a job in `session`, holding `sent` as what it was sent."""
    job = Job.start(session, product_url="https://shop.example/products/mug")
    scene = Scene.objects.create(job=job, number=2, line="It holds 350 ml.")
    clip = ProducedItem.objects.create(
        job=job,
        scene=scene,
        kind=ProducedItem.Kind.CLIP,
        file=file_store.save("clip.mp4", b"scene 2's clip"),
    )
    if sent is not None:
        library.keep_sent_list(clip, sent)
    return clip


def test_a_clip_in_the_chat_carries_what_it_was_sent(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any], settings: Settings
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)
    clip = _a_clip(session, sent=sent_list_in_the_store())
    messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, clip.file, 2, "v1", clip=clip)],
    )

    polled = api.get(f"/api/sessions/{session_id}/messages/?after=1").json()

    sent = polled[0]["attachments"][0]["sent"]
    fixture = json.loads(SENT_LIST_FIXTURE.read_text())
    # What the clip was sent, as the fixture has it, with a link beside each file.
    without_links = {
        **sent,
        **{
            part: [{k: v for k, v in each.items() if k != "url"} for each in sent[part]]
            for part in ("pictures", "pieces", "left_out")
        },
    }
    assert without_links == fixture
    assert [each["label"] for each in sent["pictures"]] == [
        each["label"] for each in fixture["pictures"]
    ]
    assert [each["library_number"] for each in sent["left_out"]] == [5]
    # Each picture's link is one the browser can open, to a copy small enough for a card.
    for each in [*sent["pictures"], *sent["left_out"]]:
        shown = PIL.Image.open(io.BytesIO(served(each["url"], settings)))
        assert max(shown.size) <= CARD_PICTURE_SIDE
        assert shown.size[0] / shown.size[1] == pytest.approx(1600 / 1200, rel=0.01)
    for each in sent["pieces"]:
        assert served(each["url"], settings) == b"a piece of a product video"


def test_a_clip_made_before_its_sent_list_was_kept_carries_an_empty_one(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)
    clip = _a_clip(session, sent=None)
    messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, clip.file, 2, "v1", clip=clip)],
    )

    polled = api.get(f"/api/sessions/{session_id}/messages/?after=1").json()

    assert polled[0]["attachments"][0]["sent"] == {
        "colour": "",
        "pictures": [],
        "pieces": [],
        "left_out": [],
        "recolours": [],
        "prompt": "",
    }


def test_a_half_saved_card_picture_is_made_again(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any], settings: Settings
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)
    sent = sent_list_in_the_store()
    # A worker stopped while saving the first picture's card left half of it.
    whole = picture(400, 300, (143, 170, 140), "JPEG")
    file_store.save(card_key(sent.pictures[0].file), whole[: len(whole) // 2])

    clip = _a_clip(session, sent=sent)
    messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, clip.file, 2, "v1", clip=clip)],
    )

    polled = api.get(f"/api/sessions/{session_id}/messages/?after=1").json()
    shown = PIL.Image.open(
        io.BytesIO(served(polled[0]["attachments"][0]["sent"]["pictures"][0]["url"], settings))
    )
    shown.load()
    assert max(shown.size) <= CARD_PICTURE_SIDE


def test_a_picture_that_cant_be_made_card_size_is_shown_whole_and_said_in_red(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any], settings: Settings
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)
    sent = sent_list_in_the_store()
    broken = sent.pictures[2].file
    with (Path(settings.MEDIA_ROOT) / broken).open("wb") as kept:
        kept.write(b"not a picture")

    # Keeping the sent list doesn't fail the clip.
    clip = _a_clip(session, sent=sent)
    messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, clip.file, 2, "v1", clip=clip)],
    )

    polled = api.get(f"/api/sessions/{session_id}/messages/?after=1").json()
    # Only recorded for the developer, in red: the shop owner's chat shows just the clip.
    (shown_clip,) = polled
    assert shown_clip["role"] == "agent"
    assert [
        (warning["level"], warning["text"])
        for warning in warnings_for_ad(Job.objects.get(pk=clip.job_id))
    ] == [
        (
            "problem",
            "Scene 2's clip was sent Image 3, but it couldn't be made small for the scene's "
            "card, so the card shows it full size. The clip itself is not affected.",
        )
    ]
    pictures = shown_clip["attachments"][0]["sent"]["pictures"]
    # That picture links to itself; the others to their card-size copies.
    assert served(pictures[2]["url"], settings) == b"not a picture"
    assert (
        max(PIL.Image.open(io.BytesIO(served(pictures[0]["url"], settings))).size)
        <= CARD_PICTURE_SIDE
    )


def test_a_finished_ad_carries_where_each_scene_plays_and_other_files_carry_none(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    session_id = start_session()
    send(session_id, "Make me an ad for my mug")
    session = Session.objects.get(pk=session_id)
    clip = _a_clip(session, sent=None)
    other = {
        number: ProducedItem.objects.create(
            job=clip.job,
            scene=Scene.objects.create(job=clip.job, number=number, line="The mug is glazed."),
            kind=ProducedItem.Kind.CLIP,
            file=file_store.save(f"scene-{number}.mp4", b"a clip"),
        )
        for number in (1, 3)
    }
    cut = {"clip": clip.pk, "clip_start": 0.0}
    ad = ProducedItem.objects.create(
        job=clip.job,
        kind=ProducedItem.Kind.FINISHED_AD,
        file=file_store.save("ad.mp4", b"a finished ad"),
        # The ad's whole length, its end card after the last scene included.
        seconds=17.5,
        # Scene 2 plays in two cuts, around scene 1: it spans from its first start to its
        # last end, and the scenes come in the order they start.
        cuts=[
            {**cut, "scene": 2, "clip_end": 4.0, "start": 0.0, "end": 4.0},
            {**cut, "clip": other[1].pk, "scene": 1, "clip_end": 3.5, "start": 4.0, "end": 7.5},
            {**cut, "scene": 2, "clip_end": 6.0, "start": 7.5, "end": 9.5},
            {**cut, "clip": other[3].pk, "scene": 3, "clip_end": 5.0, "start": 9.5, "end": 14.5},
        ],
    )
    old = file_store.save("old-ad.mp4", b"an ad made before cuts were kept")
    ProducedItem.objects.create(
        job=clip.job, kind=ProducedItem.Kind.FINISHED_AD, file=old, version=2
    )
    messages.add(
        session,
        role=Message.Role.AGENT,
        carrying=[
            messages.AttachedFile(Attachment.Kind.VIDEO, clip.file, 2, "v1", clip=clip),
            messages.AttachedFile(Attachment.Kind.VIDEO, ad.file),
            messages.AttachedFile(Attachment.Kind.VIDEO, old),
            messages.AttachedFile(Attachment.Kind.PICTURE, file_store.save("p.png", MUG_FRONT)),
        ],
    )

    polled = api.get(f"/api/sessions/{session_id}/messages/?after=1").json()

    scene_clip, finished, before_cuts, picture = polled[0]["attachments"]
    assert finished["scene_times"] == [
        {"scene": 2, "start": 0.0, "end": 9.5, "current_scene": 2},
        {"scene": 1, "start": 4.0, "end": 7.5, "current_scene": 1},
        {"scene": 3, "start": 9.5, "end": 14.5, "current_scene": 3},
    ]
    assert before_cuts["scene_times"] is None
    # How long the whole ad plays, end card included, not where its last scene ends.
    assert finished["seconds"] == 17.5
    assert before_cuts["seconds"] is None
    assert scene_clip["seconds"] is None
    assert picture["seconds"] is None
    assert finished["finished_ad"] and before_cuts["finished_ad"]
    assert not scene_clip["finished_ad"]
    assert scene_clip["scene_times"] is None
    assert picture["scene_times"] is None


def test_another_sessions_finished_ad_lends_no_scene_times(
    api: APIClient, start_session: Callable[..., str], send: Callable[..., Any]
) -> None:
    mine, theirs = start_session(), start_session()
    send(mine, "Make me an ad for my mug")
    other = Session.objects.get(pk=theirs)
    job = Job.start(other, product_url="https://shop.example/products/mug")
    key = file_store.save("ad.mp4", b"a finished ad")
    ProducedItem.objects.create(
        job=job,
        kind=ProducedItem.Kind.FINISHED_AD,
        file=key,
        cuts=[{"scene": 1, "clip": 1, "clip_start": 0, "clip_end": 3, "start": 0, "end": 3}],
    )
    messages.add(
        Session.objects.get(pk=mine),
        role=Message.Role.AGENT,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, key)],
    )

    polled = api.get(f"/api/sessions/{mine}/messages/?after=1").json()

    assert polled[0]["attachments"][0]["scene_times"] is None
