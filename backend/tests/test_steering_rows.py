"""Whole-build check B (spec #247 Testing Decisions; ticket #265): the steering rows. The shop
owner steers an ad already shown in words, and the producer, faked and scripted per row
(the `producer` fixture), makes the tool calls the row needs. Each row checks what the
tools were told and answered, what the shop owner saw in the chat, what the fake video API
was sent, and the reply describing the change. Every model is faked at the gateway; the
clips are real tiny videos."""

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import Sum
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from chat.models import Attachment
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import plan_edits
from jobs.library import PAGE_VIEW_TIER, LookFrame, OwnerPhoto, library_of
from jobs.models import Job, ProducedItem, Product, Scene
from jobs.notices import warnings_for_ad
from jobs.reference_photos import clean_photo_of

from .conftest import (
    CUT_OUT_OK,
    LABELLED,
    NO_CHOICES,
    NOTHING_WATCHED,
    HeldSteps,
    ScriptedProducer,
    chat,
    facts_ok,
    given_to_the_producer,
    handoffs,
    paid_for,
    photo,
    producer_turns,
    recorded,
    scripted_turns,
)
from .legacy_ads import archived_broll_checked  # noqa: F401
from .library_photos import label, page_photo
from .scene_script import script_scene_agents
from .sent_lists import piece
from .test_make_picture import PASSES
from .test_producer_broll import assemble_through_the_chat, checked  # noqa: F401 (a fixture)
from .test_producer_fixes import shown  # noqa: F401 (a fixture)
from .test_producer_person_and_room import PLACES, ROOMS, five_shown  # noqa: F401
from .test_producer_plan_edits import SHOWS_1, SHOWS_3
from .test_product_only import failing
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

AS_BROLL = {
    "kind": "broll",
    "kind_why": "A close view cannot be shown at arm’s length.",
    "broll_kind": "showcase",
    "person_shown": "no face",
    "usage": None,
    "result": None,
}
LINE_1 = "Meet the Stoneware Mug, hand-thrown by Kiln and Co today every single day."
LINE_3 = "Yours today for just $24.00, from Kiln and Co online every single day."
# The last line keeps saying the brand (Julian, Nov 8 2026).
SHORT_3 = "Get your mug today for $24.00 from Kiln & Co right now."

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
    shown: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> Watched:
    """The three-scene ad (scenes 1 and 3 her talking, scene 2 the mug) shown, watched."""
    return Watched(fake_model, api, session_id)


def sent_of(clip: ProducedItem) -> dict[str, Any]:
    """The sent list kept on `clip`."""
    sent: dict[str, Any] | None = clip.sent
    assert sent is not None
    return sent


def sent_pictures(clip: ProducedItem) -> list[bytes]:
    """The pictures a clip's sent list names, as files."""
    return [file_store.read(picture["file"]) for picture in sent_of(clip)["pictures"]]


def newest_clip(scene: int) -> ProducedItem:
    clip = ProducedItem.objects.filter(kind="clip", scene__number=scene).order_by("version").last()
    assert clip is not None
    return clip


# --- "Make every scene B-roll" -----------------------------------------------------------------


