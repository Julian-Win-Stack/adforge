"""Make a copy of a finished session (#566): the copy holds everything the original does,
takes the shop owner's notes as its own, and the original never changes."""

import uuid
from typing import Any

import pytest
from django.apps import apps
from django.db import models
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Card, CardPage, MoreAdsAsk
from activity.models import FixPointerEnd, PostAnswer, SharedAnswer
from activity.models import Row as ActivityRow
from agents.models import ReadProgress, ToolCall
from chat import messages, session_copy
from chat.models import (
    ChatDevNote,
    DevNote,
    Folder,
    MarkedVideo,
    Message,
    PictureProgress,
    Session,
    SharedVideo,
    StaffNote,
    StepLine,
)
from evals.owner_notes.chat import Chat
from gateway.fake import FakeModel, turn
from jobs.models import (
    HISTORICAL_SCENE_WORK,
    AgentFixTry,
    Job,
    PageCustomerPhotoRun,
    ProducedItem,
    ReferenceAdBreakdown,
    Scene,
    SceneStep,
)
from jobs.notices import warnings_for_ad
from jobs.work import end_card_parts
from outreach.models import AutomaticAd, Draft, ShopChat, WrongLink

from .archived_cards import (  # noqa: F401
    checked_cards,  # noqa: F401 (a fixture)
    edit_scene_fields,
    file_change,
    made_card_ad,
    saved_run,
)
from .conftest import results_of, shop_owner
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw

pytestmark = [pytest.mark.django_db(transaction=True)]

NOTE = "Scene 2 just sits there. The hand should turn the mug all the way round."
TURN = "The hand turns the mug all the way round."


def fix_scene_2(fake_model: FakeModel, session: Session) -> None:
    """The Producer files the owner note and makes the replacement clip in this chat."""
    chat = Chat(str(session.pk))
    fake_model.respond(
        "produce",
        turn(calls=[file_change(2, NOTE), draw(2, description=TURN)]),
        turn(says="I'm drawing scene 2."),
    )
    chat.say(NOTE)
    fake_model.respond(
        "produce", turn(calls=[film(2, owner_asked=True)]), turn(says="The scene is filming.")
    )
    chat.say("Please film the new picture.")
    fake_model.respond(
        "produce",
        turn(calls=[keep(2)]),
        turn(says="Scene 2 is fixed."),
    )
    chat.say("Keep the revised shot.")
    assert results_of("keep_clip")[-1].startswith("Kept")


def set_exact_line(fake_model: FakeModel, api: APIClient, session: Session, line: str) -> None:
    """Keep a checked owner script through the same chat path the copy must preserve."""
    scene = Scene.objects.get(job__session=session, number=2)
    plan = edit_scene_fields(scene, line=line)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "edit_scene",
                    {"scene": 2, "scene_plan": plan, "owner_asked": True},
                )
            ]
        ),
        turn(says="I’ll keep those exact words."),
    )
    response = api.post(
        f"/api/sessions/{session.pk}/messages/",
        {"text": f'Keep exactly "{line}" in scene 2.'},
        format="json",
    )
    assert response.status_code == 201, response.content


def snapshot(session: Session) -> dict[str, list[dict[str, Any]]]:
    """Every row of the session, every field, by table."""
    return {
        model._meta.label: list(model._base_manager.filter(pk__in=pks).order_by("pk").values())
        for model, pks in session_copy.rows_of(session).items()
    }


def assert_self_contained(copy: Session, original: Session) -> None:
    """No row of the copy is the original's, or links to one, by a field or inside JSON."""
    copied = session_copy.rows_of(copy)
    theirs = session_copy.rows_of(original)
    for model, pks in copied.items():
        assert not pks & theirs.get(model, set()), model
        for row in model._base_manager.filter(pk__in=pks):
            for field in model._meta.concrete_fields:
                target = field.related_model
                if field.is_relation and target in theirs:
                    linked = getattr(row, field.attname)
                    assert linked is None or linked in copied[target], (model, field.name)
            for (owner, name), paths in session_copy.IDS_IN_JSON.items():
                if owner is model:
                    for linked, target in session_copy.ids_in(getattr(row, name), paths):
                        assert linked not in theirs[target], (model, name, linked)


