"""Whole-build check B (spec #247 Testing Decisions; ticket #265): the steering rows. The shop
owner steers an ad already shown in words, and the producer, faked and scripted per row
(the `producer` fixture), makes the tool calls the row needs. Each row checks what the
tools were told and answered, what the shop owner saw in the chat, what the fake video API
was sent, and the reply describing the change. Every model is faked at the gateway; the
clips are real tiny videos."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import Sum
from django.utils import timezone
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import AskedChangeFiling, ToolCall
from agents.producer_versions import assembly_inputs
from chat import messages
from chat.models import Attachment, Message
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import stale, work
from jobs.library import PAGE_VIEW_TIER, LookFrame, OwnerPhoto, library_of
from jobs.models import Job, PlanCard, ProducedItem, Product, Scene
from jobs.notices import warnings_for_ad
from jobs.reference_photos import clean_photo_of

from .archived_cards import edit_scene_fields, file_change, saved_picture
from .conftest import (
    CUT_OUT_OK,
    LABELLED,
    NOTHING_WATCHED,
    ScriptedProducer,
    chat,
    given_to_the_producer,
    handoffs,
    paid_for,
    photo,
    producer_turns,
    recorded,
    scripted_turns,
)
from .legacy_ads import archived_broll_checked as archived_broll_checked
from .legacy_ads import save_legacy_ad
from .library_photos import label, page_photo
from .sent_lists import piece
from .test_assembly import clip
from .test_edit_plan_form import filming_receipt
from .test_make_picture import PASSES
from .test_mixed_assembly import _finished_clip
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import BROLL_PLAN, check_broll_plan
from .test_producer_person_and_room import PLACES, ROOMS, ROOMS_PLAN
from .test_producer_plan_edits import SHOWS_1, SHOWS_3
from .test_product_only import failing
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import PRODUCT_SHOT

LINE_1 = "Meet the Stoneware Mug, hand-thrown by Kiln and Co today every single day."
# The last line keeps saying the brand (Julian, Nov 8 2026).
SHORT_3 = "Get your mug for $24.00 from Kiln & Co."

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


# --- What each row reads -----------------------------------------------------------------------


def calls_of(tool: str) -> list[ToolCall]:
    """Every call of `tool`, oldest first."""
    return list(ToolCall.objects.filter(tool=tool).order_by("id"))


def answer_of(tool: str) -> str:
    """What the newest call of `tool` handed back."""
    call = ToolCall.objects.filter(tool=tool).last()
    assert call is not None, f"{tool} was called"
    return call.result


def told(tool: str) -> list[dict[str, Any]]:
    """What each call of `tool` was told, oldest first, without its `why`."""
    return [call.arguments for call in calls_of(tool)]


def level_of(said: str) -> list[str]:
    """How each notice saying `said` was shown: "problem" (red) or "info" (grey)."""
    return [each["level"] for each in warnings_for_ad(Job.objects.get()) if each["text"] == said]


def ads() -> list[ProducedItem]:
    return list(ProducedItem.objects.filter(kind="finished_ad").order_by("version"))


def spent_since(ad: ProducedItem, until: ProducedItem) -> Decimal:
    """What every model call cost after `ad` was assembled and before `until` was."""
    spent: Decimal = ModelCall.objects.filter(
        created_at__gt=ad.created_at, created_at__lt=until.created_at
    ).aggregate(cost=Sum("cost_usd"))["cost"]
    return spent


class Watched:
    """What a row is checked against: the chat, the fake video API and the money, as they
    stood when the shop owner started steering."""

    def __init__(self, fake_model: FakeModel, api: APIClient, session_id: str) -> None:
        self.fake_model = fake_model
        self._api = api
        self._session_id = session_id
        self.chat = len(chat(api, session_id))
        self.warned = len(recorded(api, session_id))
        self.broll = len(fake_model.broll_clips_asked)
        self.talking = len(fake_model.clips_asked)
        self.paid = len(paid_for())
        self.ad = ads()[-1]

    def owner_saw(self) -> list[tuple[str, str]]:
        """Every message the shop owner saw since, theirs aside."""
        return [
            said for said in chat(self._api, self._session_id)[self.chat :] if said[0] != "user"
        ]

    def recorded(self) -> list[tuple[str, str]]:
        """Every warning recorded since, as (level, text): the developer's notices too, which
        the shop owner's chat doesn't show (spec #272)."""
        return recorded(self._api, self._session_id)[self.warned :]

    def broll_sent(self) -> list[dict[str, Any]]:
        """What each B-roll clip asked of the fake video API since was sent."""
        return self.fake_model.broll_clips_asked[self.broll :]

    def talking_sent(self) -> list[tuple[float, bool, str]]:
        """Each talking clip asked of the fake video API since: seconds, audio, prompt."""
        return self.fake_model.clips_asked[self.talking :]

    def paid_for(self) -> list[str]:
        return paid_for()[self.paid :]

    def new_ad(self) -> ProducedItem:
        """The newest ad, assembled since, and shown to the shop owner."""
        ad = ads()[-1]
        assert ad.version == self.ad.version + 1
        assert Attachment.objects.filter(file=ad.file).exists()
        return ad

    def told_the_change(self, what: str, ad: ProducedItem) -> None:
        assert ("agent", what) in self.owner_saw()
        assert spent_since(self.ad, ad) > 0


@pytest.fixture
def watched(
    fake_model: FakeModel,
    page_read: str,
    say: Callable[..., None],
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
    tmp_path: Path,
) -> Watched:
    """Start steering from a previously delivered three-scene ad and its saved takes."""
    save_legacy_ad(BROLL_PLAN)
    check_broll_plan(fake_model, say)
    job = Job.objects.get()
    producer.told("Make the music.", ("create_music", {"mood": "light upbeat lo-fi"}), turn())
    media = clip(tmp_path, "steering-kept", seconds=7)
    for scene in job.scenes.all():
        _finished_clip(scene, media, 7, last_word=4.5)
        scene.produced.filter(kind=ProducedItem.Kind.CLIP).update(sent=filming_receipt(scene))
    scenes, music = assembly_inputs(job)
    timeline = work.ad_timeline(scenes, music, job=job)
    ad = job.produced.create(
        kind=ProducedItem.Kind.FINISHED_AD,
        file=file_store.save("steering-delivered.mp4", media.read_bytes()),
        cuts=[asdict(cut) for cut in timeline.cuts],
        seconds=timeline.seconds,
    )
    assert job.session is not None
    messages.add(
        job.session,
        role=Message.Role.AGENT,
        ad=job.number,
        carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, ad.file)],
    )
    return Watched(fake_model, api, session_id)