def test_make_every_legacy_scene_broll_accepts_the_opening_and_the_end(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    archived_broll_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    assemble_through_the_chat(fake_model, steps, say)
    watched = Watched(fake_model, api, session_id)
    said = "The opening and the last scene will show the product."
    producer.told(
        "Make every scene B-roll.",
        [
            ("edit_scene", {"scene": 1, "line": LINE_1, "shows": SHOWS_1, **AS_BROLL}),
            (
                "edit_scene",
                {
                    "scene": 3,
                    "line": Scene.objects.get(number=3).line,
                    "shows": SHOWS_3,
                    **AS_BROLL,
                },
            ),
        ],
        said,
    )
    assert [(asked["scene"], asked["shows"]) for asked in told("edit_scene")] == [
        (1, SHOWS_1),
        (3, SHOWS_3),
    ]
    first, third = [" ".join(call.result.split()) for call in calls_of("edit_scene")]
    assert "Refused:" not in first
    assert "Refused:" not in third
    assert list(Scene.objects.order_by("number").values_list("kind", flat=True)) == [
        "broll",
        "broll",
        "broll",
    ]
    assert Scene.objects.get(number=1).shows == SHOWS_1
    assert Scene.objects.get(number=3).shows == SHOWS_3
    assert watched.broll_sent() == []
    assert watched.talking_sent() == []
    assert watched.paid_for() == []
    assert ads()[-1].version == watched.ad.version
    assert ("agent", said) in watched.owner_saw()


# --- "Scene 2 is boring" -----------------------------------------------------------------------

LIVELIER = "Her hand swirls the tea in the mug, then lifts it up towards the light."


def test_a_boring_scene_gets_a_new_action_and_one_new_clip(
    fake_model: FakeModel, producer: ScriptedProducer, watched: Watched
) -> None:
    from .test_scene_agent_changes import change

    fake_model.respond("fact_check", facts_ok(2))
    fake_model.respond(
        "scene_agent", turn(calls=[change(shows=LIVELIER)]), turn(calls=[change(shows=LIVELIER)])
    )
    script_scene_agents(fake_model)
    producer.told(
        "Scene 2 is boring.",
        (
            "pass_note",
            {
                "scenes": [
                    {
                        "scene": 2,
                        "instruction": LIVELIER,
                        "quotes": ["Scene 2 is boring."],
                    }
                ]
            },
        ),
    )
    producer.woken(("assemble_ad", {}), "Scene 2 has a livelier action now.")

    # One new clip, the scene's alone, sent its new action through the first-send writer.
    (asked,) = watched.broll_sent()
    clip = newest_clip(2)
    assert asked["example_pictures"] == sent_pictures(clip)
    assert asked["prompt"] == sent_of(clip)["prompt"]
    assert LIVELIER in str(handoffs("scene_agent")[-1])
    assert not handoffs("write_first_send_prompt")
    assert watched.talking_sent() == []
    assert watched.paid_for().count("make_broll_clip") == 1
    ad = watched.new_ad()
    assert [cut["clip"] for cut in ad.cuts] == [
        watched.ad.cuts[0]["clip"],
        clip.pk,
        watched.ad.cuts[2]["clip"],
    ]
    assert "cost" not in answer_of("assemble_ad").lower()
    watched.told_the_change("Scene 2 has a livelier action now.", ad)


# --- "Make it shorter" -------------------------------------------------------------------------


def test_make_it_shorter_refilms_only_where_the_line_changed(
    fake_model: FakeModel, producer: ScriptedProducer, watched: Watched
) -> None:
    closing = plan_edits.scene_plan(Scene.objects.get(number=3)).model_dump()
    assert len(SHORT_3) < len(closing["line"])
    new_plan = {**closing, "line": SHORT_3}
    fake_model.respond("fact_check", facts_ok(3))
    producer.told(
        "Make it shorter.",
        ("edit_scene", {"scene": 3, "scene_plan": new_plan}),
        ("run_planning_checks", NO_CHOICES),
        "The shorter line is checked.",
    )
    assert told("edit_scene") == [{"scene": 3, "scene_plan": new_plan}]
    assert "clip" in answer_of("edit_scene") and "stale" in answer_of("edit_scene")
    script_scene_agents(fake_model)
    producer.told(
        "Make it shorter.",
        (
            "start_scene_agent",
            {"scene": 3, "instruction": "Use the shorter line.", "quotes": ["Make it shorter."]},
        ),
    )
    producer.woken(("assemble_ad", {}), "The last line is shorter now.")
    assert watched.paid_for().count("make_broll_clip") == 1
    assert watched.paid_for().count("transcribe_line") == 1
    assert "speak_line" not in watched.paid_for()
    assert len(watched.broll_sent()) == 1
    ad = watched.new_ad()
    assert ad.cuts[:2] == watched.ad.cuts[:2]
    assert ad.cuts[2]["clip"] == newest_clip(3).pk
    assert ad.seconds is not None and watched.ad.seconds is not None
    assert SHORT_3 in sent_of(newest_clip(3))["prompt"]
    assert "cost" not in answer_of("assemble_ad").lower()
    watched.told_the_change("The last line is shorter now.", ad)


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

ANOTHER_AD = "That's another product: start a new ad for that, with the New session button."


def test_another_product_is_answered_start_a_new_ad_for_that(
    producer: ScriptedProducer, watched: Watched, page_read: str, httpserver: HTTPServer
) -> None:
    other = httpserver.url_for("/products/teapot")
    httpserver.expect_request("/products/teapot").respond_with_data(
        f'<html><head><link rel="canonical" href="{other}"></head>'
        "<body><h1>Glass Teapot</h1></body></html>",
        content_type="text/html",
    )

    producer.told(
        f"Now do my other product: {other}",
        ("read_page", {"link": other, "target_seconds": None}),
        ANOTHER_AD,
    )

    assert told("read_page")[-1] == {"link": other, "target_seconds": None}
    call = calls_of("read_page")[-1]
    assert call.answer == "cant"
    assert "start a new ad for that" in call.result
    assert watched.owner_saw() == [("agent", ANOTHER_AD)]
    assert Job.objects.get().product.product_url == page_read
    assert watched.paid_for() == []
    assert (watched.broll_sent(), watched.talking_sent()) == ([], [])
    assert ads()[-1] == watched.ad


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
    # The page gained these photos after the side picker was asked for the ad's first
    # pictures; ask it again, so its sides (the page views since #525) include them.
    Product.objects.filter(pk=job.product_id).update(side_photos=None)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(
            calls=[
                (
                    "draw_starting_picture",
                    {
                        **PICTURE_FORM,
                        "picks": [
                            {"item": lid_off, "take": "Copy the lid-off state"},
                            *[{"item": number, "take": "Copy the hand grip"} for number in in_use],
                        ],
                    },
                )
            ]
        ),
        turn(calls=[("film", FILM)]),
    )
    note = "Use the photo with the lid off for scene 2, and never its back."
    producer.told(
        note,
        ("set_references", {"scene": 2, "exclude": [back]}),
        (
            "pass_note",
            {"scenes": [{"scene": 2, "instruction": "Use the lid-off view.", "quotes": [note]}]},
        ),
    )
    assert "owner exclusions" in answer_of("set_references")
    producer.woken(("assemble_ad", {}), "Scene 2 shows the mug with its lid off now.")
    clip = newest_clip(2)
    assert clip.picture is not None and clip.sent is not None
    # The agent's picks are tier 2; the page views code added beside them are tier 4 (#520).
    sent = clip.sent["picture_photos"]
    picked = [photo["library_number"] for photo in sent if photo["tier"] != PAGE_VIEW_TIER]
    assert picked == [lid_off, *in_use]
    assert back not in picked and side not in picked
    # The excluded photo never reaches the judge, even as a page view; the other side does.
    views = [photo["library_number"] for photo in sent if photo["tier"] == PAGE_VIEW_TIER]
    assert side in views and back not in views
    (asked,) = watched.broll_sent()
    assert asked["example_pictures"] == []
    assert asked["starting_picture"] == file_store.read(clip.picture.file)
    assert not any("left out" in text for _, text in watched.owner_saw())
    ad = watched.new_ad()
    assert ad.cuts[1]["clip"] == clip.pk
    assert "cost" not in answer_of("assemble_ad").lower()
    watched.told_the_change("Scene 2 shows the mug with its lid off now.", ad)