def test_a_copy_takes_a_note_and_the_original_stays_as_it_was(
    fake_model: FakeModel,
    made_card_ad: ProducedItem,  # noqa: F811
    api: APIClient,
) -> None:
    original = Session.objects.get()
    Session.objects.filter(pk=original.pk).update(
        folder=Folder.objects.create(name="Round 15", owner=shop_owner())
    )
    original.refresh_from_db()
    # Exact owner wording is text, including any numbers, rather than copied row ids.
    script = Scene.objects.get(job__session=original, number=2).line
    set_exact_line(fake_model, api, original, script)
    assert Scene.objects.get(job__session=original, number=2).owner_words == [script]
    # The archived fix and its verdict are stored data carried by the copy.
    step, fix = saved_run(Scene.objects.get(job__session=original, number=2))
    old_try = fix.tries.create(
        number=1,
        tool_call=step.tool_call,
        step=step,
        fix_check={"verdict": "failed", "reason": "The requested change was not made."},
    )
    # A scene the producer removed is kept with what was made for it, so it is copied too.
    Scene.with_removed.filter(job__session=original, number=3).update(removed_at=timezone.now())
    # A producer that worked here once leaves its marks; the copy starts with none.
    Session.objects.filter(pk=original.pk).update(
        producer_seen_at=timezone.now(), producer_copy=uuid.uuid4(), producer_beat_at=timezone.now()
    )
    # The end card's parts, kept on the job, go with it.
    job = Job.objects.get(session=original)
    Job.objects.filter(pk=job.pk).update(end_card=end_card_parts(job).record())
    breakdown = ReferenceAdBreakdown.objects.create(
        session=original,
        file="reference.mp4",
        duration=2,
        shots=[{"number": 1, "start": 0, "end": 2, "words": []}],
        hook="Question",
        pace="Slow",
    )
    before = snapshot(original)
    chat_before = api.get(f"/api/sessions/{original.pk}/").json()
    cards_before = api.get(f"/api/sessions/{original.pk}/scenes/").json()

    made = api.post(f"/api/sessions/{original.pk}/copy/")

    assert made.status_code == 201, made.content
    copy = Session.objects.get(pk=made.json()["id"])
    assert copy.name == f"Copy of {original.name}"
    assert copy.folder == original.folder
    assert Scene.objects.get(job__session=copy, number=2).owner_words == [script]
    copied_try = AgentFixTry.objects.get(
        agent_fix__step__scene__job__session=copy, agent_fix__step__kind=HISTORICAL_SCENE_WORK
    )
    assert copied_try.fix_check == old_try.fix_check
    assert not copy.producer_running
    assert copy.paused_at is None
    assert (copy.producer_seen_at, copy.producer_copy, copy.producer_beat_at) == (None, None, None)
    # The copy matches the original row for row, and links only to its own rows.
    assert {label: len(rows) for label, rows in snapshot(copy).items()} == {
        label: len(rows) for label, rows in before.items()
    }
    assert_self_contained(copy, original)
    assert Job.objects.get(session=copy).end_card == Job.objects.get(session=original).end_card
    assert Job.objects.get(session=copy).end_card["parts"]
    copied_breakdown = ReferenceAdBreakdown.objects.get(session=copy)
    assert copied_breakdown.file == breakdown.file
    assert copied_breakdown.shots == breakdown.shots
    assert copied_breakdown.created_at == breakdown.created_at
    ads = ProducedItem.objects.filter(kind="finished_ad").order_by("pk")
    assert [ad.end_card for ad in ads.filter(job__session=copy)] == [
        ad.end_card for ad in ads.filter(job__session=original)
    ]
    shown = api.get(f"/api/sessions/{copy.pk}/").json()
    assert [(m["role"], m["text"]) for m in shown["messages"]] == [
        (m["role"], m["text"]) for m in chat_before["messages"]
    ]
    # The scene cards show the same versions, with the same files: only row ids differ.
    cards = api.get(f"/api/sessions/{copy.pk}/scenes/").json()
    assert _without_ids(cards) == _without_ids(cards_before)
    assert any(version["url"] for card in cards for version in card["versions"])

    clips_before = ProducedItem.objects.filter(
        job__session=original, kind="clip", scene__number=2
    ).count()
    fix_scene_2(fake_model, copy)
    replacement = "This mug holds my favourite hot tea for easy mornings at home."
    set_exact_line(fake_model, api, copy, replacement)
    assert Scene.objects.get(job__session=copy, number=2).owner_words == [replacement]

    assert (
        ProducedItem.objects.filter(job__session=copy, kind="clip", scene__number=2).count()
        > clips_before
    )
    assert snapshot(original) == before
    assert api.get(f"/api/sessions/{original.pk}/").json() == chat_before
    assert_self_contained(copy, original)
    # A copy can be copied again.
    assert api.post(f"/api/sessions/{copy.pk}/copy/").status_code == 201


