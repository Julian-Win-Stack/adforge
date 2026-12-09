"""A one-agent ad uses named portraits and one named speaker per scene."""

from typing import Any

import pytest
from pytest_django import Settings

from adforge import file_store
from agents.changing_facts import CHAT_PICTURES
from agents.models import SystemNote, ToolCall
from agents.one_agent_scenes import WEARER_TAKE
from agents.scene_prompts import OFF_CAMERA_VOICE
from chat.messages import chat_pictures
from gateway.fake import FakeModel, turn
from jobs.library import OwnerPhoto, PictureLabel, add_to_library, library_of
from jobs.models import Job, ProducedItem, Scene
from jobs.pace import LONGEST_BROLL_LINE_SECONDS
from jobs.work import PORTRAIT_PROMPT, WORN_CAST_PROMPT

from .conftest import READABLE, ScriptedProducer, handoffs, photo, results_of
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_write_plan import write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

CAST = [
    {
        "name": "host",
        "looks": "Dark curls and a light blue blouse.",
        "age": "early thirties",
        "gender": "woman",
        "voice": "warm contralto",
    },
    {
        "name": "guest",
        "looks": "Round glasses and an ochre shirt.",
        "age": "late forties",
        "gender": "man",
        "voice": "soft baritone",
    },
]
NARRATOR = CAST[0] | {"name": "narrator", "voice": "low breathy alto"}


def shot(people: list[str], speaker: str | None = None, line: str | None = None) -> dict[str, Any]:
    scene = free_scene(people=people, speaker=speaker, line=line)
    del scene["saved_person_in_shot"]
    return scene