# --- make_picture, then set_references ---------------------------------------------------------

MADE_PROMPT = "The mug from picture 1, full of steaming tea, on a plain light background."
MADE_LABEL = "The mug full of steaming tea, from the front."


def test_a_made_picture_is_stored_and_picked_by_the_scene_agent(
    fake_model: FakeModel, producer: ScriptedProducer, watched: Watched
) -> None:
    fake_model.respond("check_made_picture", PASSES)
    # Labelled in the ad's colour, so it goes as it was made, not recoloured.
    fake_model.respond("label_photo", {**LABELLED, "colour": GREEN})
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(
            calls=[
                (
                    "draw_starting_picture",
                    {
                        **PICTURE_FORM,
                        "picks": [{"item": 3, "take": "Copy this result"}],
                    },
                )
            ]
        ),
        turn(calls=[("film", FILM)]),
    )
    producer.told(
        "Show the mug full of tea in scene 2.",
        ("make_picture", {"prompt": MADE_PROMPT, "references": [1, 2], "label": MADE_LABEL}),
        (
            "pass_note",
            {
                "scenes": [
                    {
                        "scene": 2,
                        "instruction": "Show the result picture.",
                        "quotes": ["Show the mug full of tea in scene 2."],
                    }
                ]
            },
        ),
    )
    # The picture tool was told the prompt and the references, and stored item 3 with the
    # producer's label, drawn from items 1 and 2.
    made = Job.objects.get().product.library.get(number=3)
    assert answer_of("make_picture").startswith("Made library item 3")
    assert made.label == MADE_LABEL
    front, other = (Job.objects.get().product.library.get(number=n).file for n in (1, 2))
    assert handoffs("make_picture")[-1] == {
        "prompt": MADE_PROMPT,
        "pictures": [front, other],
        "quality": "high",
    }
    producer.woken(("assemble_ad", {}), "Scene 2 ends on the mug full of tea now.")

    clip = newest_clip(2)
    assert clip.sent is not None and clip.picture is not None
    assert [
        p["library_number"] for p in clip.sent["picture_photos"] if p["tier"] != PAGE_VIEW_TIER
    ] == [3]
    assert made.file in handoffs("draw_scene_picture")[-1]["pictures"]
    (asked,) = watched.broll_sent()
    assert asked["example_pictures"] == []
    assert asked["starting_picture"] == file_store.read(clip.picture.file)
    assert watched.paid_for()[:3] == ["make_picture", "check_made_picture", "label_photo"]
    ad = watched.new_ad()
    assert ad.cuts[1]["clip"] == clip.pk
    assert "cost" not in answer_of("assemble_ad").lower()
    watched.told_the_change("Scene 2 ends on the mug full of tea now.", ad)


