"""The Producer addresses a scene by its ad and scene numbers through chat."""

from collections.abc import Callable
from pathlib import Path

import pytest
from django.db.models.signals import pre_save
from django.utils import timezone
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import AskedChangeFiling, ToolCall
from agents.tasks import restart_dead_producers
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import assembly, cast, colours, work
from jobs.library import OwnerPhoto, SentList, keep_sent_list, library_of
from jobs.models import Job, ProducedItem, Scene

from .conftest import (
    MUG_FRONT,
    MUG_SIDE,
    ScriptedProducer,
    facts_ok,
    handoffs,
    paid_for,
    photo,
    results_of,
)
from .legacy_records import historical_question
from .test_assembly import clip, music
from .test_fix_redesign_end_to_end import filed_note
from .test_mixed_assembly import _finished_clip
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_broll import checked  # noqa: F401 (a fixture)
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import free_plan_from, free_scene_from, plan, write_through_chat

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.usefixtures("producer_starts_page_read")
def test_two_ads_require_a_number_to_write_edit_and_read_the_right_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    session = Session.objects.get(pk=producer.session_id)
    Job.start(session)

    overlay = "A warm start to your morning"
    new_action = "The presenter warms both hands around the mug."
    arguments = plan()
    payload = free_plan_from(arguments)
    edit = {
        "scene": 1,
        "scene_plan": free_scene_from(arguments["scenes"][0]) | {"shows": new_action},
        "overlay": overlay,
    }
    producer.told(
        "Keep ad 1 as it is. In ad 2 scene 1, show the presenter warming her hands and "
        f'add the words "{overlay}".',
        ("see_page", {}),
        ("write_plan", payload | {"ad": 2}),
        ("edit_scene", edit),
        ("edit_scene", {**edit, "ad": 2}),
        ("read_ad", {"ad": 1, "scene": 1}),
        ("read_ad", {"ad": 2, "scene": 1}),
        ("read_ad", {"ad": 9, "scene": 1}),
        "I added the words to ad 2.",
    )

    _, saved = results_of("write_plan")
    assert saved.startswith("Saved 3 scenes with a total scene length of 14.5 seconds.")
    refused, edited = results_of("edit_scene")
    assert "this chat has 2 ads" in refused
    assert "say which ad number" in refused
    assert "Changed the plan" in edited
    ad_one, ad_two, absent = results_of("read_ad")
    assert overlay not in ad_one
    assert new_action not in ad_one
    assert overlay in ad_two
    assert new_action in ad_two
    assert "this chat has no ad 9" in absent
    assert results_of("see_page")[0].startswith("The product page as it stands:")


def test_see_returns_the_presenter_for_the_named_ad(producer: ScriptedProducer) -> None:
    session = Session.objects.get(pk=producer.session_id)
    first, second = Job.start(session), Job.start(session)
    for job, data in ((first, MUG_FRONT), (second, MUG_SIDE)):
        job.produced.create(
            kind=ProducedItem.Kind.PORTRAIT,
            version=1,
            file=file_store.save(f"presenter-{job.number}.png", data),
        )

    see_person = {"what": "person", "scene": None, "number": None}
    producer.told(
        "Look at the presenter for Ad 2.",
        ("see", see_person),
        ("see", {**see_person, "ad": 2}),
        "I can see the second ad's presenter.",
    )

    ambiguous, chosen = session.tool_calls.filter(tool="see").order_by("pk")
    assert "say which ad number" in ambiguous.result
    assert chosen.job_id == second.pk
    assert [picture["key"] for picture in chosen.pictures] == [second.produced.get().file]


