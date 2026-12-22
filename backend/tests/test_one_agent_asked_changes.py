"""The Producer itself handles the owner's requested scene changes."""

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import asked_changes, cut_or_refilm, one_agent_changes
from agents.models import AskedChange, AskedChangeFiling, SystemNote, ToolCall
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed, Said
from jobs import card_versions, plan_edits, stale
from jobs.library import OwnerPhoto, library_of
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import (
    LABELLED,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    handoffs,
    results_of,
    scripted_turns,
)
from .test_free_scene_plan import free_from_checked
from .test_note_photos import sending_notes
from .test_one_agent_film import film, keep
from .test_one_agent_recovery import _approved_plan
from .test_one_agent_scene_pictures import draw

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
    pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True),
]


# A new take for an owner's change to a filmed shot says why a cut can't fix it (#1995).
MID_SHOT = "The flaw shows from second 0.5 to 2.5; a cut can't fix it because it is mid-shot."


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.QUALITY_CHECKS = False


def file_change(
    quote: str, *, asked_change: int | None = None, instruction: str | None = None
) -> tuple[str, dict[str, object]]:
    change = (
        {"new_asked_change": "Show the mug closer in the second scene."}
        if asked_change is None
        else {"asked_change": asked_change}
    )
    return (
        "file_scene_change",
        {
            "product_looks_wrong": False,
            "scene": 2,
            "instruction": instruction or "Keep the mug closer during the second shot.",
            "quotes": [quote],
            **change,
        },
    )


def test_changes_are_filed_before_filming_and_the_one_agent_makes_the_revision(
    planned: None,
    producer: ScriptedProducer,
    fake_model: FakeModel,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Make the ad.", [draw(1), draw(2)], "I started the pictures.")
    producer.steps.run_held()
    producer.told("Film the ad.", [film(1), film(2)], "I'm filming both scenes.")
    producer.steps.run_held()
    producer.told(
        "Join it.",
        [keep(1), keep(2)],
        ("create_music", {}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here's the ad.",
    )
    job = Job.objects.get()
    scene = job.scenes.get(number=2)
    previous = scene.produced.filter(kind="clip").last()
    request = "Show the mug closer in scene 2."
    producer.told(
        request,
        film(2, owner_asked=True, cut_cant_fix=MID_SHOT),
        file_change("I prefer a red mug."),
        file_change(request),
        draw(2, description="The mug fills the foreground."),
        "I started the new picture.",
    )
    assert results_of("film")[-1].startswith("Refused") and "file" in results_of("film")[-1]
    assert (
        "quote" in results_of("file_scene_change")[-2]
        and "exactly" in (results_of("file_scene_change")[-2])
    )
    filed = results_of("file_scene_change")[-1]
    assert "Asked change #1" in filed
    # The filmed shot is handed over so a flaw at its start or end can be cut (#1995).
    assert previous is not None
    assert f"Scene 2's current clip is {previous.seconds:g} seconds long." in filed
    assert filed.endswith(cut_or_refilm.ADVICE.format(around=cut_or_refilm.AD_AROUND_SECONDS))
    frames = ToolCall.objects.filter(tool="file_scene_change").latest("pk").pictures
    assert frames and all(
        frame["label"].startswith("Scene 2's current clip, Frame") for frame in frames
    )
    producer.steps.run_held()
    producer.told(
        "Is it closer yet?",
        film(2, owner_asked=True, cut_cant_fix=""),
        film(2, owner_asked=True, cut_cant_fix=MID_SHOT),
        "The clip is underway.",
    )
    assert results_of("film")[-2].startswith(
        "Refused: " + cut_or_refilm.REASON_BLANK.format(scene=2)
    )
    producer.steps.run_held()

    filing = AskedChangeFiling.objects.get(coverage__change=AskedChange.objects.get())
    run = filing.runs.get()
    assert run.clips == 1
    scene.refresh_from_db()
    assert run.agent_fix.first_clip == previous
    assert not scene.steps.filter(kind="scene_agent").exists()
    producer.told(
        "Use the closest version.",
        keep(2),
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1, "length": 2.5}]}),
        ("assemble_ad", {}),
        "Here is the closer version.",
    )
    assert results_of("keep_clip")[-1].startswith("Kept try 1")
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
    assert job.produced.filter(kind="finished_ad").count() == 2

    # A filing that ends in a cut opens no run, and the next message still gets its run.
    trim = "The end of scene 2 flickers."
    producer.told(
        trim,
        file_change(trim, asked_change=1, instruction="Leave out the flicker at the end."),
        ("set_cut_windows", {"windows": [{"scene": 2, "start": 1, "length": 2.2}]}),
        ("assemble_ad", {}),
        "I cut the flicker off the end of scene 2.",
    )
    assert results_of("assemble_ad")[-1].startswith("Assembled the ad")
    cut = AskedChangeFiling.objects.get(owner_message__text=trim)
    assert not cut.runs.exists()
    again = "Now show the handle in scene 2."
    producer.told(
        again,
        file_change(again, asked_change=1, instruction="Show the handle."),
        film(
            2,
            owner_asked=True,
            cut_cant_fix=MID_SHOT,
            same_picture_reason="The frame is right; the camera turns to the handle.",
        ),
        "I'm filming the handle.",
    )
    assert results_of("film")[-1].startswith("Started filming scene 2")
    [ask] = [
        ask
        for ask in asked_changes.summary(Session.objects.get())[0]["scenes"][0]["asks"]
        if ask["message"] == trim
    ]
    assert not ask["tried"] and not ask["runs"]