def _without_ids(found: Any) -> Any:
    """An API answer with the row ids it shows taken out."""
    if isinstance(found, dict):
        return {
            key: _without_ids(value)
            for key, value in found.items()
            if key not in ("clip", "scene_run")
        }
    if isinstance(found, list):
        return [_without_ids(value) for value in found]
    return found


def test_a_copy_keeps_the_customer_photo_snapshot_without_starting_another_read() -> None:
    original = Session.objects.create(owner=shop_owner())
    job = Job.start(original, product_url="https://shop.example/products/mug")
    product = job.product
    product.page_html_key = "page.html"
    product.save(update_fields=["page_html_key"])
    run = PageCustomerPhotoRun.objects.create(
        product=product,
        job=job,
        page_key=product.page_html_key,
        product_name="Mug",
        urls=["https://shop.example/customer.png"],
        status=PageCustomerPhotoRun.Status.RUNNING,
        taken_at=timezone.now(),
    )
    photo = product.photos.create(
        position=1,
        source_url=run.urls[0],
        file="customer.png",
        from_customer=True,
    )
    product.library.create(
        number=1, file=photo.file, source={"came_from": "customer_photo", "photo": photo.position}
    )

    copied = session_copy.copy(original)

    copied_run = PageCustomerPhotoRun.objects.get(product__session=copied)
    assert copied_run.product_id != product.pk
    assert copied_run.job.session_id == copied.pk
    assert copied_run.page_key == run.page_key
    assert copied_run.urls == run.urls
    assert copied_run.status == PageCustomerPhotoRun.Status.DONE
    assert copied_run.taken_at is None
    assert copied_run.product.photos.get().file == photo.file
    assert copied_run.product.library.get().source == {"came_from": "customer_photo", "photo": 1}
    run.refresh_from_db()
    assert run.status == PageCustomerPhotoRun.Status.RUNNING
    assert_self_contained(copied, original)


def test_copied_clip_ranges_name_the_copy_and_an_unmarked_moment_stays_pending() -> None:
    original = Session.objects.create(owner=shop_owner())
    job = Job.start(original)
    marked = job.scenes.create(number=1, status=Scene.Status.FINISHED)
    job.scenes.create(number=2, key_moment_seconds={"required": True})
    clip = job.produced.create(
        kind=ProducedItem.Kind.CLIP, scene=marked, file="saved-clip.mp4", seconds=5
    )
    marked.key_moment_seconds = {"clip": clip.pk, "start": 1, "end": 2}
    marked.clean_seconds = {"clip": clip.pk, "start": 0.5, "end": 4.5}
    marked.save(update_fields=["key_moment_seconds", "clean_seconds"])
    job.key_moment = marked
    job.save(update_fields=["key_moment"])

    copied_job = session_copy.copy(original).jobs.get()
    copied_clip = copied_job.produced.get(kind=ProducedItem.Kind.CLIP)
    copied_scene = copied_job.scenes.get(number=1)

    assert copied_clip.pk != clip.pk
    assert copied_clip.scene == copied_job.key_moment == copied_scene
    assert copied_scene.key_moment_seconds == {"clip": copied_clip.pk, "start": 1, "end": 2}
    assert copied_scene.clean_seconds == {"clip": copied_clip.pk, "start": 0.5, "end": 4.5}
    assert copied_job.scenes.get(number=2).key_moment_seconds == {"required": True}


@pytest.mark.parametrize("running", ["producer", "scene step"])
def test_a_session_still_working_is_not_copied(
    made_card_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    running: str,
) -> None:
    original = Session.objects.get()
    if running == "producer":
        Session.objects.update(producer_running=True)
    else:
        SceneStep.objects.filter(pk=SceneStep.objects.latest("pk").pk).update(
            status=SceneStep.Status.RUNNING
        )
    messages_before = Message.objects.count()

    refused = api.post(f"/api/sessions/{original.pk}/copy/")

    assert refused.status_code == 409
    assert "still" in refused.json()["detail"]
    assert Session.objects.count() == 1
    assert Message.objects.count() == messages_before
    assert [w["kind"] for w in warnings_for_ad(original.jobs.get())][-1] == "copy_refused"