def sent_of(clip: ProducedItem) -> dict[str, Any]:
    """The sent list kept on `clip`."""
    sent: dict[str, Any] | None = clip.sent
    assert sent is not None
    return sent


def newest_clip(scene: int) -> ProducedItem:
    clip = ProducedItem.objects.filter(kind="clip", scene__number=scene).order_by("version").last()
    assert clip is not None
    return clip


# --- "Make every scene B-roll" -----------------------------------------------------------------


def test_make_every_legacy_scene_broll_accepts_the_opening_and_the_end(
    producer: ScriptedProducer, archived_broll_checked: None
) -> None:
    request = "Make every scene B-roll."
    paid_before = paid_for()
    first, last = (Scene.objects.get(number=number) for number in (1, 3))
    edits = [
        (
            "edit_scene",
            {
                "scene": scene.number,
                "scene_plan": edit_scene_fields(
                    scene,
                    **(PRODUCT_SHOT | {"distance": distance}),
                    shows=show,
                    line=line,
                    people=[],
                    speaker="presenter",
                ),
            },
        )
        for scene, show, line, distance in (
            (first, SHOWS_1, LINE_1, "wide"),
            (last, SHOWS_3, last.line, "detail"),
        )
    ]
    producer.told(request, edits, "The opening and the last scene will show the product.")
    assert [call.answer for call in calls_of("edit_scene")] == ["made", "made"], [
        call.result for call in calls_of("edit_scene")
    ]
    assert not Scene.objects.filter(kind=Scene.Kind.TALKING).exists()
    first.refresh_from_db()
    last.refresh_from_db()
    assert (first.shows, last.shows) == (SHOWS_1, SHOWS_3)
    assert (first.sound, last.sound) == ("voice_over", "voice_over")
    assert (first.speaker, last.speaker) == ("presenter", "presenter")
    assert paid_for() == paid_before
    assert not ads()


# --- "Scene 2 is boring" -----------------------------------------------------------------------

LIVELIER = "Her hand swirls the tea in the mug, then lifts it up towards the light."


