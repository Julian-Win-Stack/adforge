"""make_picture (spec #247 point 5, Julian Q11): the producer makes a picture from its own
prompt with library items as references; the picture is checked once, as a cut-out is, and
stored as a new library item with the label the producer gives, so a drawn or combined
picture is a reference like any other. A failed check, a safety refusal or a refusal for
money comes back as the tool's answer with the reason, and the shop owner is never asked.
Driven through the chat: the owner's first message reads the page (the picker keeps two
photos, items 1 and 2), then the producer, faked and scripted at the gateway, makes the
picture; every other model is faked at the gateway too."""

import logging
from collections.abc import Callable, Sequence
from typing import Any

import pytest
from django.db.models.signals import pre_save
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from agents.tasks import restart_dead_producers
from chat.models import Message
from gateway import gateway
from gateway.fake import FakeModel, meanwhile, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Picture, PictureQuality, RefusedForMoney
from jobs import cut_out
from jobs.library import Made, OwnerPart, PictureLabel, ProductOnly, add_to_library, library_of
from jobs.library_items import library_text
from jobs.models import Job, LibraryItem, Scene
from jobs.notices import warnings_for_ad

from .conftest import LABELLED, HeldSteps, handoffs, photo
from .test_picker_labels import LABELS, labelled_page  # noqa: F401 (a fixture)
from .test_producer_restarts import (
    WorkerStopped,
    the_producer_died,
    the_worker_stops,
    times_paid_for,
)
from .test_product_only import SIDE_ON_A_SHELF, first_message

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

Say = Callable[..., None]

FRONT = next(picked for picked in LABELS if picked["picture"] == "I8")
BACK = next(picked for picked in LABELS if picked["picture"] == "I101")

PROMPT = (
    "One photo with the bottle twice, side by side on a plain grey background: on the left "
    "from the front as in picture 1, on the right from the back as in picture 2."
)
LABEL = "The amber bottle from the front and from the back, side by side."

PASSES: dict[str, Any] = {
    "references_show": "The bottle from the front, and from the back with its label.",
    "picture_shows": "The bottle twice, front and back, unchanged, on plain grey.",
    "verdict": "pass",
    "problem": None,
}


def fails(problem: str) -> dict[str, Any]:
    return {**PASSES, "verdict": "fail", "problem": problem}


def making(
    fake_model: FakeModel,
    say: Say,
    *,
    references: list[int],
    prompt: str = PROMPT,
    standalone: bool = False,
) -> ToolCall:
    """The owner asks for the picture and the producer calls make_picture: gives the call."""
    request = "Make one picture of the bottle from the front and the back."
    arguments = {"prompt": prompt, "references": references, "label": LABEL}
    if standalone:
        arguments["standalone_request"] = request
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", arguments)]),
        turn(says="I made it."),
    )
    say(request)
    return ToolCall.objects.filter(tool="make_picture").latest("id")


def asked(purpose: str) -> list[ModelCall]:
    return list(ModelCall.objects.filter(purpose=purpose).order_by("id"))


def test_an_owner_photo_can_make_a_picture_in_chat_without_starting_an_ad(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Say
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": PROMPT, "chat_pictures": [1], "label": LABEL})]),
        turn(says="Here's your picture."),
    )

    say("Please make a picture of this bottle on a grey background.", ("bottle.png", photo(81)))

    conversation = api.get(f"/api/sessions/{session_id}/messages/").json()
    start, made = [each["attachments"][0] for each in conversation if each["attachments"]]
    assert start["kind"] == made["kind"] == "picture"
    assert start["url"] != made["url"]
    assert not Job.objects.exists()
    assert fake_model.picture_qualities == ["medium"]
    assert fake_model.edits_asked == [("make_picture", "1152x2048")]
    (drawing,) = asked("make_picture")
    assert drawing.handoff["quality"] == "medium"
    assert str(drawing.session_id) == session_id and drawing.job_id is None
    assert [file_store.url(key) for key in drawing.handoff["pictures"]] == [start["url"]]
    assert drawing.output is not None and file_store.url(drawing.output["file"]) == made["url"]
    assert "Chat picture 1: owner photo 1" in handoffs("produce")[0]["snapshot"]


def test_a_picture_from_words_alone_in_a_chat_without_a_product_uses_medium(
    fake_model: FakeModel, say: Say
) -> None:
    call = making(fake_model, say, references=[])

    assert call.answer == "made"
    assert not Job.objects.exists()
    assert fake_model.edits_asked == []
    assert fake_model.picture_qualities == ["medium"]
    (drawing,) = asked("make_picture")
    assert drawing.handoff == {"prompt": PROMPT, "quality": "medium"}