def test_a_wearing_cast_member_is_drawn_from_their_saved_picture(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    person = {
        "name": "Kai",
        "looks": "Side-parted hair, a green jacket and a brushed metal watch.",
        "gender": "man",
        "voice": "",
    }
    age = "mid thirties"
    cast_plan = free_plan(shot(["Kai"]), cast=[person])
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        "I read the page.",
    )
    job = Job.objects.get()
    job.product.product_options = ["Compact", "Extended"]
    job.product.save(update_fields=["product_options"])
    job.product.library.filter(number=1).update(option="Compact", alone="yes")
    job.product.library.filter(number=2).update(
        option="Compact", kind="in-use", alone="no", label="A person wears the product."
    )

    def another_worn_photo(seed: int, option: str) -> int:
        file = file_store.save(f"worn-{seed}.png", photo(seed))
        label = PictureLabel(
            kind="in-use",
            side="none",
            alone="no",
            colour="none",
            option=option,
            label="A person wears the product.",
        )
        return add_to_library(job, file, label, OwnerPhoto(original=file)).number

    same_option = another_worn_photo(11, "Compact")
    other_option = another_worn_photo(12, "Extended")
    cast_plan |= {"product_option": "Compact", "product_photos": [1]}
    worn = person | {"age": age, "wears_product": True, "worn_photo": 2}
    for rejected in (99, 1, other_option):
        producer.told(
            "Use this cast for the plan.",
            ("write_plan", cast_plan | {"cast": [worn | {"worn_photo": rejected}]}),
            turn(),
        )
        answer = results_of("write_plan")[-1]
        assert answer.startswith("Refused") and "Kai" in answer and str(rejected) in answer

    with_photo = worn | {"wears_product": False, "worn_photo": "2"}
    producer.told("Save the plan.", ("write_plan", cast_plan | {"cast": [with_photo]}), turn())
    saved = results_of("write_plan")[-1]
    assert saved.startswith("Saved 1 scene")
    assert 'Code changed: "Kai" has a worn photo, so they wear the product.' in saved

    job = Job.objects.get()
    cast = job.cast
    assert isinstance(cast, list)
    assert cast[0]["wears_product"] is True
    assert cast[0]["worn_photo"] == 2
    references = {item.number: item.file for item in library_of(job)}
    producer.told("Draw before making the portrait.", draw(), turn())
    assert (
        "Use create_person before drawing this scene. Missing portraits: Kai."
        in (results_of("draw_scene_picture")[-1])
    )
    assert not producer.steps.held

    producer.told("Make Kai's picture.", ("create_person", {"name": "Kai"}), turn())
    [portrait_request] = handoffs("draw_person")
    assert portrait_request["pictures"] == [references[2], references[1]]
    assert WORN_CAST_PROMPT in portrait_request["prompt"]
    assert worn["gender"] in portrait_request["prompt"] and age in portrait_request["prompt"]

    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the scene without any picks.", draw(), turn())
    answer = results_of("draw_scene_picture")[-1]
    assert answer.startswith("Started")
    assert "Code picked Kai (wears the product)" in answer
    assert "Use their saved whole-person picture." in answer
    producer.told(
        "Make Kai look older while the scene is being drawn.",
        ("remake_person", {"name": "Kai", "remake": "look", "age": "late fifties"}),
        turn(),
    )
    assert "Wait for scene 1 to finish before changing its cast." in results_of("remake_person")[-1]
    producer.steps.run_held()
    [scene_request] = handoffs("draw_scene_picture")
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    assert portrait.file in scene_request["pictures"]
    assert WEARER_TAKE in scene_request["prompt"]
    assert worn["gender"] in scene_request["prompt"] and age in scene_request["prompt"]

    age_change = ("remake_person", {"name": "Kai", "remake": "look", "age": "late fifties"})
    producer.told("Cast Kai in their late fifties instead.", age_change, turn())
    remake = handoffs("draw_person")[-1]
    assert remake["pictures"] == portrait_request["pictures"]
    assert "late fifties" in remake["prompt"]

    replacement = {"name": "Kai", "remake": "look", "worn_photo": same_option}
    producer.told(
        "Try a reference from the other option.",
        ("remake_person", replacement | {"worn_photo": other_option}),
        turn(),
    )
    assert results_of("remake_person")[-1].startswith("Refused")
    assert len(handoffs("draw_person")) == 2

    producer.told("Use the other view of this fit.", ("remake_person", replacement), turn())
    assert handoffs("draw_person")[-1]["pictures"] == [references[same_option], references[1]]
    producer.told(
        "Use no fit photo.", ("remake_person", replacement | {"worn_photo": "clear"}), turn()
    )
    cleared = handoffs("draw_person")[-1]
    assert cleared["pictures"] == [references[1]]
    assert WORN_CAST_PROMPT in cleared["prompt"]

    producer.told(
        "Kai will hold the product instead.",
        ("remake_person", {"name": "Kai", "remake": "look", "wears_product": False}),
        turn(),
    )
    ordinary = handoffs("draw_person")[-1]
    assert "pictures" not in ordinary
    assert PORTRAIT_PROMPT.split("{who}")[0] in ordinary["prompt"]
    assert "late fifties" in ordinary["prompt"]
    job.refresh_from_db()
    assert job.cast == [person | {"age": "late fifties"}]

    producer.told(
        "Use the worn photo and make Kai 28.",
        ("remake_person", replacement | {"age": " 28 ", "wears_product": False}),
        turn(),
    )
    answer = results_of("remake_person")[-1]
    assert '"Kai" is marked as wearing the product, to use the worn photo.' in answer
    assert not answer.startswith("Refused")
    job.refresh_from_db()
    assert job.cast == [person | {"age": "28", "wears_product": True, "worn_photo": same_option}]


def test_cast_voice_remakes_leave_out_look_boxes_and_can_do_nothing(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    person = CAST[0]
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(shot(["host"], "host", "I use it every day."), cast=[person]),
    )
    voice_change = {"name": "host", "remake": "voice", "voice": "a bright alto"}
    producer.told(
        "Change the host's voice.",
        (
            "remake_person",
            voice_change | {"looks": "Short grey hair", "age": "28", "worn_photo": 99},
        ),
        turn(),
    )

    answer = results_of("remake_person")[-1]
    assert "Only the voice is remade, so looks, age, worn_photo were left out." in answer
    assert Job.objects.get().cast == [person | {"voice": "a bright alto"}]
    assert not handoffs("draw_person")

    producer.told("Keep that voice.", ("remake_person", voice_change), turn())
    assert (
        results_of("remake_person")[-1]
        == 'The voice of "host" is the same as before: nothing changed.'
    )