def remake(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    scene: int,
    *,
    action: str,
    picks: list[dict[str, Any]] | None = None,
    examples: list[int] | None = None,
) -> ProducedItem:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    if examples is None:
        producer.told(
            "Draw the revised scene.", draw(scene, description=action, picks=picks or []), turn()
        )
        assert answer_of("draw_scene_picture").startswith("Started"), answer_of(
            "draw_scene_picture"
        )
        producer.steps.run_next()
    producer.told(
        "Film the change.",
        film(scene, owner_asked=True, seconds=7, description=action, examples=examples or []),
        turn(),
    )
    assert answer_of("film").startswith("Started"), answer_of("film")
    producer.steps.run_next()
    producer.told("Use the new clip.", keep(scene), turn())
    assert answer_of("keep_clip").startswith("Kept"), answer_of("keep_clip")
    return newest_clip(scene)


@pytest.mark.parametrize("change", ["action", "shorter line"])
def test_a_requested_change_updates_the_scene_and_rejoins_only_its_new_clip(
    fake_model: FakeModel, producer: ScriptedProducer, watched: Watched, change: str
) -> None:
    action = change == "action"
    number = 2 if action else 3
    scene = Scene.objects.get(number=number)
    if not action:
        assert len(SHORT_3.split()) < len(scene.line.split())
    request = "Scene 2 is boring." if action else "Make the last line shorter."
    changed = edit_scene_fields(
        scene,
        people=[] if action else ["presenter"],
        speaker="presenter",
        **({"shows": LIVELIER} if action else {"line": SHORT_3}),
    )
    producer.told(
        request,
        file_change(number, request),
        ("edit_scene", {"scene": number, "scene_plan": changed, "owner_asked": True}),
        "I'll make that change.",
    )
    assert calls_of("edit_scene")[-1].answer == "made", answer_of("edit_scene")
    filing = AskedChangeFiling.objects.get()
    assert filing.owner_message.text == request and filing.coverage.scene_id == scene.pk
    scene.refresh_from_db()
    assert (scene.shows if action else scene.line) == changed["shows" if action else "line"]
    assert stale.current_clip(scene) is None
    fake_model.respond("transcribe_line", {"text": scene.line})
    clip = remake(
        producer, fake_model, number, action=scene.shows or "The presenter speaks to camera."
    )
    assert filing.runs.get().kept_id == clip.pk
    producer.told("Show me the revision.", ("assemble_ad", {}), "Here is the revised ad.")
    ad = watched.new_ad()
    assert [cut["clip"] for cut in ad.cuts] == [
        clip.pk if int(cut["scene"]) == number else cut["clip"] for cut in watched.ad.cuts
    ]
    [asked] = watched.broll_sent()
    assert clip.picture is not None
    assert asked["starting_picture"] == file_store.read(clip.picture.file)
    assert (LIVELIER if action else SHORT_3) in sent_of(clip)["prompt"]
    assert watched.paid_for().count("make_broll_clip") == 1
    assert watched.paid_for().count("transcribe_line") == 1
    assert "speak_line" not in watched.paid_for()
    watched.told_the_change("Here is the revised ad.", ad)


# --- "Slower" ----------------------------------------------------------------------------------

REAL_TIME = (
    "Clips play at real-time speed, so I can't slow them down. I can make the action calmer "
    "instead: shall I?"
)


def test_slower_is_answered_with_real_time_speed_and_nothing_is_made(
    producer: ScriptedProducer, watched: Watched
) -> None:
    calls = ToolCall.objects.count()

    producer.told("Make scene 2 slower.", REAL_TIME)

    assert watched.owner_saw() == [("agent", REAL_TIME)]
    assert ToolCall.objects.count() == calls
    assert watched.paid_for() == []
    assert (watched.broll_sent(), watched.talking_sent()) == ([], [])
    assert producer.steps.held == []
    assert ads()[-1] == watched.ad


# --- "Now do my other product" -----------------------------------------------------------------


def test_another_products_link_opens_its_own_chat_and_this_ad_goes_on(
    producer: ScriptedProducer,
    watched: Watched,
    page_read: str,
    httpserver: HTTPServer,
    settings: Settings,
) -> None:
    settings.ONE_AD_AT_A_TIME = False
    other = httpserver.url_for("/products/teapot")
    httpserver.expect_request("/products/teapot").respond_with_data(
        f'<html><head><link rel="canonical" href="{other}"></head>'
        "<body><h1>Glass Teapot</h1></body></html>",
        content_type="text/html",
    )

    producer.told(
        f"Now do my other product: {other}",
        ("open_product_chat", {"links": [other]}),
        "I'm reading it.",
    )

    # The app looked at the link before the Producer read the message, unasked.
    assert told("look_at_links")[-1] == {"links": [other], "use": "look"}
    assert calls_of("open_product_chat")[-1].answer == "made"
    line = "Your teapot ad is in a new chat. I moved you there."
    assert watched.owner_saw() == [("notice", line)]
    assert Job.objects.get().product.product_url == page_read
    assert watched.paid_for() == []
    assert (watched.broll_sent(), watched.talking_sent()) == ([], [])
    assert ads()[-1] == watched.ad
    first = Message.objects.exclude(session=Job.objects.get().session).get(role="user")
    assert first.text == f"Now do my other product: {other}"