def test_two_whole_owner_photos_can_be_combined_then_the_posted_picture_changed(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Say,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person, product = photo(31, width=600), photo(37, height=600)
    edits: list[list[bytes]] = []
    edit = fake_model.edit

    def receive(
        *,
        model: str,
        prompt: str,
        pictures: Sequence[bytes],
        size: str,
        quality: PictureQuality = "high",
        on_azure: bool = False,
    ) -> Picture:
        edits.append(list(pictures))
        return edit(
            model=model,
            prompt=prompt,
            pictures=pictures,
            size=size,
            quality=quality,
            on_azure=on_azure,
        )

    monkeypatch.setattr(fake_model, "edit", receive)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "make_picture",
                    {
                        "prompt": "The person in picture 1 holds the bottle in picture 2.",
                        "chat_pictures": [1, 2],
                        "label": "The person holding the bottle.",
                    },
                )
            ]
        ),
        turn(says="Here's what I made."),
        turn(
            calls=[
                (
                    "make_picture",
                    {
                        "prompt": "Keep the person and bottle on a new blue background.",
                        "chat_pictures": [3],
                        "label": "The person holding the bottle against blue.",
                    },
                )
            ]
        ),
        turn(says="Here's the change."),
    )

    say("Show this person holding my product.", ("person.png", person), ("product.png", product))
    say("Change the background on that picture to blue.")

    chat_rows = api.get(f"/api/sessions/{session_id}/messages/").json()
    posted = [
        file["url"] for row in chat_rows if row["role"] == "agent" for file in row["attachments"]
    ]
    first, second = asked("make_picture")
    assert first.output is not None and second.output is not None
    assert posted == [file_store.url(first.output["file"]), file_store.url(second.output["file"])]
    assert posted[0] != posted[1]
    assert edits == [[person, product], [file_store.read(first.output["file"])]]
    assert "Chat picture 3:" in handoffs("produce")[2]["snapshot"]
    assert not Job.objects.exists()


def test_a_standalone_picture_failure_records_a_notice_without_creating_an_ad(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Say,
    sentry_events: list[dict[str, Any]],
) -> None:
    fake_model.respond("make_picture", BlockedBySafetyFilter("moderation_blocked"))
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": PROMPT, "chat_pictures": [1], "label": LABEL})]),
        turn(),
    )

    say("Make a picture from this bottle.", ("bottle.png", photo(81)))

    conversation = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert not any(each["attachments"] for each in conversation if each["role"] == "agent")
    assert [(each["level"], each["text"]) for each in conversation if each["role"] == "notice"] == [
        ("problem", "I couldn't make that picture.")
    ]
    assert not Job.objects.exists()
    assert any(
        event["tags"].get("kind") == "tool_failed"
        and event["tags"].get("session") == session_id
        and "make_picture" in event["extra"]["text"]
        for event in sentry_events
    )


@pytest.mark.parametrize("legacy", [False, True], ids=["with-quality", "before-quality"])
def test_a_standalone_picture_is_paid_for_and_posted_once_across_a_worker_restart(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Say, legacy: bool
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": PROMPT, "chat_pictures": [1], "label": LABEL})]),
    )
    as_tool_saves = the_worker_stops(
        pre_save, ToolCall, when=lambda call: call.tool == "make_picture" and bool(call.result)
    )
    with as_tool_saves, pytest.raises(WorkerStopped):
        say("Make a picture from this bottle.", ("bottle.png", photo(81)))
    (drawing,) = asked("make_picture")
    assert drawing.handoff["quality"] == "medium"
    if legacy:
        drawing.handoff.pop("quality")
        drawing.save(update_fields=["handoff"])
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="Here's your picture."))

    restart_dead_producers()

    conversation = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert sum(len(each["attachments"]) for each in conversation if each["role"] == "agent") == 1
    assert times_paid_for("make_picture") == 1
    assert fake_model.picture_qualities == ["medium"]