def test_person_voice_checks_music_and_scene_work_stay_on_the_named_ad(
    producer: ScriptedProducer, fake_model: FakeModel, page_read: str
) -> None:
    session = Session.objects.get(pk=producer.session_id)
    first = session.jobs.get(number=1)
    second = Job.start(session)
    for job in (first, second):
        job.person_gender = Job.PersonGender.WOMAN
        job.person_looks = "A woman in her thirties with black hair."
        job.person_voice = "A calm, clear voice."
        job.product_colour = "cream"
        job.product_photos = [1]
        job.save(
            update_fields=[
                "person_gender",
                "person_looks",
                "person_voice",
                "product_colour",
                "product_photos",
            ]
        )
    first_scene = first.scenes.create(
        number=1, line="Here is the mug I use at home and take to work every morning."
    )
    line = "I reach for this stoneware mug every morning because it holds all my tea."
    second_scene = second.scenes.create(
        number=1,
        kind=Scene.Kind.TALKING,
        shows="A presenter holds the mug to camera.",
        on_screen="talking",
        sound="speaking",
        starts_from="drawn",
        saved_person_in_shot=True,
        line=line,
        seconds=8,
    )

    fake_model.respond("fact_check", facts_ok(1))
    producer.told(
        "Make the person and music and check the lines for ad 2.",
        ("create_person", {"ad": 2}),
        ("run_planning_checks", {"ad": 2}),
        ("create_music", {"ad": 2, "mood": "Soft acoustic guitar"}),
        "Ad 2 is ready to film.",
    )
    assert handoffs("fact_check")[-1]["lines"][0]["line"] == line
    assert second.produced.filter(kind=ProducedItem.Kind.PORTRAIT).exists()
    assert second.produced.filter(kind=ProducedItem.Kind.MUSIC).exists()

    voice = "A gentle, low voice."
    change = {"ad": 2, "remake": "voice", "voice": voice}
    producer.told("Change only ad 2's voice.", ("remake_person", change), "I can do that.")
    asked = ToolCall.objects.get(tool="remake_person")
    reply = "Yes, remake the voice for ad 2."
    producer.told(
        reply,
        ("remake_person", {**change, "approval": asked.pk, "confirmation": reply}),
        "The voice for ad 2 is updated.",
    )
    second.refresh_from_db()
    assert second.person_voice == voice

    note = "Keep the handle visible in ad 2."
    _, filing = filed_note(1, note, note)
    producer.told(
        note,
        ("file_scene_change", filing | {"ad": 2}),
        draw(1),
        draw(1, ad=2, description=note),
        "I started the new picture for ad 2.",
    )
    ambiguous, started = results_of("draw_scene_picture")
    assert "say which ad number" in ambiguous and started.startswith("Started")
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.woken("Ad 2's picture is ready.")
    fake_model.respond("transcribe_line", {"text": line})
    producer.told("Film that view.", film(1, ad=2, description=note, owner_asked=True))
    producer.woken("Ad 2's clip is ready.")
    filed = AskedChangeFiling.objects.get()
    assert filed.coverage.scene_id == second_scene.pk and filed.owner_message.text == note
    assert note in handoffs("make_broll_clip")[-1]["prompt"]
    assert voice.rstrip(".") in handoffs("make_broll_clip")[-1]["prompt"]

    producer.told(
        "Put ad 2 together and read back its first scene.",
        keep(1, ad=2),
        ("assemble_ad", {"ad": 2}),
        ("see", {"ad": 2, "scene": None, "what": "finished_ad", "number": None}),
        ("read_ad", {"ad": 2, "scene": 1}),
        "Here is the finished ad 2.",
    )
    clip = second_scene.produced.get(kind=ProducedItem.Kind.CLIP)
    assert clip.sent is not None and clip.sent["voice_words"] == work.voice_words(second)
    finished = second.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert finished.cuts[0]["clip"] == clip.pk
    assert line in results_of("read_ad")[0]
    first.refresh_from_db()
    first_scene.refresh_from_db()
    assert first.person_voice == "A calm, clear voice."
    assert not first_scene.fact_checked
    assert not first.produced.exists()