def test_a_both_remake_with_the_same_cast_voice_leaves_a_voice_only_clip_current(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    person = CAST[0]
    line = "I use it every day."
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(shot(["host"]), shot([], "host", line), cast=[person]),
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told(
        "Make the host and draw the narrated scene.",
        ("create_person", {"name": "host"}),
        draw(2),
        turn(),
    )
    producer.steps.run_held()
    fake_model.respond("transcribe_line", {"text": line})
    producer.told("Film the narrated scene.", film(2), turn())
    producer.steps.run_held()
    producer.told("Keep the clip.", keep(2), turn())
    job = Job.objects.get()
    narrated = job.scenes.get(number=2)
    assert narrated.status == Scene.Status.FINISHED

    look = "A green jacket and short gray hair."
    producer.told(
        "Change the host's look while keeping the same voice.",
        (
            "remake_person",
            {"name": "host", "remake": "both", "looks": look, "voice": person["voice"]},
        ),
        turn(),
    )

    answer = results_of("remake_person")[-1]
    assert answer.startswith("voice-change-applied:v1 ")
    assert "The voice and gender are the same as before, so only the look is remade." in answer
    narrated.refresh_from_db()
    job.refresh_from_db()
    assert narrated.status == Scene.Status.FINISHED
    assert job.cast == [person | {"looks": look}]
    assert job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).count() == 2

    # A look and voice change the owner asks for is made on one call and refilms the scene.
    both = {"name": "host", "remake": "both", "looks": person["looks"], "voice": "a bright alto"}
    producer.told(
        "Now change her look back and give her a brighter voice.", ("remake_person", both), turn()
    )
    assert job.tool_calls.filter(tool="remake_person").count() == 2
    assert not results_of("remake_person")[-1].startswith("Refused:")
    narrated.refresh_from_db()
    job.refresh_from_db()
    assert narrated.status == Scene.Status.PLANNED
    assert job.cast == [person | {"voice": "a bright alto"}]
    assert job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).count() == 3