def test_whole_ad_notes_reach_the_producer_word_for_word_and_are_no_scene_note(
    planned: None,
    producer: ScriptedProducer,
    fake_model: FakeModel,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Make the ad.", [draw(1), draw(2)], "I started the pictures.")
    producer.steps.run_held()
    producer.told("Film the ad.", [film(1), film(2)], "I'm filming both scenes.")
    producer.steps.run_held()
    producer.told(
        "Join it.",
        [keep(1), keep(2)],
        ("create_music", {}),
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        "Here's the ad.",
    )
    sad = "Ad 1, whole ad: The music is too sad.\nMake it feel happier."
    price = "Ad 1, whole ad: Show the price at the end."
    closer = "Ad 1, scene 2: Show the mug closer."
    words = f"{sad}\n{price}\n{closer}"
    producer.told(words, "I'll make the music happier and add the price.")

    said = [
        item.text
        for item in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(item, Said) and item.by == "user"
    ]
    assert words in said[-1]
    # The whole-ad lines name no scene; only the scene line does.
    message = Message.objects.filter(role="user").order_by("seq").last()
    assert message is not None and message.text == words
    scenes = {scene.number: scene for scene in Job.objects.get().scenes.all()}
    assert one_agent_changes._scene_note(message, scenes[2])
    assert not one_agent_changes._scene_note(message, scenes[1])
    message.text = f"{sad}\n{price}"
    assert not any(one_agent_changes._scene_note(message, scene) for scene in scenes.values())


def test_only_runs_with_a_clip_count_and_a_waiting_ask_cannot_exceed_the_limit(
    planned: None,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    settings: Settings,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Make the second shot.", draw(2), "I started the picture.")
    producer.steps_run()
    producer.told("Film the second shot.", film(2), "I started filming.")
    producer.steps_run()
    producer.told("Use that shot.", keep(2), "I kept it.")
    scene = Job.objects.get().scenes.get(number=2)
    previous = stale.current_clip(scene)
    assert previous is not None

    request = "Could I see the mug closer in the second scene?"
    reason = "The opening frame is usable and a shorter move will keep the mug close."
    producer.told(
        request,
        file_change(request),
        film(2, owner_asked=True, cut_cant_fix=MID_SHOT, same_picture_reason=reason),
        "I'm on it.",
    )
    fake_model.respond("make_clip", ClipFailed("The camera stopped before making a clip."))
    producer.woken(
        keep(2, **{"try": 0}),
        film(2, owner_asked=True, cut_cant_fix=MID_SHOT, same_picture_reason=reason),
        "The camera stopped. I kept the earlier clip and started the shot again.",
    )
    failed = scene.steps.get(kind=SceneStep.Kind.FILM_SCENE, status=SceneStep.Status.FAILED)
    coverage = AskedChange.objects.get().coverage.get()
    assert asked_changes.DID_NOT_COUNT in failed.result
    assert not asked_changes.tries_for(coverage)
    assert results_of("keep_clip")[-1].startswith("Kept the earlier clip")
    (retry_id,) = producer.steps.held

    question = "What will I see when this shot is ready?"
    reply = "You'll see a closer view of the mug."
    producer.told(question, reply)
    assert reply in producer.said()
    assert producer.steps.held == [retry_id]
    assert SceneStep.objects.get(pk=retry_id).status == SceneStep.Status.RUNNING

    producer.woken(keep(2, **{"try": 0}), "The original is the best take so far.")
    scene.refresh_from_db()
    earlier_kept = stale.current_clip(scene)
    assert earlier_kept is not None and earlier_kept.file == previous.file
    (first,) = asked_changes.tries_for(coverage)
    assert first.asked_filing is not None and first.asked_filing.owner_message.text == request
    assert first.kept is not None and first.kept.file == previous.file

    limit: int = settings.ASKED_CHANGE_TRY_LIMIT
    instructions = ["Follow the handle in close-up", "Open on the mug's rim"]
    assert limit == 1 + len(instructions)
    for number, instruction in enumerate(instructions, 2):
        ask = f"Could you try again in scene 2 and {instruction.lower()}?"
        filing = file_change(ask, asked_change=1, instruction=instruction)
        filings = (filing,) if number == 2 else (filing, filing)
        producer.told(
            ask,
            *filings,
            film(2, owner_asked=True, cut_cant_fix=MID_SHOT, same_picture_reason=instruction),
            "I started a new angle.",
        )
        answers = results_of("file_scene_change")[-len(filings) :]
        assert answers[0].startswith("Filed the owner's change for scene 2.")
        assert "Try history for asked change #1" in answers[0]
        assert "A clearly different kind of action from every earlier try works best" in answers[0]
        saved = AskedChangeFiling.objects.filter(owner_message__text=ask)
        assert saved.count() == len(filings)
        assert all(not filing.refusal for filing in saved)
        assert all("Try history for asked change #1" not in reply for reply in answers[1:])
        assert results_of("film")[-1].startswith("Started filming scene 2")
        assert len(asked_changes.tries_for(coverage)) == number - 1
        if number < limit:
            producer.woken(keep(2), "I kept the usable take.")

    ask = "Please try one more angle so the mug fills the frame."
    filing = file_change(ask, asked_change=1)
    producer.told(
        ask,
        filing,
        film(2, owner_asked=True, cut_cant_fix=MID_SHOT),
        "I’ll wait for the shot already filming.",
    )
    queued = results_of("file_scene_change")[-1]
    assert "Filed" in queued
    assert "inspect" in queued and "only if it is still needed" in queued
    assert "in progress" in results_of("film")[-1]
    assert len(producer.steps.held) == 1
    producer.woken(
        keep(2),
        film(2, owner_asked=True, cut_cant_fix=MID_SHOT),
        "I kept the best take. I can offer a different shot.",
    )
    refused = results_of("film")[-1]
    assert "closed" in refused and "alternative" in refused
    assert all(instruction in refused for instruction in instructions)
    assert not producer.steps.held
    assert len(asked_changes.tries_for(coverage)) == limit
    assert scene.produced.filter(kind=ProducedItem.Kind.CLIP, remake__isnull=False).count() == (
        limit + 1
    )

    different = "Use a slate background in scene 2."
    producer.told(
        different,
        (
            "file_scene_change",
            {
                "product_looks_wrong": False,
                "scene": 2,
                "instruction": different,
                "quotes": [different],
                "new_asked_change": different,
            },
        ),
        "I can try a slate background next.",
    )
    assert "Asked change #2" in results_of("file_scene_change")[-1]
    repeated = "Try the close-up one more time instead."
    producer.told(
        repeated,
        file_change(repeated, asked_change=1),
        film(2, owner_asked=True, cut_cant_fix=MID_SHOT),
        "The close-up is closed. I can still offer a different shot.",
    )
    assert "closed" in results_of("film")[-1]
    assert not producer.steps.held


def test_keeping_the_earlier_clip_puts_back_the_scene_changed_before_drawing(
    planned: None, producer: ScriptedProducer
) -> None:
    producer.told("Make the second shot.", draw(2), "I started the picture.")
    producer.steps_run()
    producer.told("Film that shot.", film(2), "I started filming.")
    producer.steps_run()
    producer.told("Use this shot.", keep(2), "I kept it.")
    scene = Job.objects.get().scenes.get(number=2)
    original_shows = scene.shows
    previous = stale.current_clip(scene)
    assert previous is not None

    ask = "Try moving the mug much closer to the camera in scene 2."
    change = free_from_checked(plan_edits.scene_plan(scene).model_dump())
    change["shows"] = "The mug fills the foreground and hides the far edge of the table."
    producer.told(
        ask,
        file_change(ask),
        ("edit_scene", {"scene": 2, "scene_plan": change, "owner_asked": True}),
        draw(2, description=change["shows"]),
        "I started the closer picture.",
    )
    producer.steps_run()
    scene.refresh_from_db()
    assert scene.shows == change["shows"]

    producer.told(
        "Keep the earlier shot if this won't work.",
        keep(2, **{"try": 0}),
        "I kept the earlier shot.",
    )
    assert results_of("keep_clip")[-1].startswith("Kept the earlier clip")
    scene.refresh_from_db()
    assert scene.shows == original_shows
    current = stale.current_clip(scene)
    assert current is not None and current.file == previous.file

    new_line = "Now you can see what changed."
    scene.line = new_line
    scene.save(update_fields=["line"])
    assert not any(version.in_ad for version in card_versions.shown(scene))
    request = f'Change scene 2 to say "{new_line}".'
    producer.told(request, file_change(request), "I filed the new line.")
    filing = AskedChangeFiling.objects.latest("pk")
    assert filing.before_clip is not None and filing.before_clip.file == previous.file


def test_a_scene_note_photo_reaches_the_one_agents_draw(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel, api: APIClient
) -> None:
    job = Job.objects.get()
    number = max(item.number for item in library_of(job)) + 1
    note = "Scene 2: show the mug like in my photo."
    fake_model.respond("label_photo", LABELLED)
    fake_model.answer_unscripted("produce", lambda _: turn(says="I’ll use the photo in scene 2."))
    fake_model.respond(
        "produce",
        *scripted_turns(
            film(2),
            file_change(note),
            ("add_to_library", {"photos": [{"photo": 1, "shows": "The mug"}], "videos": []}),
            draw(2, picks=[{"library_item": number, "take": "Match the angle in this photo."}]),
        ),
    )
    sending_notes(api, producer.session_id, note, [2])

    assert "file_scene_change" in results_of("film")[-1]
    attachment = Attachment.objects.get(message__role="user", note_scene=2)
    assert attachment.settled_at is not None
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NOTE_PHOTO).exists()
    [photo] = [
        item
        for item in library_of(job)
        if isinstance(item.source, OwnerPhoto) and item.source.original == attachment.file
    ]
    producer.steps_run()
    assert photo.file in handoffs("draw_scene_picture")[-1]["pictures"]


def test_the_owner_change_uses_one_run_from_frame_edits_to_film(
    planned: None, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the second shot.", draw(2))
    producer.steps.run_held()

    request = "Bring the product closer and set it on the table at the end."
    producer.told(
        request,
        file_change(request),
        (
            "edit_scene_picture",
            {"scene": 2, "change": "Bring the product closer.", "keep": ["the table"]},
        ),
    )
    producer.steps.run_held()
    producer.told(
        "Set up the last frame, too.",
        (
            "make_end_picture",
            {"scene": 2, "change": "Set the product down.", "keep": ["the product"]},
        ),
    )
    producer.steps.run_held()
    scene = Job.objects.get().scenes.get(number=2)
    end = scene.produced.get(kind=ProducedItem.Kind.END_PICTURE)
    producer.told(
        "Film with those frames.",
        film(2, end_picture=end.pk, owner_asked=True, cut_cant_fix=MID_SHOT),
    )
    producer.steps.run_held()

    filing = AskedChangeFiling.objects.get()
    run = filing.runs.get()
    tools = ["edit_scene_picture", "make_end_picture", "film"]
    work = scene.steps.filter(tool_call__tool__in=tools)
    assert set(work.values_list("tool_call__tool", "tool_call__scene_run_id")) == {
        (tool, run.pk) for tool in tools
    }
    assert run.clips == 1
    (sent,) = handoffs("make_broll_clip")
    assert end.made_from is not None
    assert (sent["starting_picture"], sent["end_picture"]) == (end.made_from.file, end.file)
    (owner_clip,) = scene.produced.filter(kind=ProducedItem.Kind.CLIP)
    assert owner_clip.sent is not None and "end_picture_reason" not in owner_clip.sent