# --- "Use the photo with the lid off for scene 2" ----------------------------------------------

GREEN = "sage-green"
LID_OFF = label("state", "front", GREEN, "The mug with its lid off, from the front.")
BACK = label("side", "back", GREEN, "The mug from the back.")
SIDE = label("side", "side", GREEN, "The mug from its side.")
IN_USE = label("in-use", "none", GREEN, "A hand holding the mug by its handle.", alone="no")


def test_the_photo_with_the_lid_off_is_used_and_an_excluded_side_never(
    fake_model: FakeModel, producer: ScriptedProducer, watched: Watched
) -> None:
    job = Job.objects.get()
    back, side, lid_off = (page_photo(job, picture) for picture in (BACK, SIDE, LID_OFF))
    in_use = [page_photo(job, IN_USE) for _ in range(6)]
    Product.objects.filter(pk=job.product_id).update(side_photos=None)
    note = "Use the photo with the lid off for scene 2, and never its back."
    producer.told(
        note, file_change(2, note), ("set_references", {"scene": 2, "exclude": [back]}), turn()
    )
    assert "owner exclusions" in answer_of("set_references")
    clip = remake(
        producer,
        fake_model,
        2,
        action="Show the mug with its lid off.",
        picks=[
            {"library_item": lid_off, "take": "Copy the lid-off state"},
            *[{"library_item": number, "take": "Copy the hand grip"} for number in in_use],
        ],
    )
    assert clip.picture is not None
    pictures = sent_of(clip)["picture_photos"]
    assert {lid_off, *in_use} <= {
        photo["library_number"] for photo in pictures if photo["tier"] != PAGE_VIEW_TIER
    }
    views = [photo["library_number"] for photo in pictures if photo["tier"] == PAGE_VIEW_TIER]
    assert side in views
    assert back not in [photo["library_number"] for photo in pictures]
    [sent] = watched.broll_sent()
    assert sent["starting_picture"] == file_store.read(clip.picture.file)


# --- make_picture, then set_references ---------------------------------------------------------

MADE_PROMPT = "The mug from picture 1, full of steaming tea, on a plain light background."
MADE_LABEL = "The mug full of steaming tea, from the front."


def test_a_made_picture_is_stored_and_picked_by_the_direct_producer(
    fake_model: FakeModel, producer: ScriptedProducer, watched: Watched
) -> None:
    fake_model.respond("check_made_picture", PASSES)
    fake_model.respond("label_photo", {**LABELLED, "colour": GREEN})
    request = "Show the mug full of tea in scene 2."
    producer.told(
        request,
        file_change(2, request),
        ("make_picture", {"prompt": MADE_PROMPT, "references": [1, 2], "label": MADE_LABEL}),
        turn(),
    )
    made = Job.objects.get().product.library.get(number=3)
    assert answer_of("make_picture").startswith("Made library item 3")
    assert made.label == MADE_LABEL
    front, other = (Job.objects.get().product.library.get(number=n).file for n in (1, 2))
    assert handoffs("make_picture")[-1] == {
        "prompt": MADE_PROMPT,
        "pictures": [front, other],
        "quality": "high",
    }
    clip = remake(
        producer,
        fake_model,
        2,
        action="Steam rises from the full mug.",
        picks=[{"library_item": made.number, "take": "Copy the full mug"}],
    )
    assert clip.sent is not None and clip.picture is not None
    assert [
        p["library_number"] for p in clip.sent["picture_photos"] if p["tier"] != PAGE_VIEW_TIER
    ] == [3]
    assert made.file in handoffs("draw_scene_picture")[-1]["pictures"]
    assert made.number in [ref["library_number"] for ref in sent_of(clip)["picture_photos"]]
    assert len(watched.broll_sent()) == 1


# --- "Go back to the first version of scene 2" -------------------------------------------------