def test_a_picture_tool_can_only_use_chat_pictures_from_its_own_turn(
    fake_model: FakeModel, say: Say
) -> None:
    fake_model.respond(
        "produce",
        meanwhile(
            lambda: say("Another photo for later.", ("second.png", photo(82))),
            turn(
                calls=[("make_picture", {"prompt": PROMPT, "chat_pictures": [2], "label": LABEL})]
            ),
        ),
        turn(says="I have both photos now."),
    )

    say("Make a picture from this bottle.", ("first.png", photo(81)))

    assert asked("make_picture") == []
    assert ToolCall.objects.get(tool="make_picture").answer == "cant"
    assert "Chat picture 2:" not in handoffs("produce")[0]["snapshot"]
    assert "Chat picture 2: owner photo 2" in handoffs("produce")[1]["snapshot"]


@pytest.fixture
def library(fake_model: FakeModel, labelled_page: str, say: Say) -> Job:  # noqa: F811
    """The ad's page read: its library holds the front (1) and the back (2)."""
    first_message(fake_model, say, labelled_page, FRONT, BACK)
    job = Job.objects.get()
    assert [item.number for item in library_of(job)] == [1, 2]
    return job


@pytest.mark.parametrize(
    ("standalone", "quality"), [(False, "high"), (True, "medium")], ids=["ad", "standalone"]
)
def test_a_prompt_and_two_library_items_make_a_checked_library_item_with_the_producers_label(
    api: APIClient,
    fake_model: FakeModel,
    library: Job,
    session_id: str,
    say: Say,
    standalone: bool,
    quality: str,
) -> None:
    fake_model.respond("check_made_picture", PASSES)

    call = making(fake_model, say, references=[1, 2], standalone=standalone)

    front, back, made = library_of(library)
    assert (made.number, made.source, made.label) == (3, Made(references=[1, 2]), LABEL)
    # The fixed fields are the labelling call's, which is told what the producer says it shows.
    assert (made.kind, made.side, made.colour) == (
        LABELLED["kind"],
        LABELLED["side"],
        LABELLED["colour"],
    )
    labelling = asked("label_photo")[-1]
    assert labelling.images[0]["key"] == made.file
    assert labelling.handoff["shows"] == LABEL
    # Drawn from the producer's prompt with the references' files, in its order.
    (drawing,) = asked("make_picture")
    assert drawing.handoff == {
        "prompt": PROMPT,
        "pictures": [front.file, back.file],
        "quality": quality,
    }
    assert fake_model.picture_qualities[-1] == quality
    assert fake_model.edits_asked[-1] == ("make_picture", "1152x2048")
    assert drawing.output == {"file": made.file}
    # Checked once, shown the picture first and the references after it.
    (check,) = asked("check_made_picture")
    assert [image["key"] for image in check.images] == [made.file, front.file, back.file]
    assert check.handoff == {
        "asked": PROMPT,
        "label": LABEL,
        "references": [front.label, back.label],
        "pictures": cut_out.MADE_PICTURES_SHOWN,
    }
    # The producer is told what it made, by number, with its label.
    assert call.answer == "made"
    assert "library item 3" in call.result
    assert LABEL in call.result
    assert "made by the producer from items 1, 2" in library_text(library)
    conversation = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert any(
        attachment["url"] == file_store.url(made.file)
        for message in conversation
        if message["role"] == "agent"
        for attachment in message["attachments"]
    )


def test_a_picture_made_from_chat_and_library_references_also_joins_the_library(
    fake_model: FakeModel,
    library: Job,
    say: Say,
) -> None:
    fake_model.respond("check_made_picture", PASSES)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "make_picture",
                    {
                        "prompt": "Show the product in picture 1 held by the person in picture 2.",
                        "references": [1],
                        "chat_pictures": [1],
                        "label": "The person holding the bottle.",
                    },
                )
            ]
        ),
        turn(says="Here's your picture."),
    )
    person = photo(31, width=600)

    say("Show this person holding my product.", ("person.png", person))

    front, _, made = library_of(library)
    (drawing,) = asked("make_picture")
    assert [file_store.read(key) for key in drawing.handoff["pictures"]] == [
        file_store.read(front.file),
        person,
    ]
    assert made.source == Made(references=[1], chat_pictures=[1])


def prepare_scenes(fake_model: FakeModel, say: Say, steps: HeldSteps, *scenes: Scene) -> None:
    """Prepare stored scene fixtures through the producer's real person/audio tools."""
    from .test_producer_broll import calling, run

    job = scenes[0].job
    job.person_looks = "A friendly adult in a plain shirt."
    job.person_voice = "A clear, warm speaking voice."
    job.save(update_fields=["person_looks", "person_voice"])
    calling(fake_model, say, ("create_person", {}))
    calling(fake_model, say, *[("make_line_audio", {"scene": scene.number}) for scene in scenes])
    run(fake_model, steps)
    calling(
        fake_model, say, *[("transcribe_line_audio", {"scene": scene.number}) for scene in scenes]
    )
    run(fake_model, steps)