@pytest.mark.usefixtures("producer_starts_page_read")
def test_each_ad_waits_for_its_own_review_even_when_the_producer_restarts(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    tmp_path: Path,
    say: Callable[..., None],
    api: APIClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    session = Session.objects.get(pk=producer.session_id)
    first, second = session.jobs.get(), Job.start(session)
    producer.told(
        "Plan my second ad.",
        ("write_plan", free_plan_from(plan()) | {"ad": 2}),
        "The second ad is planned.",
    )
    second.refresh_from_db()
    source = clip(tmp_path, "made-scene", seconds=5)
    track = file_store.save("music.wav", music(tmp_path, seconds=18).read_bytes())
    for job in (first, second):
        for scene in job.scenes.order_by("number"):
            _finished_clip(scene, source, 5, last_word=1.8)
            keep_sent_list(
                scene.produced.get(kind=ProducedItem.Kind.CLIP),
                SentList(
                    colour=colours.NONE,
                    pictures=[],
                    pieces=[],
                    left_out=[],
                    recolours=[],
                    prompt=scene.shows,
                    voice_words=work.scene_speech(scene)[0],
                ),
            )
        job.produced.create(kind=ProducedItem.Kind.MUSIC, file=track, seconds=18)

    def join_at_its_boundary(*arguments: str) -> None:
        Path(arguments[-1]).write_bytes(source.read_bytes())

    monkeypatch.setattr(assembly, "_ffmpeg", join_at_its_boundary)

    def shown() -> list[int]:
        return [
            file["ad"]
            for message in api.get(f"/api/sessions/{session.pk}/messages/").json()
            for file in message["attachments"]
            if file["finished_ad"]
        ]

    looks = {"what": "finished_ad", "scene": None, "number": None}
    producer.told(
        "Put both ads together.",
        ("assemble_ad", {"ad": 1}),
        ("assemble_ad", {"ad": 2}),
        ("see", {**looks, "ad": 1}),
        "The first ad is ready.",
    )
    assert shown() == [1], results_of("assemble_ad")
    assert len(results_of("assemble_ad")) == 2
    assert second.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1, results_of(
        "assemble_ad"
    )

    fake_model.respond("produce", turn(calls=[("see", {**looks, "ad": 2})]), WorkerStopped())
    with pytest.raises(WorkerStopped):
        say("Keep going with the second ad.")
    assert shown() == [1]

    the_producer_died(producer.session_id)
    fake_model.respond("produce", turn(says="The second ad is ready."))
    restart_dead_producers()

    assert shown() == [1, 2], results_of("see")
    assert first.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1
    assert second.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1


@pytest.mark.usefixtures("checked")
def test_interrupted_single_ad_tool_keeps_its_destination_after_a_second_ad_starts(
    fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(calls=[("create_music", {"mood": "Soft acoustic guitar"})]))
    interrupted = the_worker_stops(
        pre_save, ProducedItem, when=lambda item: item.kind == ProducedItem.Kind.MUSIC
    )
    with interrupted, pytest.raises(WorkerStopped):
        say("Make the music for my ad.")
    session = Session.objects.get(pk=session_id)
    second = Job.start(session)
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="Ad 1's music is ready."))

    restart_dead_producers()

    assert paid_for().count("make_music") == 1
    receipt = ModelCall.objects.get(purpose="make_music")
    assert receipt.output is not None
    first = session.jobs.get(number=1)
    assert first.produced.get(kind=ProducedItem.Kind.MUSIC).file == receipt.output["file"]
    assert not second.produced.exists()