MORE_STEAM = "Let more steam rise from the tea."


@pytest.mark.parametrize(
    "original_has_picture",
    [True, False],
    ids=["archived-starting-picture", "archived-product-only"],
)
def test_going_back_to_the_first_version_of_scene_2_reassembles_and_pays_nothing(
    fake_model: FakeModel, producer: ScriptedProducer, watched: Watched, original_has_picture: bool
) -> None:
    first = newest_clip(2)
    if original_has_picture:
        first.picture = saved_picture(Scene.objects.get(number=2))
        first.save(update_fields=["picture"])
    request = "Make scene 2 again with more steam."
    producer.told(request, file_change(2, request), turn())
    latest_take = remake(producer, fake_model, 2, action=MORE_STEAM)
    assert latest_take.file != first.file
    assert latest_take.picture is not None
    producer.told(
        "Join the version with more steam.", ("assemble_ad", {}), "Here's the more steamy version."
    )
    paid = paid_for()
    footage = (watched.broll_sent(), watched.talking_sent())
    second_ad = ads()[-1]
    assert second_ad.cuts[1]["clip"] == latest_take.pk
    producer.told(
        "Go back to the first version of scene 2.",
        ("use_version", {"scene": 2, "version": 1}),
        "Scene 2 is back to its first version.",
    )
    answer = answer_of("use_version")
    assert answer.startswith("Scene 2 uses v1")
    assert "The ad was assembled again with it" in answer, answer
    assert paid_for() == paid
    assert (watched.broll_sent(), watched.talking_sent()) == footage
    assert not producer.steps.held
    ad = ads()[-1]
    assert ad.version == second_ad.version + 1
    assert Attachment.objects.filter(file=ad.file).exists()
    restored = ProducedItem.objects.get(pk=ad.cuts[1]["clip"])
    assert restored == newest_clip(2)
    assert restored.file == first.file and restored.back_to == 1
    assert (restored.picture is not None) == original_has_picture
    assert ("agent", "Scene 2 is back to its first version.") in watched.owner_saw()


# --- "Show her in five different rooms" --------------------------------------------------------


def test_five_room_choices_reach_their_own_producer_draws(
    fake_model: FakeModel, producer: ScriptedProducer, page_read: str
) -> None:
    save_legacy_ad(ROOMS_PLAN)
    producer.told("Make the presenter.", ("create_person", {}), turn())
    producer.told(
        "Show her in five different rooms.",
        [("set_place", {"scene": number, "new_place": PLACES[number]}) for number in ROOMS],
        turn(),
    )
    assert all(call.answer == "made" for call in calls_of("set_place"))
    rooms = {
        number: Scene.objects.get(number=number).produced.get(kind="scene_room") for number in ROOMS
    }
    portrait = Job.objects.get().produced.get(kind=ProducedItem.Kind.PORTRAIT)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told(
        "Use each scene's own room.",
        [
            draw(
                number,
                picks=[
                    {"picture": room.pk, "take": "Use this setting."},
                    {"person": "presenter", "take": "Use the same person."},
                ],
            )
            for number, room in rooms.items()
        ],
        turn(),
    )
    producer.steps.run_held()
    assert len({room.file for room in rooms.values()}) == len(ROOMS)
    for number, room in rooms.items():
        scene = Scene.objects.get(number=number)
        [start] = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
        assert (start.sent or {})["photos"]
        used = {item["file"] for item in (start.sent or {})["photos"]}
        assert {room.file, portrait.file} <= used
        assert used.isdisjoint({other.file for key, other in rooms.items() if key != number})
        assert Attachment.objects.filter(file=room.file).exists()


# --- An owner attachment: a photo and a small video ---------------------------------------------


def sending(
    api: APIClient,
    session_id: str,
    text: str,
    *,
    photos: list[bytes] = [],  # noqa: B006 (never changed)
    videos: list[bytes] = [],  # noqa: B006 (never changed)
) -> None:
    """The shop owner sends `text` with these photos and videos attached, through the chat;
    the producer's turns are scripted first."""
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {
            "text": text,
            "photos": [
                SimpleUploadedFile(f"photo{n}.png", data, content_type="image/png")
                for n, data in enumerate(photos, 1)
            ],
            "videos": [
                SimpleUploadedFile(f"video{n}.mp4", data, content_type="video/mp4")
                for n, data in enumerate(videos, 1)
            ],
        },
        format="multipart",
    )
    assert sent.status_code == 201, sent.json()