def draw_for(
    fake_model: FakeModel,
    say: Say,
    steps: HeldSteps,
    scene: Scene,
    *picked: int,
) -> tuple[ToolCall, list[ModelCall]]:
    """The scene agent picks generated pictures for the picture model, through the chat."""
    from .test_producer_broll import calling, run
    from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

    before = len(asked("draw_scene_picture"))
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
                            {"item": number, "take": "Use this picture's product detail."}
                            for number in picked
                        ],
                    },
                )
            ]
        ),
        turn(calls=[("give_up", {"reason": "Another angle is needed before filming."})]),
    )
    calling(
        fake_model,
        say,
        (
            "start_scene_agent",
            {
                "scene": scene.number,
                "instruction": "Draw this scene's planned action.",
                "quotes": ["Go on"],
            },
        ),
    )
    run(fake_model, steps)
    call = ToolCall.objects.filter(
        tool="draw_starting_picture", agent_fix__step__scene=scene
    ).latest("id")
    return call, asked("draw_scene_picture")[before:]


def a_scene(job: Job, number: int) -> Scene:
    return Scene.objects.create(
        job=job,
        number=number,
        line="It cleans in one wash.",
        shows="The bottle on a shelf.",
        broll_kind="showcase",
        person_shown=Scene.PersonShown.NO_FACE,
        fact_checked=True,
    )


@pytest.fixture
def in_the_ads_colour(fake_model: FakeModel, library: Job) -> None:
    """The ad's colour is its photos', and a recolour, when one is made, passes its check."""
    library.product_colour = "amber"
    library.save(update_fields=["product_colour"])


def test_a_made_side_is_sent_only_when_the_scene_agent_picks_it(
    fake_model: FakeModel,
    library: Job,
    say: Say,
    in_the_ads_colour: None,
    steps: HeldSteps,
) -> None:
    fake_model.respond("check_made_picture", PASSES)
    fake_model.respond("label_photo", {**LABELLED, "side": "back", "colour": "amber"})
    making(fake_model, say, references=[1, 2])
    made = library_of(library)[2]
    assert (made.kind, made.side) == ("side", "back")
    chosen, other = a_scene(library, 1), a_scene(library, 2)
    prepare_scenes(fake_model, say, steps, chosen, other)

    call, [drawing] = draw_for(fake_model, say, steps, chosen, made.number)
    assert call.answer == "made"
    assert made.file in drawing.handoff["pictures"]
    call, [drawing] = draw_for(fake_model, say, steps, other, 1)
    assert call.answer == "made"
    assert made.file not in drawing.handoff["pictures"]


def holding_the_part(job: Job, number: int, part: int) -> Scene:
    """Scene `number`, holding the owner part pictured in library item `part`."""
    scene = a_scene(job, number)
    item = job.product.library.get(number=part)
    scene.owner_part = {"what": "the pump's spare nozzle", "source": "invented", "looks": "Flat."}
    scene.owner_part_picture = item
    from django.utils import timezone

    scene.owner_part_drawn = {
        "part": scene.owner_part,
        "photos": [],
        "file": item.file,
        "shown_at": timezone.now().isoformat(),
    }
    scene.save()
    return scene