def test_the_copy_keeps_opaque_provider_reasoning_unchanged(
    api: APIClient, session_id: str
) -> None:
    call = ToolCall.objects.create(
        session_id=session_id,
        agent="producer",
        tool="read_page",
        call_id="call_1",
        arguments={},
        finished_at=timezone.now(),
    )
    reasoning = [
        {
            "type": "reasoning",
            "id": f"rs_{call.pk}",
            "summary": [{"type": "summary_text", "text": "The product is a mug."}],
            "encrypted_content": "opaque-ciphertext",
        }
    ]
    call.reasoning_items = reasoning
    call.save(update_fields=["reasoning_items"])

    made = api.post(f"/api/sessions/{session_id}/copy/")

    assert made.status_code == 201, made.content
    copied = ToolCall.objects.get(session_id=made.json()["id"])
    assert copied.pk != call.pk
    assert copied.call_id == call.call_id
    assert copied.reasoning_items == reasoning
    call.refresh_from_db()
    assert call.reasoning_items == reasoning


def test_a_copy_keeps_the_saved_marked_preview(api: APIClient, session_id: str) -> None:
    session = Session.objects.get(pk=session_id)
    message = messages.add(session, role=Message.Role.USER, text="Look at the handle here.")
    handoff = {
        "text": "Fix 1: Look at the handle here.",
        "pictures": [
            {"label": "Fix 1: whole picture", "key": f"marked-fixes/{session_id}/whole.jpg"}
        ],
    }
    marked = MarkedVideo.objects.create(
        message=message,
        video_file="ad.mp4",
        label="Ad 1",
        finished_ad=True,
        ad=1,
        length=5,
        newest=True,
        producer_handoff=handoff,
    )

    made = api.post(f"/api/sessions/{session_id}/copy/")

    assert made.status_code == 201, made.content
    copied = MarkedVideo.objects.get(message__session_id=made.json()["id"])
    assert copied.pk != marked.pk
    assert copied.message_id != message.pk
    assert copied.producer_handoff == handoff


def test_every_table_that_belongs_to_a_session_is_copied() -> None:
    """A table added later that links to a session, a job or a scene, directly or through
    another table, fails here until the copy knows it: else a copy would quietly lose it."""
    belongs: set[type[models.Model]] = {Session}
    grew = True
    while grew:
        grew = False
        for model in apps.get_models(include_auto_created=True):
            if model not in belongs and any(
                field.is_relation and field.concrete and field.related_model in belongs
                for field in model._meta.get_fields()
            ):
                belongs.add(model)
                grew = True

    # Waiting lines and drawing progress belong to live work in the original chat. Shared
    # links stay with the original's videos, with what viewers answered under them: a copy
    # shares nothing until its owner says so.
    # An ask for more ads is the account's, and only names the chat it was asked from; so
    # are a Stripe card page, which names the chat it returns to, and its card. What a page
    # read has found so far only tells the original's ideas wait. A staff note stays with
    # the chat it was written on, with its statuses, and so do its dev notes. What
    # a person did stays with the chat it was done in, and so does what they answered under
    # its ads, and where its pointer at Mark a fix ended. The shop
    # it was matched to and that shop's drafts stay with the original too, and so does the mark
    # that AdForge makes its ad by itself: a copy is staff's own to answer. A video found in an
    # email to the wrong shop is about that email and the original's link.
    assert set(session_copy.MODELS) == belongs - {
        StepLine,
        ReadProgress,
        PictureProgress,
        SharedVideo,
        SharedAnswer,
        MoreAdsAsk,
        CardPage,
        Card,
        StaffNote,
        StaffNote.statuses.through,
        ChatDevNote,
        DevNote,
        ActivityRow,
        PostAnswer,
        FixPointerEnd,
        ShopChat,
        Draft.sessions.through,
        AutomaticAd,
        WrongLink,
    }


def test_every_json_field_of_a_copied_table_is_known_to_hold_row_ids_or_not() -> None:
    """A JSON field added later fails here until someone says whether it holds row ids:
    else the copy's would point back at the original's rows."""
    json_fields = {
        (model, field.name)
        for model in session_copy.MODELS
        for field in model._meta.concrete_fields
        if isinstance(field, models.JSONField)
    }

    assert json_fields == set(session_copy.IDS_IN_JSON) | session_copy.NO_IDS_IN_JSON
    assert not set(session_copy.IDS_IN_JSON) & session_copy.NO_IDS_IN_JSON