def owner_photo(number: int) -> str:
    """The shop owner's photo `number` as they sent it, in the file store."""
    return (
        Attachment.objects.filter(message__role="user", kind="picture")
        .order_by("message__seq", "position")[number - 1]
        .file
    )


LID_ON = "the mug with its lid on"
LID_MOMENT = {"start": 0.0, "end": 2.5, "happens": "The lid is pressed on.", "on_screen": "A mug."}


def test_an_owner_photo_and_video_enter_the_library_and_are_sent_for_scene_2(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,
    api: APIClient,
    session_id: str,
) -> None:
    job = Job.objects.get()
    photo_number, frame_number = len(library_of(job)) + 1, len(library_of(job)) + 2
    fake_model.respond(
        "watch_video",
        {
            **NOTHING_WATCHED,
            "colour": GREEN,
            "moments": [LID_MOMENT],
            "look_frames": [{**LABELLED, "kind": "state", "colour": GREEN, "second": 1.0}],
        },
    )
    fake_model.respond("label_photo", {**LABELLED, "colour": GREEN, "label": "The mug, lid on."})
    note = "Here's the mug with its lid on, and how the lid goes on. Use them in scene 2."
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": [1, 1]}),
            file_change(2, note),
            ("set_references", {"scene": 2, "piece": {"video": 1, "moment": 1}}),
            "I saved both references.",
        ),
    )
    sending(api, session_id, note, photos=[photo(7)], videos=[piece(3.0)])
    assert "owner photo 1 (chat picture 2) and owner video 1" in str(
        given_to_the_producer(producer_turns() - 3)
    )
    entries = {item.number: item for item in library_of(job)}
    raw = owner_photo(1)
    assert entries[photo_number].source == OwnerPhoto(original=raw)
    assert entries[photo_number].file != raw
    [drawn] = handoffs("make_reference_photo_picture")
    assert drawn == {"prompt": clean_photo_of(LID_ON), "pictures": [raw]}
    assert handoffs("label_photo")[-1]["shows"] == LID_ON
    assert LID_ON in [each["keep"] for each in handoffs("check_cut_out")]
    assert "Code changed: owner video 1 was named twice and went in once." in answer_of(
        "add_to_library"
    )
    [video] = job.product.videos.all()
    assert entries[frame_number].source == LookFrame(video=video.position, second=1.0)
    assert "Video moment: video 1, moment 1" in answer_of("set_references")
    clip = remake(
        producer, fake_model, 2, action="Copy how the lid closes.", examples=[photo_number]
    )
    [asked] = watched.broll_sent()
    assert clip.picture is None
    assert asked["example_pictures"] == [file_store.read(entries[photo_number].file)]
    [piece_sent] = asked["reference_videos"]
    assert (piece_sent["start"], piece_sent["end"]) == (0.0, 2.5)
    assert ("notice", "Thanks, I have your 1 photo and 1 video.") in watched.owner_saw()


def test_an_attachment_named_wrongly_is_refused_and_nothing_is_added(
    producer: ScriptedProducer, watched: Watched
) -> None:
    before = len(library_of(Job.objects.get()))

    producer.told(
        "Use my photo.",
        ("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": []}),
        "I don't see a photo: could you attach it?",
    )

    assert answer_of("add_to_library") == (
        "Refused: the chat has no owner photo and no owner video. Nothing was done."
    )
    assert len(library_of(Job.objects.get())) == before
    assert watched.paid_for() == []


def test_a_video_watched_with_no_look_frame_is_added_for_its_moments(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,
    api: APIClient,
    session_id: str,
) -> None:
    before = len(library_of(Job.objects.get()))
    fake_model.respond("watch_video", {**NOTHING_WATCHED, "colour": GREEN, "moments": [LID_MOMENT]})
    fake_model.respond(
        "produce",
        *scripted_turns(("add_to_library", {"photos": [], "videos": [2]}), "It's in."),
    )

    sending(api, session_id, "How the lid goes on.", videos=[piece(2.0), piece(3.0)])

    # Only the video named was kept: the second one sent.
    (video,) = Job.objects.get().product.videos.all()
    assert file_store.read(video.file) == piece(3.0)
    call = calls_of("add_to_library")[-1]
    assert call.answer == "made"
    assert (
        f"Owner video 2: their video is page video {video.position}, watched: moments 1 to 1"
        in (call.result)
    )
    assert len(library_of(Job.objects.get())) == before
    kept = "Thanks, I have your 1 video."
    assert ("notice", kept) in watched.owner_saw()
    assert level_of(kept) == ["info"]