def test_a_picture_made_from_an_owner_part_is_drawn_only_by_a_scene_holding_that_part(
    api: APIClient,
    fake_model: FakeModel,
    library: Job,
    session_id: str,
    say: Say,
    in_the_ads_colour: None,
    steps: HeldSteps,
) -> None:
    file = file_store.save(f"jobs/{library.pk}/part.png", photo(62))
    add_to_library(
        library,
        file,
        PictureLabel.model_validate({**LABELLED, "label": "The pump's spare nozzle."}),
        OwnerPart(part="the pump's spare nozzle"),
    )
    fake_model.respond("check_made_picture", PASSES)
    fake_model.respond("label_photo", {**LABELLED, "colour": "amber"})
    making(fake_model, say, references=[1, 3])
    made = library_of(library)[3]
    assert made.source == Made(references=[1, 3])

    fake_model.respond("check_made_picture", PASSES)
    fake_model.respond("label_photo", {**LABELLED, "colour": "amber"})
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": PROMPT, "chat_pictures": [1], "label": LABEL})]),
        turn(says="Here's the revision."),
    )
    say("Change the background of the picture you posted.")

    derived = library_of(library)[4]
    assert derived.source == Made(references=[made.number], chat_pictures=[1])
    assert asked("make_picture")[-1].handoff["pictures"] == [made.file]
    holding, other = holding_the_part(library, 1, part=3), a_scene(library, 2)
    prepare_scenes(fake_model, say, steps, holding, other)
    call, drawings = draw_for(fake_model, say, steps, other, derived.number)
    assert call.result.startswith("Refused:") and "shows an owner part" in call.result
    assert drawings == []
    call, [drawing] = draw_for(fake_model, say, steps, holding, derived.number)
    assert call.answer == "made"
    assert derived.file in drawing.handoff["pictures"]
    assert drawing.output is not None
    starting_file = drawing.output["file"]
    conversation = api.get(f"/api/sessions/{session_id}/messages/").json()
    urls = [
        file["url"]
        for message in conversation
        for file in message["attachments"]
        if file["kind"] == "picture"
    ]
    number = urls.index(file_store.url(starting_file)) + 1
    fake_model.respond("check_made_picture", PASSES)
    fake_model.respond(
        "produce",
        turn(
            calls=[("make_picture", {"prompt": PROMPT, "chat_pictures": [number], "label": LABEL})]
        ),
        turn(says="Here's the changed scene picture."),
    )

    say("Make a picture with a new background from that scene's starting picture.")

    newest = library_of(library)[-1]
    assert newest.source == Made(references=[derived.number], chat_pictures=[number])
    assert asked("make_picture")[-1].handoff["pictures"] == [starting_file]


def test_a_reference_with_a_product_only_version_is_drawn_from_that_version(
    fake_model: FakeModel,
    labelled_page: str,  # noqa: F811 (the fixture)
    say: Say,
) -> None:
    first_message(fake_model, say, labelled_page, FRONT, SIDE_ON_A_SHELF)
    job = Job.objects.get()
    front, shelf = library_of(job)
    fake_model.respond("check_made_picture", PASSES)

    making(fake_model, say, references=[1, 2])

    # The shelf photo's product-only version is made for it, as it is first used.
    alone = library_of(job)[2]
    assert alone.source == ProductOnly(of=shelf.number)
    (drawing,) = asked("make_picture")
    assert drawing.handoff["pictures"] == [front.file, alone.file]
    (check,) = asked("check_made_picture")
    assert [image["key"] for image in check.images][1:] == [front.file, alone.file]
    assert library_of(job)[3].source == Made(references=[1, 2])


def test_a_made_picture_that_fails_its_check_is_a_cant_with_the_reason_and_never_stored(
    fake_model: FakeModel, library: Job, say: Say
) -> None:
    fake_model.respond("check_made_picture", fails("The back's label is printed backwards."))
    messages_before = Message.objects.filter(session__jobs=library).count()

    call = making(fake_model, say, references=[1, 2])

    assert [item.number for item in library_of(library)] == [1, 2]
    assert len(asked("make_picture")) == len(asked("check_made_picture")) == 1
    assert call.answer == "cant"
    assert call.result.startswith("Failed:")
    assert "The back's label is printed backwards." in call.result
    # The shop owner is never asked: the chat holds the message and the producer's reply only.
    assert Message.objects.filter(session__jobs=library).count() == messages_before + 2
    # The developer is told, in the warnings report.
    library.refresh_from_db()
    [made] = [each for each in warnings_for_ad(library) if each["kind"] == "made_picture_failed"]
    assert made["level"] == "problem"
    assert "The back's label is printed backwards." in made["text"]


def test_a_picture_the_picture_models_safety_filter_refuses_is_a_cant(
    fake_model: FakeModel, library: Job, say: Say
) -> None:
    fake_model.respond("make_picture", BlockedBySafetyFilter("moderation_blocked"))

    call = making(fake_model, say, references=[1, 2])

    assert call.answer == "cant"
    assert "safety filter" in call.result
    assert asked("check_made_picture") == []
    assert [item.number for item in library_of(library)] == [1, 2]


