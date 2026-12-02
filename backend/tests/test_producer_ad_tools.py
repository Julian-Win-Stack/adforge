"""The Producer addresses a scene by its ad and scene numbers through chat."""

from collections.abc import Callable
from pathlib import Path

import pytest
from django.db.models.signals import pre_save
from django.utils import timezone
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from agents.tasks import restart_dead_producers
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import assembly
from jobs.models import Job, ProducedItem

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
from .test_mixed_assembly import _finished_clip
from .test_producer_broll import checked  # noqa: F401 (a fixture)
from .test_producer_restarts import WorkerStopped, the_producer_died, the_worker_stops
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, plan, write_through_chat

pytestmark = pytest.mark.django_db(transaction=True)


def test_two_ads_require_a_number_to_write_edit_and_read_the_right_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())
    session = Session.objects.get(pk=producer.session_id)
    Job.start(session)

    overlay = "A warm start to your morning"
    new_action = "The presenter warms both hands around the mug."
    edit = {"scene": 1, "scene_plan": {**MIXED_SCENES[0], "shows": new_action}, "overlay": overlay}
    producer.told(
        "Keep ad 1 as it is. In ad 2 scene 1, show the presenter warming her hands and "
        f'add the words "{overlay}".',
        ("see_page", {}),
        ("write_plan", {**plan(), "ad": 2}),
        ("edit_scene", edit),
        ("edit_scene", {**edit, "ad": 2}),
        ("read_ad", {"ad": 1, "scene": 1}),
        ("read_ad", {"ad": 2, "scene": 1}),
        ("read_ad", {"ad": 9, "scene": 1}),
        "I added the words to ad 2.",
    )

    _, saved = results_of("write_plan")
    assert saved == "Saved 3 scenes with a total scene length of 14.5 seconds."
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
    second_scene = second.scenes.create(number=1, line=line)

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
        ("remake_person", {**change, "cost_quote": asked.pk, "confirmation": reply}),
        "The voice for ad 2 is updated.",
    )
    second.refresh_from_db()
    assert second.person_voice == voice

    start = "Film ad 2 scene 1."
    producer.told(
        start,
        ("start_scene_agent", {"ad": 2, "scene": 1, "instruction": start, "quotes": [start]}),
        "Ad 2 is filming.",
    )
    note = "Keep the handle visible in ad 2."
    producer.told(
        note,
        (
            "pass_note",
            {"ad": 2, "scenes": [{"scene": 1, "instruction": note, "quotes": [note]}]},
        ),
        "I passed on your note.",
    )
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("transcribe_line", lambda _: {"text": line})
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
    )
    producer.woken("Ad 2 scene 1 is ready.")
    assert note in str(handoffs("scene_agent"))

    producer.told(
        "Put ad 2 together and read back its first scene.",
        ("assemble_ad", {"ad": 2}),
        ("read_ad", {"ad": 2, "scene": 1}),
        "Here is the finished ad 2.",
    )
    clip = second_scene.produced.get(kind=ProducedItem.Kind.CLIP)
    finished = second.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert finished.cuts[0]["clip"] == clip.pk
    assert line in results_of("read_ad")[0]
    first.refresh_from_db()
    first_scene.refresh_from_db()
    assert first.person_voice == "A calm, clear voice."
    assert not first_scene.fact_checked
    assert not first.produced.exists()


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
        "Plan my second ad.", ("write_plan", {**plan(), "ad": 2}), "The second ad is planned."
    )
    source = clip(tmp_path, "made-scene", seconds=5)
    track = file_store.save("music.wav", music(tmp_path, seconds=18).read_bytes())
    for job in (first, second):
        for scene in job.scenes.order_by("number"):
            _finished_clip(scene, source, 5, last_word=1.8)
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
    assert shown() == [1]

    fake_model.respond("produce", turn(calls=[("see", {**looks, "ad": 2})]), WorkerStopped())
    with pytest.raises(WorkerStopped):
        say("Keep going with the second ad.")
    assert shown() == [1]

    the_producer_died(producer.session_id)
    fake_model.respond("produce", turn(says="The second ad is ready."))
    restart_dead_producers()

    assert shown() == [1, 2]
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
    producer: ScriptedProducer,
) -> None:
    session = Session.objects.get(pk=producer.session_id)
    first = session.jobs.get(number=1)
    second = Job.start(session)
    second.person_gender = first.person_gender
    second.person_looks = first.person_looks
    second.person_voice = first.person_voice
    second.save(update_fields=["person_gender", "person_looks", "person_voice"])
    second.scenes.create(number=1, line=first.scenes.get(number=1).line)
    producer.told("Make the person for ad 2.", ("create_person", {"ad": 2}), "The person is ready.")

    def requests(one: str, two: str) -> list[tuple[str, dict[str, object]]]:
        return [
            ("remake_person", {"ad": ad, "remake": "voice", "voice": text})
            for ad, text in enumerate((one, two), 1)
        ]

    def confirmed(reply: str) -> list[tuple[str, dict[str, object]]]:
        return [
            ("remake_person", {**call.arguments, "cost_quote": call.pk, "confirmation": reply})
            for call in session.tool_calls.filter(
                tool="remake_person", result__startswith="voice-change-quote:"
            )
        ]

    original = first.person_voice
    pending = requests("A soft voice.", "A clear voice with a low pitch.")
    producer.told("Could both ads use a different voice?", *pending, "I posted one request per ad.")
    questions = session.messages.filter(role=Message.Role.AGENT).values_list("text", flat=True)
    confirmations = confirmed("Yes, go ahead.")
    producer.told("Yes, go ahead.", *confirmations, "Please tell me which ad.")
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.person_voice == second.person_voice == original
    assert any("ad 1" in text.lower() and "voice" in text for text in questions)
    assert any("ad 2" in text.lower() and "voice" in text for text in questions)

    reply = "Yes, go ahead with ad 2."
    producer.told(reply, *confirmed(reply), "I changed the voice of ad 2.")
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.person_voice == original
    assert second.person_voice == "A clear voice with a low pitch."

    reply = "Yes, go ahead with the remaining request."
    one, _ = confirmed(reply)
    producer.told(reply, one, "I also changed the voice of ad 1.")
    first.refresh_from_db()
    assert first.person_voice == "A soft voice."


@pytest.mark.usefixtures("checked")
def test_a_scene_question_takes_only_the_files_cited_for_its_ad(
    producer: ScriptedProducer, session_id: str
) -> None:
    question = historical_question(session_id)
    session = Session.objects.get(pk=session_id)
    second = Job.start(session)
    second.scenes.create(number=2, line=question.scene.line, fact_checked=True)
    other = "Here is a separate photo for ad 2."
    producer.told(other, "Thanks.", photos=[("second.png", photo(1))])
    answer = "Here is the missing view for ad 1."
    note = {"scene": 2, "instruction": "Use this view.", "quotes": [answer]}
    producer.told(
        answer,
        ("pass_note", {"ad": 1, "scenes": [{**note, "ad": 2}]}),
        ("pass_note", {"ad": 1, "scenes": [note]}),
        "I sent the photo to ad 1.",
        photos=[("first.png", photo(2))],
    )
    wrong, handed = results_of("pass_note")
    assert wrong.startswith("Refused:") and "scenes.0.ad" in wrong
    assert "Handed the owner's answer" in handed
    question.refresh_from_db()
    assert question.answer is not None
    assert question.answer["words"] == answer
    first_upload = Attachment.objects.get(message__session=session, message__text=answer)
    assert question.answer["photos"] == [first_upload.file]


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