def test_a_video_that_cant_be_read_is_said_in_red_and_nothing_is_added(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,
    api: APIClient,
    session_id: str,
) -> None:
    before = len(library_of(Job.objects.get()))
    fake_model.respond(
        "produce",
        *scripted_turns(("add_to_library", {"photos": [], "videos": [1]}), "It didn't play."),
    )

    sending(api, session_id, "How the lid goes on.", videos=[b"not a video"])

    call = calls_of("add_to_library")[-1]
    assert call.answer == "cant"
    assert call.result.startswith("Failed: nothing was added to the library.")
    unreadable = (
        "Your first video couldn't be opened, so nothing from it was kept. "
        "I'm carrying on without it."
    )
    assert f"Owner video 1: owner notice: {unreadable}" in call.result
    assert ("notice", unreadable) in watched.owner_saw()
    assert level_of(unreadable) == ["info"]
    assert len(library_of(Job.objects.get())) == before
    assert not Job.objects.get().product.videos.exists()
    assert watched.paid_for() == []


def test_a_photo_whose_clean_picture_keeps_failing_is_said_in_red_and_nothing_is_added(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,
    api: APIClient,
    session_id: str,
) -> None:
    before = len(library_of(Job.objects.get()))
    fake_model.respond(
        "check_cut_out",
        failing("A hand is still in it."),
        failing("The lid is changed."),
        failing("The handle is missing."),
    )
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": []}),
            # Asked again the same: the tries are replayed from their records.
            ("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": []}),
            "It didn't come out.",
        ),
    )

    sending(api, session_id, "The lid on.", photos=[photo(7)])

    # Drawn once and redrawn twice, each try checked; none kept, the raw photo neither.
    assert len(handoffs("make_reference_photo_picture")) == 3
    assert [call.answer for call in calls_of("add_to_library")] == ["cant", "cant"]
    call = calls_of("add_to_library")[-1]
    assert call.result.startswith("Failed: nothing was added to the library.")
    assert (
        "Owner photo 1: their photo isn't in the library: all 3 tries failed (A hand is still "
        "in it. The lid is changed. The handle is missing.)."
    ) in call.result
    told = "I couldn't make a usable picture from a photo you sent, so I'm going on without it."
    # Said once, in plain words, though asked twice.
    assert watched.owner_saw().count(("notice", told)) == 1
    assert level_of(told) == ["info"]
    assert len(library_of(Job.objects.get())) == before
    assert LID_ON not in [each.get("shows") for each in handoffs("label_photo")]


BLOCKED = BlockedBySafetyFilter("content_policy_violation")


@pytest.mark.parametrize(
    ("answers", "red"),
    [
        (
            [BLOCKED, CUT_OUT_OK],
            "The AI model's safety filter refused to look at the shop owner's photo, so the "
            f"clean picture of {LID_ON} was checked without it.",
        ),
        (
            [BLOCKED, BLOCKED],
            "The AI model's safety filter refused to look at the clean picture of "
            f"{LID_ON}, so it is kept unchecked.",
        ),
    ],
)
def test_a_clean_picture_the_checks_filter_refuses_is_kept_and_said_in_red(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,
    api: APIClient,
    session_id: str,
    answers: list[Any],
    red: str,
) -> None:
    fake_model.respond("check_cut_out", *answers)
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": []}),
            "It's in.",
        ),
    )

    sending(api, session_id, "The lid on.", photos=[photo(7)])

    assert calls_of("add_to_library")[-1].answer == "made"
    # Recorded in red for the developer; the shop owner's chat isn't told (spec #272).
    assert ("problem", red) in watched.recorded()
    assert ("notice", red) not in watched.owner_saw()
    assert level_of(red) == ["problem"]


@pytest.mark.parametrize(
    ("asked", "result", "kind"),
    [
        (
            {"photos": [], "videos": []},
            "No photo or video was named, so nothing was added.",
            "made",
        ),
        (
            {"photos": [{"photo": 1, "shows": " "}], "videos": []},
            "Refused: say what each photo shows. Nothing was done.",
            "cant",
        ),
    ],
)
def test_empty_or_incomplete_attachment_choices_do_not_change_the_library(
    fake_model: FakeModel,
    watched: Watched,
    api: APIClient,
    session_id: str,
    asked: dict[str, Any],
    result: str,
    kind: str,
) -> None:
    before = len(library_of(Job.objects.get()))
    fake_model.respond("produce", *scripted_turns(("add_to_library", asked), "I see."))

    sending(api, session_id, "The lid on.", photos=[photo(7)])

    call = calls_of("add_to_library")[-1]
    assert (call.result, call.answer) == (result, kind)
    assert len(library_of(Job.objects.get())) == before
    assert watched.paid_for() == []