def test_a_picture_refused_for_money_with_no_azure_set_up_is_a_cant_saying_so(
    fake_model: FakeModel,
    library: Job,
    say: Say,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings.AZURE_PICTURES_KEY = ""
    settings.AZURE_PICTURES_BASE_URL = ""
    fake_model.respond("make_picture", RefusedForMoney("insufficient_quota"))

    with caplog.at_level(logging.ERROR, logger="agents.loop"):
        call = making(fake_model, say, references=[1, 2])

    assert call.answer == "cant"
    assert "out of money" in call.result
    # An expected failure, not an unexpected error for the server log.
    assert not [r for r in caplog.records if r.name == "agents.loop"]
    assert [item.number for item in library_of(library)] == [1, 2]


def test_a_reference_the_library_doesnt_hold_is_refused_before_anything_is_paid(
    fake_model: FakeModel, library: Job, say: Say
) -> None:
    call = making(fake_model, say, references=[1, 7])

    assert call.answer == "cant"
    assert call.result.startswith("Refused:")
    assert "7" in call.result
    assert asked("make_picture") == []


@pytest.mark.parametrize(
    ("standalone", "quality"), [(False, "high"), (True, "medium")], ids=["ad", "standalone"]
)
def test_a_picture_refused_for_money_is_drawn_on_azure_and_stored(
    fake_model: FakeModel,
    library: Job,
    say: Say,
    settings: Settings,
    monkeypatch: Any,
    standalone: bool,
    quality: str,
) -> None:
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
    monkeypatch.setattr(gateway, "_wait", lambda _: None)
    fake_model.respond("make_picture", RefusedForMoney("insufficient_quota"))
    fake_model.respond("check_made_picture", PASSES)
    drawn_before = len(fake_model.pictures_drawn_on)

    call = making(fake_model, say, references=[1, 2], standalone=standalone)

    assert fake_model.pictures_drawn_on[drawn_before:] == ["openai", "azure"]
    assert fake_model.picture_qualities[drawn_before:] == [quality, quality]
    assert [row.handoff["quality"] for row in asked("make_picture")] == [quality, quality]
    assert call.answer == "made"
    assert library_of(library)[2].source == Made(references=[1, 2])


# Just before the item is written, or once it is and before the call's answer is.
STOPS = {
    "before": (pre_save, LibraryItem, lambda row: row.source.get("came_from") == "made"),
    "after": (pre_save, ToolCall, lambda call: call.tool == "make_picture" and bool(call.result)),
}


@pytest.mark.parametrize("stop", STOPS, ids=list(STOPS))
def test_a_worker_stopped_as_the_item_is_stored_pays_for_nothing_twice_and_stores_it_once(
    fake_model: FakeModel, library: Job, say: Say, session_id: str, stop: str
) -> None:
    fake_model.respond("check_made_picture", PASSES)
    fake_model.respond(
        "produce",
        turn(calls=[("make_picture", {"prompt": PROMPT, "references": [1, 2], "label": LABEL})]),
    )
    signal, sender, when = STOPS[stop]
    stored = the_worker_stops(signal, sender, when=when)
    with stored, pytest.raises(WorkerStopped):
        say("Make one picture of the bottle from the front and the back.")
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="I made it."))

    restart_dead_producers()

    assert [item.number for item in library_of(library)] == [1, 2, 3]
    assert times_paid_for("make_picture") == times_paid_for("check_made_picture") == 1
    assert [row.handoff["quality"] for row in asked("make_picture")] == ["high"]
    assert "library item 3" in ToolCall.objects.get(tool="make_picture").result


def test_a_made_picture_whose_check_gives_no_answer_is_a_cant_and_never_stored(
    fake_model: FakeModel, library: Job, say: Say
) -> None:
    fake_model.respond("check_made_picture", BlockedBySafetyFilter("moderation_blocked"))

    call = making(fake_model, say, references=[1, 2])

    assert call.answer == "cant"
    assert "check couldn't be made" in call.result
    assert [item.number for item in library_of(library)] == [1, 2]
    library.refresh_from_db()
    assert [each["kind"] for each in warnings_for_ad(library)].count("made_picture_failed") == 1


def test_a_picture_with_no_references_is_drawn_from_the_prompt_alone(
    fake_model: FakeModel, library: Job, say: Say
) -> None:
    fake_model.respond("check_made_picture", PASSES)
    prompt = "A plain grey background with soft light from the left, nothing else in it."

    call = making(fake_model, say, references=[], prompt=prompt)

    (drawing,) = asked("make_picture")
    assert drawing.handoff == {"prompt": prompt, "quality": "high"}
    (check,) = asked("check_made_picture")
    assert len(check.images) == 1
    assert call.answer == "made"
    assert library_of(library)[2].source == Made(references=[])
    assert "made by the producer from its own words" in library_text(library)