@pytest.mark.usefixtures("checked")
def test_a_reply_approves_one_voice_offer_and_leaves_ambiguous_offers_waiting(
    producer: ScriptedProducer, tmp_path: Path
) -> None:
    session = Session.objects.get(pk=producer.session_id)
    first = session.jobs.get(number=1)
    second = Job.start(session)
    second.cast = first.cast
    second.save(update_fields=["cast"])
    opening = first.scenes.get(number=1)
    other = second.scenes.create(
        number=1,
        kind=Scene.Kind.TALKING,
        shows=opening.shows,
        line=opening.line,
        people=["presenter"],
        speaker="presenter",
        on_screen="talking",
        sound="speaking",
        seconds=opening.seconds,
    )
    source = clip(tmp_path, "voice-offer-source", seconds=5)
    for scene in (opening, other):
        _finished_clip(scene, source, 5, last_word=1.8)

    def voice(job: Job) -> str:
        job.refresh_from_db()
        return cast.members(job)[0].voice

    def requests(one: str, two: str) -> list[tuple[str, dict[str, object]]]:
        return [
            ("remake_person", {"ad": ad, "name": "presenter", "remake": "voice", "voice": text})
            for ad, text in enumerate((one, two), 1)
        ]

    def confirmed(reply: str) -> list[tuple[str, dict[str, object]]]:
        return [
            ("remake_person", {**call.arguments, "approval": call.pk, "confirmation": reply})
            for call in session.tool_calls.filter(
                tool="remake_person", result__startswith="voice-change-quote:"
            )
        ]

    original = voice(first)
    pending = requests("A soft voice.", "A clear voice with a low pitch.")
    producer.told("Could both ads use a different voice?", *pending, "I posted one request per ad.")
    questions = session.messages.filter(role=Message.Role.AGENT).values_list("text", flat=True)
    confirmations = confirmed("Yes, go ahead.")
    producer.told("Yes, go ahead.", *confirmations, "Please tell me which ad.")
    assert voice(first) == voice(second) == original
    assert any("ad 1" in text.lower() and "voice" in text for text in questions)
    assert any("ad 2" in text.lower() and "voice" in text for text in questions)

    reply = "Yes, go ahead with ad 2."
    one, two = confirmed(reply)
    producer.told(
        reply,
        ("remake_person", {**one[1], "ad": 2}),
        one,
        two,
        "I changed the voice of ad 2.",
    )
    wrong_ad = results_of("remake_person")[-3]
    assert "approval request does not exist in this ad" in wrong_ad
    assert voice(first) == original
    assert voice(second) == "A clear voice with a low pitch."

    reply = "Yes, go ahead with the remaining request."
    one, _ = confirmed(reply)
    producer.told(reply, one, "I also changed the voice of ad 1.")
    assert voice(first) == "A soft voice."


@pytest.mark.usefixtures("checked")
def test_a_scene_question_takes_only_the_files_cited_for_its_ad(
    producer: ScriptedProducer, fake_model: FakeModel, session_id: str
) -> None:
    question = historical_question(session_id)
    session = Session.objects.get(pk=session_id)
    second = Job.start(session)
    other_scene = second.scenes.create(number=2, line=question.scene.line, fact_checked=True)
    other = "Here is a separate photo for ad 2."
    producer.told(other, "Thanks.", photos=[("second.png", photo(1))])
    answer = "Here is the missing view for ad 1."
    note = filed_note(2, answer, "Use this view.")
    producer.told(
        answer,
        note,
        ("file_scene_change", note[1] | {"ad": 9}),
        ("add_to_library", {"photos": [{"photo": 2, "shows": "The missing view"}], "videos": []}),
        ("file_scene_change", note[1] | {"ad": 1}),
        "I'll use the photo in ad 1.",
        photos=[("first.png", photo(2))],
    )
    ambiguous, absent, filed = results_of("file_scene_change")
    assert "say which ad number" in ambiguous and "this chat has no ad 9" in absent
    assert filed.startswith("Filed the owner's change")
    filing = AskedChangeFiling.objects.get()
    assert filing.coverage.scene_id == question.scene_id and filing.owner_message.text == answer
    upload = Attachment.objects.get(message__session=session, message__text=answer)
    [cleaning] = handoffs("make_reference_photo_picture")
    assert cleaning["pictures"] == [upload.file]
    [item] = [
        item for item in library_of(question.scene.job) if isinstance(item.source, OwnerPhoto)
    ]
    assert item.source == OwnerPhoto(original=upload.file) and item.file != upload.file

    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told(
        "Draw scene 2 in ad 1 with that view.",
        draw(2, ad=1, picks=[{"library_item": item.number, "take": "Match this view."}]),
    )
    producer.woken("Ad 1's picture is ready.")
    [drawing] = handoffs("draw_scene_picture")
    assert item.file in drawing["pictures"]
    assert not other_scene.steps.exists() and not other_scene.produced.exists()


def test_a_removed_scene_does_not_block_more_product_photos(
    producer: ScriptedProducer, page_read: str
) -> None:
    session = Session.objects.get(pk=producer.session_id)
    first = session.jobs.get(number=1)
    first.scenes.create(number=1, line="An earlier plan.", removed_at=timezone.now())
    Job.start(session)

    producer.told(
        "Here is another photo of the product.",
        ("use_photos", {"photos": [{"photo": 1, "shows": "the product"}]}),
        "I added it to the library.",
        photos=[("extra.png", photo(1))],
    )
    assert "Added 1 of the shop owner's photos" in results_of("use_photos")[0]