def test_an_attachment_named_twice_is_added_once_with_the_last_description(
    producer: ScriptedProducer, page_read: str
) -> None:
    producer.told(
        "Use the mug with the lid on.",
        (
            "add_to_library",
            {
                "photos": [{"photo": 1, "shows": "The lid alone"}, {"photo": 1, "shows": LID_ON}],
                "videos": [],
            },
        ),
        "It's saved for the ad.",
        photos=[("lid.png", photo(7))],
    )

    answer = answer_of("add_to_library")
    assert "Code changed: owner photo 1 was named twice and went in once." in answer
    assert "use file_scene_change before drawing or filming." not in answer
    assert Job.objects.get().product.library.filter(source__came_from="owner_photo").count() == 1
    (drawn,) = handoffs("make_reference_photo_picture")
    assert drawn["prompt"] == clean_photo_of(LID_ON)


def test_an_empty_library_call_still_requires_a_product_page(producer: ScriptedProducer) -> None:
    producer.told(
        "I have no files yet.",
        ("add_to_library", {"photos": [], "videos": []}),
        "Send a product page first.",
    )
    assert answer_of("add_to_library") == (
        "Refused: the product page hasn't been read yet, and their files go into its library. "
        "Nothing was done."
    )
    assert not Job.objects.exists()


def test_an_empty_library_call_leaves_the_ideas_card_open_for_an_idle_ad(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    from .test_plan_card import CARD, _answer, _card_shown, _the_card

    _card_shown(producer, product_page_url)
    producer.fake_model.respond("produce", turn(says="On it."))
    assert (
        _answer(api, session_id, _the_card(api, session_id)["id"], use_picks=True).status_code
        == 201
    )
    first = Job.objects.get(session_id=session_id)
    music = first.produced.create(kind=ProducedItem.Kind.MUSIC, file="music.mp3", version=1)
    long_ago = timezone.now() - timedelta(minutes=31)
    ProducedItem.objects.filter(pk=music.pk).update(created_at=long_ago)
    ToolCall.objects.filter(job=first).update(finished_at=long_ago)
    producer.told("Show more ideas.", turn(calls=[("show_plan_card", CARD)]))
    newer = PlanCard.objects.filter(session_id=session_id).latest("id")
    assert newer.replaced_at is None

    producer.told(
        "I have no new files.",
        ("add_to_library", {"photos": [], "videos": []}),
        "We can keep the current library.",
    )

    call = calls_of("add_to_library")[-1]
    assert (call.answer, call.result) == (
        "made",
        "No photo or video was named, so nothing was added.",
    )
    assert call.job_id is None
    newer.refresh_from_db()
    assert newer.replaced_at is None


def test_an_attachment_can_join_the_product_library_before_any_ad_is_planned(
    producer: ScriptedProducer, page_read: str
) -> None:
    producer.told(
        "Use this one too.",
        ("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": []}),
        "It's saved for the ad.",
        photos=[("lid.png", photo(7))],
    )

    assert not answer_of("add_to_library").startswith("Refused:")
    assert Job.objects.get().product.library.filter(source__came_from="owner_photo").exists()
    assert not Scene.objects.exists()
    assert "make_broll_clip" not in paid_for()


def test_the_owner_can_add_one_selected_product_photo_to_a_planned_ad(
    producer: ScriptedProducer, watched: Watched
) -> None:
    job = Job.objects.get()
    prior = list(job.product.photos.values_list("file", flat=True))
    first_cuts = list(watched.ad.cuts)

    producer.told(
        "Add only the second picture as a new product photo.",
        ("use_photos", {"photos": [{"photo": 2, "shows": "the product"}]}),
        "The selected product photo is in your library.",
        photos=[("other.png", photo(6)), ("product.png", photo(7))],
    )

    assert "Added 1" in answer_of("use_photos")
    added = list(job.product.photos.exclude(file__in=prior))
    assert len(added) == 1 and file_store.read(added[0].file) == photo(7)
    assert set(prior).issubset(job.product.photos.values_list("file", flat=True))
    watched.ad.refresh_from_db()
    assert watched.ad.cuts == first_cuts