# --- "Go back to the first version of scene 2" -------------------------------------------------


MORE_STEAM = "Let more steam rise from the tea."


def test_going_back_to_the_first_version_of_scene_2_reassembles_and_pays_nothing(
    fake_model: FakeModel, producer: ScriptedProducer, watched: Watched
) -> None:
    first = newest_clip(2)
    script_scene_agents(fake_model)
    producer.told(
        "Make scene 2 again with more steam.",
        (
            "pass_note",
            {
                "scenes": [
                    {
                        "scene": 2,
                        "instruction": MORE_STEAM,
                        "quotes": ["Make scene 2 again with more steam."],
                    }
                ]
            },
        ),
    )
    producer.woken(("assemble_ad", {}), "Scene 2 has more steam now.")
    assert newest_clip(2).pk != first.pk
    paid, broll, talking = (
        len(paid_for()),
        len(fake_model.broll_clips_asked),
        len(fake_model.clips_asked),
    )
    second_ad = ads()[-1]

    producer.told(
        "Go back to the first version of scene 2.",
        ("use_version", {"scene": 2, "version": 1}),
        "Scene 2 is back to its first version.",
    )

    assert told("use_version") == [{"scene": 2, "version": 1}]
    answer = answer_of("use_version")
    assert answer.startswith("Scene 2 uses v1")
    assert "without making it again" in answer
    assert answer.endswith("Tell them in one line what changed.")
    # Nothing made, sent or paid for; the ad assembled again with the first clip.
    assert len(paid_for()) == paid
    assert (len(fake_model.broll_clips_asked), len(fake_model.clips_asked)) == (broll, talking)
    assert producer.steps.held == []
    ad = ads()[-1]
    assert ad.version == second_ad.version + 1
    assert Attachment.objects.filter(file=ad.file).exists()
    assert ProducedItem.objects.get(pk=ad.cuts[1]["clip"]).file == first.file
    assert ("agent", "Scene 2 is back to its first version.") in (watched.owner_saw())