def test_a_widened_cast_remake_still_needs_a_portrait(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    person = CAST[0]
    write_through_chat(
        producer, fake_model, product_page_url, free_plan(shot(["host"]), cast=[person])
    )
    producer.told(
        "Use a man as the host.",
        ("remake_person", {"name": "host", "remake": "voice", "gender": "man"}),
        turn(),
    )
    assert (
        'Use create_person to make the portrait of "host" first.' in results_of("remake_person")[-1]
    )
    assert Job.objects.get().cast == [person]
    assert not handoffs("draw_person")


def test_the_producer_is_told_cast_and_place_requirements_before_calling(
    producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    producer.told("I'd like to make an ad.", "Which product?")
    (request,) = fake_model.turns_taken
    tools = {tool.name: tool for tool in request.tools}
    create = tools["create_person"]
    remake = tools["remake_person"]
    place = tools["set_place"]

    def box(tool_name: str, field: str) -> str:
        properties = tools[tool_name].arguments.model_json_schema()["properties"]
        return str(properties[field]["description"])

    assert "If they already have a portrait, use remake_person to replace it." in box(
        "create_person", "photo"
    )
    assert "confirmation" not in remake.arguments.model_json_schema()["properties"]
    assert "approval" not in remake.arguments.model_json_schema()["properties"]
    create_description = " ".join(create.description.split())
    remake_description = " ".join(remake.description.split())
    place_description = " ".join(place.description.split())
    assert "Needs the person's look in the plan or an owner photo." in create_description
    assert "Wait until the person's scenes are no longer being made." in remake_description
    assert (
        f"A line over {LONGEST_BROLL_LINE_SECONDS} seconds can't be refilmed with a new voice; "
        "shorten it first."
    ) in remake_description
    assert (
        "get the owner's clear approval using the named proposal and exact reply"
        not in remake_description
    )
    assert "A scene that shows a person needs their portrait first." in place_description
    assert "Only when the scene already has a place picture; otherwise give a new place." in box(
        "set_place", "edit"
    )


def test_an_earlier_named_person_can_still_be_drawn_and_filmed_without_an_age(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    person = CAST[0]
    write_through_chat(
        producer, fake_model, product_page_url, free_plan(shot(["host"]), cast=[person])
    )
    job = Job.objects.get()
    job.cast = [{key: value for key, value in person.items() if key != "age"}]
    job.save(update_fields=["cast"])
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Make the presenter.", ("create_person", {"name": "host"}), turn())
    [request] = handoffs("draw_person")
    assert PORTRAIT_PROMPT.split("{who}")[0] in request["prompt"]
    assert person["gender"] in request["prompt"] and person["looks"] in request["prompt"]
    assert person["age"] not in request["prompt"]
    producer.told("Read the saved plan.", ("read_ad", {"scene": None}), turn())
    assert "host" in results_of("read_ad")[-1]
    producer.told("Draw the scene.", draw(), turn())
    producer.steps.run_held()
    producer.told("Film the scene.", film(), turn())
    producer.steps.run_held()
    assert len(handoffs("make_broll_clip")) == 1


def test_see_shows_the_saved_room_for_a_named_cast_scene(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    plan = free_plan(shot(["host"], "host", "I use it every day."), cast=[CAST[0]])
    write_through_chat(producer, fake_model, product_page_url, plan)
    producer.told("Make the presenter.", ("create_person", {"name": "host"}), turn())
    producer.told(
        "Give the opening its own place.",
        ("set_place", {"scene": 1, "new_place": "A pale kitchen with a large window."}),
        turn(),
    )
    first = Job.objects.get()
    room = first.produced.get(kind=ProducedItem.Kind.SCENE_ROOM)
    query = {"scene": 1, "what": "place", "number": None}
    producer.told("Show that setting.", ("see", query), turn())

    seen = ToolCall.objects.filter(tool="see").latest("pk")
    assert seen.answer == "made", seen.result
    assert [picture["key"] for picture in seen.pictures] == [room.file]

    producer.told("Show the setting for ad 9.", ("see", query | {"ad": 9}), turn())
    refused = ToolCall.objects.filter(tool="see").latest("pk")
    assert refused.answer == "cant" and "this chat has no ad 9" in refused.result
    assert not refused.pictures

    assert first.session is not None
    other = Job.start(first.session)
    # A saved pointer outside its scene must not make another ad's room visible.
    other.scenes.create(number=1, kind=Scene.Kind.TALKING, saved_person_in_shot=True, place=room)
    producer.told("Show the second ad's setting.", ("see", query | {"ad": other.number}), turn())
    refused = ToolCall.objects.filter(tool="see").latest("pk")
    assert refused.answer == "cant" and "place isn't drawn yet" in refused.result
    assert not refused.pictures


def test_the_producer_uses_named_portraits_and_speaker(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    cast = [*CAST, NARRATOR]
    look = "  Soft window light with muted blue shadows.  "
    plan = free_plan(
        shot(["host"], "host", "I use it every day."),
        shot(["guest"], "guest", "I am glad you do."),
        shot(["host", "guest"]),
        shot(["guest"], "narrator", "Watch what happens next."),
        cast=cast,
        key_moment=4,
        look=look,
    )
    write_through_chat(producer, fake_model, product_page_url, plan)
    assert results_of("write_plan")[-1].startswith("Saved 4 scenes")
    producer.told("Draw the shared scene.", draw(3), "It needs the portraits first.")
    assert all(name in results_of("draw_scene_picture")[-1] for name in ("host", "guest"))
    assert not producer.steps.held
    producer.told(
        "Make the cast.",
        [("create_person", {"name": "host"}), ("create_person", {"name": "guest"})],
        "The two portraits are ready.",
    )
    job = Job.objects.get()
    assert job.look == look
    assert job.key_moment_id == job.scenes.get(number=4, speaker="narrator").pk
    portraits = dict(
        job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).values_list("cast_name", "file")
    )
    assert set(portraits) == {"host", "guest"}
    for person, request in zip(CAST, handoffs("draw_person"), strict=True):
        assert PORTRAIT_PROMPT.split("{who}")[0] in request["prompt"]
        assert all(person[field] in request["prompt"] for field in ("gender", "age", "looks"))
        assert "pictures" not in request
    assert set(portraits.values()) <= {item.file for item in library_of(job)}
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told(
        "Give the opening its own place.",
        ("set_place", {"scene": 1, "new_place": "A pale kitchen with a large window."}),
        "The place is ready.",
    )
    place = job.produced.get(kind=ProducedItem.Kind.SCENE_ROOM)
    producer.told(
        "Draw the scenes.",
        [
            draw(1, picks=[{"picture": place.pk, "take": "Use the place from a wider angle."}]),
            draw(2),
            draw(3),
            draw(4),
        ],
        "Drawing the scenes.",
    )
    producer.steps.run_held()
    requests = handoffs("draw_scene_picture")
    assert all(request["prompt"].count(look) == 1 for request in requests)
    assert place.file in requests[0]["pictures"]
    assert not job.produced.filter(
        kind__in=[ProducedItem.Kind.PERSON_IN_ROOM, ProducedItem.Kind.SCENE_PERSON_IN_ROOM]
    ).exists()
    assert [
        [name for name, file in portraits.items() if file in request["pictures"]]
        for request in requests
    ] == [
        ["host"],
        ["guest"],
        list(portraits),
        ["guest"],
    ]
    heard = ["I use it every day.", "I am glad you too.", "Watch what happens next."]
    fake_model.respond("transcribe_line", *({"text": line} for line in heard))
    producer.told("Film them.", [film(number) for number in range(1, 5)], "Filming the scenes.")
    for number in range(1, 5):
        producer.steps.run_next()
        latest = recent_results(fake_model)[-1].text
        if number in (1, 4):
            assert "They match the planned line" in latest
        elif number == 2:
            assert heard[1] in latest and "They differ from the planned line" in latest
        else:
            assert "Words heard" not in latest
    clips = [
        scene.produced.get(kind=ProducedItem.Kind.CLIP) for scene in job.scenes.order_by("number")
    ]
    sent = [clip.sent or {} for clip in clips]
    assert all(look.strip() not in clip["prompt"] for clip in sent)
    assert "warm contralto" in sent[0]["voice_words"]
    assert "soft baritone" in sent[1]["voice_words"]
    assert sent[2]["voice_words"] == ""
    assert NARRATOR["voice"] in sent[3]["voice_words"]
    assert OFF_CAMERA_VOICE in sent[3]["prompt"]
    producer.told("Read the ad.", ("read_ad", {"scene": None}), "Here is the ad.")
    assert "guest" in results_of("read_ad")[-1] and "host" in results_of("read_ad")[-1]
    assert job.session is not None
    numbers = {picture.file: number for number, picture in chat_pictures(job.session).items()}
    # Each portrait's chat picture number is told in the app's note, as make_picture takes it.
    told = "\n".join(
        note.text
        for note in SystemNote.objects.filter(session=job.session, fact__key=CHAT_PICTURES)
    )
    for name in ("host", "guest"):
        assert f"Chat picture {numbers[portraits[name]]}:" in told

    changed_cast = [*CAST, NARRATOR | {"voice": "bright alto"}]
    producer.told(
        "Save a different voice in the plan.",
        ("write_plan", plan | {"cast": changed_cast}),
        "I need approval to change the voice.",
    )
    assert "remake_person" in results_of("write_plan")[-1]
    assert Job.objects.get().cast == cast

    change = {"name": "narrator", "remake": "voice", "voice": "bright alto"}
    producer.told(
        "Could you change the narrator's voice?",
        ("remake_person", change),
        "I updated the voice; scene 4 is filmed again.",
    )
    assert Job.objects.get().tool_calls.filter(tool="remake_person").count() == 1
    job.refresh_from_db()
    assert job.cast == changed_cast
    assert "Refilm scene 4" in results_of("remake_person")[-1]


def test_cast_names_are_checked_and_cast_advice_is_saved(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(shot(["visitor"], "another person", "Hello."), cast=CAST),
    )
    refused = results_of("write_plan")[-1]
    assert "visitor" in refused and "another person" in refused
    assert not Scene.objects.exists()

    cast = [
        CAST[0] | {"voice": ""},
        CAST[1],
        CAST[1] | {"name": "helper"},
        CAST[1] | {"name": "shopkeeper"},
        CAST[1] | {"name": "neighbour"},
    ]
    producer.told(
        "Save the corrected plan.",
        (
            "write_plan",
            free_plan(shot(["host", "guest", "helper", "shopkeeper"], "host", "Hello."), cast=cast),
        ),
        "I saved the plan.",
    )
    saved = results_of("write_plan")[-1]
    assert saved.startswith("Saved 1 scene")
    assert "three people" in saved and 'Choose a voice for "host"' in saved
    assert 'No scene shows cast member "neighbour"' in saved
    producer.told(
        "Try the line without assigning a speaker.",
        ("edit_scene", {"scene": 1, "scene_plan": shot(["host"], None, "Hello.")}),
        film(),
        "The line needs one speaker.",
    )
    assert "Name the one speaker" in results_of("edit_scene")[-1]
    assert "Name the one speaker" in results_of("film")[-1]