# --- "Show her in five different rooms" --------------------------------------------------------


def test_five_different_rooms(
    fake_model: FakeModel,
    five_shown: ProducedItem,  # noqa: F811
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
) -> None:
    watching = Watched(fake_model, api, session_id)
    script_scene_agents(fake_model, scenes=len(ROOMS))
    producer.told(
        "Show her in five different rooms.",
        [("set_place", {"scene": n, "new_place": PLACES[n]}) for n in ROOMS],
        (
            "pass_note",
            {
                "scenes": [
                    {
                        "scene": n,
                        "instruction": "Use this scene's own room.",
                        "quotes": ["Show her in five different rooms."],
                    }
                    for n in ROOMS
                ]
            },
        ),
    )
    assert [(asked["scene"], asked["new_place"]) for asked in told("set_place")] == [
        (n, PLACES[n]) for n in ROOMS
    ]
    for call in calls_of("set_place"):
        assert "starting picture and clip are stale now" in call.result
    for _ in ROOMS[:-1]:
        producer.finished_meanwhile()
    producer.woken(("assemble_ad", {}), "She's in five different rooms now.")

    # Five rooms and five pictures of her in them, each shown; five B-roll clips, each
    # sent the presenter in its own scene's room.
    assert watching.paid_for()[:10] == ["make_scene_person_in_room", "make_scene_room"] * 5
    sent = watching.broll_sent()
    assert len(sent) == 5
    rooms = set()
    for asked, number in zip(sent, ROOMS, strict=True):
        scene = Scene.objects.get(number=number)
        assert scene.saved_person_in_shot is True
        room = scene.produced.get(kind="scene_room")
        rooms.add(room.file)
        person = scene.produced.get(kind="scene_person_in_room")
        assert Attachment.objects.filter(file=person.file).exists()
        clip = newest_clip(number)
        assert asked["example_pictures"] == sent_pictures(clip)
        assert clip.picture is not None and clip.picture.sent is not None
        drawn_from = [photo["file"] for photo in clip.picture.sent["photos"]]
        # Her talking is drawn from her portrait and its own room alone; anything else from
        # the picture of her in its own room.
        if scene.kind == Scene.Kind.TALKING:
            assert room.file in drawn_from
        else:
            assert person.file in drawn_from
        assert asked["starting_picture"] == file_store.read(clip.picture.file)
    assert len(rooms) == len(ROOMS)
    assert watching.talking_sent() == []
    ad = watching.new_ad()
    assert ad.cuts[0] == five_shown.cuts[0]
    assert "cost" not in answer_of("assemble_ad").lower()
    watching.told_the_change("She's in five different rooms now.", ad)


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
        "scene_agent",
        turn(calls=[("look_at_library", {"item": None, "video": 1, "moment": 1})]),
        turn(
            calls=[
                (
                    "draw_starting_picture",
                    {
                        **PICTURE_FORM,
                        "picks": [{"item": photo_number, "take": "Copy the lid-on state"}],
                    },
                )
            ]
        ),
        turn(calls=[("film", {"form": {**FILM["form"], "video_for": "Copy how the lid closes"}})]),
    )
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("add_to_library", {"photos": [{"photo": 1, "shows": LID_ON}], "videos": [1]}),
            ("set_references", {"scene": 2, "piece": {"video": 1, "moment": 1}}),
            (
                "pass_note",
                {
                    "scenes": [
                        {
                            "scene": 2,
                            "instruction": "Use the owner's lid-on photo and lid-closing movement.",
                            "quotes": [note],
                        }
                    ]
                },
            ),
        ),
    )
    sending(
        api,
        session_id,
        "Here's the mug with its lid on, and how the lid goes on. Use them in scene 2.",
        photos=[photo(7)],
        videos=[piece(3.0)],
    )
    assert fake_model.left("produce") == 0
    # The producer read them numbered, as the tool takes them.
    assert "[Attached 1 picture and 1 video: owner photo 1 and owner video 1]" in str(
        given_to_the_producer(producer_turns() - 3)
    )

    # The photo is in the library as the clean picture of what it shows, drawn from it once
    # and labelled, never as sent; the video kept, watched and its look frame added.
    assert told("add_to_library") == [{"photos": [{"photo": 1, "shows": LID_ON}], "videos": [1]}]
    entries = {item.number: item for item in library_of(job)}
    raw = owner_photo(1)
    assert entries[photo_number].source == OwnerPhoto(original=raw)
    (drawn,) = handoffs("make_reference_photo_picture")
    assert drawn == {"prompt": clean_photo_of(LID_ON), "pictures": [raw]}
    assert entries[photo_number].file != raw
    assert handoffs("label_photo")[-1]["shows"] == LID_ON
    # Its clean picture was checked as keeping only what it shows.
    assert LID_ON in [each["keep"] for each in handoffs("check_cut_out")]
    (video,) = job.product.videos.all()
    assert entries[frame_number].source == LookFrame(video=video.position, second=1.0)
    answer = answer_of("add_to_library")
    assert f"Owner photo 1: their photo is library item {photo_number}" in answer
    assert (
        f"Owner video 1: their video is page video {video.position}, watched: moments 1 to 1"
        in answer
    )
    assert "Video moment: video 1, moment 1" in answer_of("set_references")
    producer.woken(("assemble_ad", {}), "Scene 2 uses your photo and video now.")

    # The clip was sent the photo in tier 2 and the piece from the video's moment.
    clip = newest_clip(2)
    (asked,) = watched.broll_sent()
    assert clip.picture is not None
    assert asked["example_pictures"] == [file_store.read(clip.picture.file)]
    assert entries[photo_number].file in handoffs("draw_scene_picture")[-1]["pictures"]
    assert raw not in handoffs("draw_scene_picture")[-1]["pictures"]
    ((piece_sent),) = asked["reference_videos"]
    assert (piece_sent["start"], piece_sent["end"]) == (0.0, 2.5)
    # The shop owner was thanked for the photo and the video they sent, the producer's line
    # and the new ad.
    saw = watched.owner_saw()
    assert ("notice", "Thanks, I have your 1 photo and 1 video.") in saw
    ad = watched.new_ad()
    assert ad.cuts[1]["clip"] == clip.pk
    assert "cost" not in answer_of("assemble_ad").lower()
    watched.told_the_change("Scene 2 uses your photo and video now.", ad)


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
    ("asked", "refused"),
    [
        ({"photos": [], "videos": []}, "name at least one of the shop owner's photos or videos."),
        (
            {
                "photos": [{"photo": 1, "shows": LID_ON}, {"photo": 1, "shows": LID_ON}],
                "videos": [],
            },
            "name each photo and video once.",
        ),
        ({"photos": [{"photo": 1, "shows": " "}], "videos": []}, "say what each photo shows."),
    ],
)
def test_an_attachment_asked_for_wrongly_is_refused_and_nothing_is_added(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    watched: Watched,
    api: APIClient,
    session_id: str,
    asked: dict[str, Any],
    refused: str,
) -> None:
    before = len(library_of(Job.objects.get()))
    fake_model.respond("produce", *scripted_turns(("add_to_library", asked), "Sorry."))

    sending(api, session_id, "The lid on.", photos=[photo(7)])

    assert answer_of("add_to_library") == f"Refused: {refused} Nothing was done."
    assert len(library_of(Job.objects.get())) == before
    assert watched.paid_for() == []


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
