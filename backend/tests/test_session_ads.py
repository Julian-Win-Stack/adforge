"""Numbered ads sharing one chat and Product."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.owner_quotes import check_session_quotes
from agents.tasks import run_scene_step, wake_producer
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import BlockedBySafetyFilter, Said
from jobs import notices, work
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import READABLE, handoffs, photo, results_of

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _clips(job: Job, line: str) -> tuple[ProducedItem, ProducedItem]:
    scene = job.scenes.create(number=1, line=line, status=Scene.Status.FINISHED)
    assert job.session is not None
    call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        call_id=f"filmed-ad-{job.number}-scene-1",
        tool="start_scene_agent",
        arguments={"scene": 1},
        finished_at=timezone.now(),
    )
    filmed = scene.steps.create(
        tool_call=call,
        kind=SceneStep.Kind.CLIP,
        status=SceneStep.Status.FINISHED,
        **SceneStep.snapshot(scene),
    )
    made = (
        scene.produced.create(
            job=job,
            step=filmed,
            kind=ProducedItem.Kind.CLIP,
            version=1,
            file=f"ad-{job.number}-first.mp4",
        ),
        scene.produced.create(
            job=job,
            step=filmed,
            kind=ProducedItem.Kind.CLIP,
            version=2,
            file=f"ad-{job.number}-second.mp4",
            ruling={"verdict": "unsure"},
        ),
    )
    return made


def test_a_chat_lists_both_ads_and_uses_the_clip_on_the_named_card(
    api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    session = Session.objects.get(pk=session_id)
    first = Job.start(session)
    second = Job.start(session)
    _, first_clip = _clips(first, "The mug keeps your coffee warm.")
    earlier_second, later_second = _clips(second, "The mug is made from stoneware.")
    path = f"/api/sessions/{session_id}/scenes/"
    rows = api.get(path).json()
    assert [(row["ad"], row["scene"]) for row in rows] == [(1, 1), (2, 1)]
    assert [row["versions"][-1]["clip"] for row in rows] == [first_clip.pk, later_second.pk]
    first_card = rows[0]

    right = {"clip": later_second.pk, "choice": "right"}
    assert api.post(f"{path}1/check/", right, format="json").status_code == 404
    checked = api.post(f"{path}1/check/?ad=2", right, format="json")
    assert checked.status_code == 200, checked.json()
    assert checked.json()["versions"][-1]["owner_check"] == "right"

    fake_model.respond("produce", turn(says="I kept the first clip for ad two."))
    used = api.post(f"{path}1/use/?ad=2", {"version": 1}, format="json")
    assert used.status_code == 200, used.json()
    rows = api.get(path).json()
    assert rows[0] == first_card
    assert [row["clip"] for row in rows[1]["versions"] if row["in_ad"]] == [earlier_second.pk]


def test_the_producer_sees_the_shared_page_facts_and_each_ads_own_plan_and_versions(
    session_id: str, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    session = Session.objects.get(pk=session_id)
    first = Job.start(session)
    second = Job.start(session)
    first.product.page_text = "The shop lists a twelve-ounce stoneware mug."
    first.product.save(update_fields=["page_text"])
    plans = [
        (first, "Coffee at home", "Meet the mug for your morning coffee."),
        (second, "An afternoon break", "Pour yourself a warm cup of tea."),
    ]
    current = []
    for job, idea, line in plans:
        job.idea = idea
        job.save(update_fields=["idea"])
        _, latest = _clips(job, line)
        current.append(latest.pk)
    fake_model.respond(
        "produce",
        turn(calls=[("read_ad", {"ad": ad, "scene": 1}) for ad in (1, 2)]),
        turn(says="Both ads have two versions of scene one."),
    )

    say("What have we made for the two ads?")

    snapshot = handoffs("produce")[-1]["snapshot"]
    # The page's words come once from the tool that read them, not every turn (#1390).
    assert first.product.page_text not in snapshot
    assert snapshot.count("Stock:") == 1
    first_ad, second_ad = snapshot.split("\nAd 2\n", 1)
    assert "\nAd 1\n" in first_ad
    for note, clip, (_, idea, _) in zip((first_ad, second_ad), current, plans, strict=True):
        assert idea in note
        assert f"Clip {clip}." in note
    for read, (_, _, line) in zip(results_of("read_ad"), plans, strict=True):
        assert line in read
        assert "v1" in read and "v2" in read


def _step(job: Job, session: Session) -> SceneStep:
    scene = job.scenes.create(number=1, line="The mug is made of durable stoneware.")
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        call_id=f"ad-{job.number}-scene-1",
        tool="start_scene_agent",
        arguments={"scene": 1},
        result="Started the scene agent.",
        finished_at=timezone.now(),
    )
    return scene.steps.create(tool_call=call, kind=SceneStep.Kind.STARTING_PICTURE, line=scene.line)


def test_the_producer_takes_a_turn_when_the_last_step_of_a_different_ad_finishes(
    session_id: str, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    session = Session.objects.get(pk=session_id)
    first = _step(Job.start(session), session)
    second = _step(Job.start(session), session)
    result = "The scene agent made the starting picture."

    def finished() -> None:
        # The finishing worker commits its result while the Producer is taking a turn.
        second.status = SceneStep.Status.FINISHED
        second.finished_at = timezone.now()
        second.result = result
        second.save(update_fields=["status", "finished_at", "result"])
        wake_producer(session_id)

    fake_model.respond(
        "produce",
        meanwhile(finished, turn(says="Both ads are underway.")),
        turn(says="The picture for ad two is ready."),
    )
    say("How are the ads going?")

    seen = handoffs("produce")
    assert len(seen) == 2
    told = [
        entry["text"]
        for entry in seen[-1]["conversation"]
        if entry["kind"] == "step_finished" and not entry.get("passive")
    ]
    assert len(told) == 1
    assert "ad 2, scene 1" in told[0].lower() and result in told[0]
    first.refresh_from_db()
    assert first.status == SceneStep.Status.RUNNING


def test_finishing_the_first_ad_does_not_hide_the_second_ads_unmade_scene(
    session_id: str, fake_model: FakeModel, say: Callable[..., None], settings: Settings
) -> None:
    settings.PRODUCER_MOST_NUDGES = 1
    session = Session.objects.get(pk=session_id)
    _clips(Job.start(session), "This mug keeps your coffee warm.")
    Job.start(session).scenes.create(number=1, line="This is the mug for the afternoon.")
    fake_model.respond(
        "produce",
        turn(says="The first ad is ready."),
        turn(says="I have the second ad's first scene left to film."),
    )

    say("How are the ads going?")

    turns = handoffs("produce")
    assert len(turns) == 2
    [left] = [
        entry["text"]
        for entry in turns[-1]["conversation"]
        if entry["kind"] == "step_finished" and not entry.get("passive")
    ]
    assert "ad 2, scene 1" in left.lower() and "clip" in left.lower()


@pytest.mark.parametrize(
    "barrier", ["running", "ad question", "Product question", "optional Product card"]
)
def test_only_shared_barriers_hold_the_idle_ad(
    barrier: str,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    settings: Settings,
) -> None:
    settings.PRODUCER_MOST_NUDGES = 2
    session = Session.objects.get(pk=session_id)
    first = Job.start(session)
    Job.start(session).scenes.create(number=1, line="A mug for the afternoon.")

    def something_to_wait_for() -> None:
        if barrier in {"running", "optional Product card"}:
            _step(first, session)
            if barrier == "optional Product card":
                notices.post_notice(
                    first.product,
                    notices.PRODUCT_CARD_FAILED,
                    "Scenes will be drawn without a known product size.",
                    Message.Level.PROBLEM,
                )
            return
        first.scenes.create(number=1, line="A mug for the morning.")
        kind = (
            notices.NO_PRODUCT_PHOTO
            if barrier == "Product question"
            else notices.PRODUCT_OPTION_WITHOUT_PHOTO
        )
        notices.post_notice(first, kind, "Could you send another photo?", Message.Level.INFO)

    fake_model.respond(
        "produce",
        meanwhile(something_to_wait_for, turn(says="I am working through the ads.")),
        turn(says="I can work on the second ad's first scene."),
    )
    say("Can you carry on?")

    given = handoffs("produce")
    if barrier == "Product question":
        assert len(given) == 1
        return
    assert len(given) == 2
    [left] = [
        entry["text"]
        for entry in given[-1]["conversation"]
        if entry["kind"] == "step_finished" and not entry.get("passive")
    ]
    assert "ad 2, scene 1" in left.lower() and "ad 1" not in left.lower()


@pytest.mark.parametrize("ads", [1, 2])
def test_the_producer_gets_explicit_ad_context_without_changing_the_owners_words(
    ads: int, api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    session = Session.objects.get(pk=session_id)
    for _ in range(ads):
        Job.start(session)
    words = "Let the handle face left."
    fake_model.respond("produce", turn(says="I'll change the handle."))

    sent = api.post(
        f"/api/sessions/{session_id}/messages/", {"ad": ads, "text": words}, format="json"
    )

    assert sent.status_code == 201, sent.json()
    conversation = handoffs("produce")[-1]["conversation"]
    assert [each["text"] for each in conversation if each.get("by") == "user"] == [words]
    scoped = [
        each["text"]
        for each in conversation
        if each["kind"] == "step_finished" and not each.get("passive")
    ]
    if ads == 2:
        assert len(scoped) == 1 and "ad 2" in scoped[0].lower()
    else:
        assert not scoped
    [quote] = check_session_quotes(session, [words])
    assert quote.message.text == quote.text == words


def test_a_failed_step_in_the_second_ad_wakes_the_producer_with_its_ad_and_scene(
    api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    session = Session.objects.get(pk=session_id)
    _step(Job.start(session), session)
    second = _step(Job.start(session), session)
    fake_model.respond("produce", turn(says="I need a different approach for ad two."))

    # This persisted step predates scene agents and is failed by the current worker.
    run_scene_step(second.pk)

    [turn_taken] = handoffs("produce")
    [failure] = [
        entry["text"]
        for entry in turn_taken["conversation"]
        if entry["kind"] == "step_finished" and not entry.get("passive")
    ]
    assert "background step failed" in failure.lower()
    assert "ad 2, scene 1" in failure.lower()
    rows = api.get(f"/api/sessions/{session_id}/messages/").json()
    [ended] = [row for row in rows if row["step"] is not None]
    assert ended["ad"] == ended["step"]["ad"] == 2


def test_the_ad_number_travels_with_the_work_shown_in_chat(api: APIClient, session_id: str) -> None:
    session = Session.objects.get(pk=session_id)
    Job.start(session)
    second = Job.start(session)
    picture = second.produced.create(kind=ProducedItem.Kind.PERSON_IN_ROOM, file="person.png")

    work.show_once(second, [picture])

    [shown] = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert shown["ad"] == shown["attachments"][0]["ad"] == 2


def test_chat_notices_are_kept_before_it_has_an_ad(
    api: APIClient,
    session_id: str,
    settings: Settings,
    fake_model: FakeModel,
    say: Callable[..., None],
    product_page_url: str,
) -> None:
    settings.PRODUCER_FILTER_RETRY_SECONDS = []
    fake_model.respond("produce", BlockedBySafetyFilter("AI service refused the first turn"))

    say("Can you help me make an ad?")

    path = f"/api/sessions/{session_id}/"
    warnings = api.get(f"{path}warnings/").json()
    by_kind = {warning["kind"]: warning["text"] for warning in warnings}
    visible = [
        item["text"] for item in api.get(f"{path}messages/").json() if item["role"] == "notice"
    ]
    assert by_kind[notices.AD_BLOCKED_BY_FILTER.name] in visible
    assert by_kind[notices.PRODUCER_GAVE_UP.name] not in visible
    assert not Job.objects.exists()

    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})]),
        turn(says="I read the product page."),
    )
    say(product_page_url)
    first = Job.objects.get()
    assert first.product.product_url == product_page_url
    assert by_kind[notices.AD_BLOCKED_BY_FILTER.name] in [
        warning["text"] for warning in first.product.warnings
    ]


def _two_ads_with_scenes(session_id: str, scenes: int = 2) -> None:
    session = Session.objects.get(pk=session_id)
    for _ in range(2):
        job = Job.start(session)
        for number in range(1, scenes + 1):
            job.scenes.create(number=number, line=f"Scene {number} of ad {job.number}.")


def _send_note_files(
    api: APIClient,
    session_id: str,
    field: str,
    ads: list[int] | None,
    scenes: list[int],
    **more: Any,
) -> Any:
    kind = "photo" if field == "photos" else "video"
    files = [
        SimpleUploadedFile(f"{kind}{n}.png", photo(n), content_type="image/png")
        if kind == "photo"
        else SimpleUploadedFile(f"{kind}{n}.mp4", b"an owner video", content_type="video/mp4")
        for n in range(1, len(scenes) + 1)
    ]
    data: dict[str, Any] = {"text": "Use these.", field: files, f"{kind}_scenes": scenes, **more}
    if ads is not None:
        data[f"{kind}_ads"] = ads
    return api.post(f"/api/sessions/{session_id}/messages/", data, format="multipart")


def _owner_words_read(fake_model: FakeModel) -> str:
    return next(
        item.text
        for item in reversed(fake_model.turns_taken[-1].handoff.conversation)
        if isinstance(item, Said) and item.by == "user"
    )


@pytest.mark.parametrize("field", ["photos", "videos"])
def test_one_message_carries_note_files_for_scenes_of_two_ads(
    api: APIClient, session_id: str, fake_model: FakeModel, field: str
) -> None:
    _two_ads_with_scenes(session_id)
    fake_model.answer_unscripted("produce", lambda _: turn(says="I'll use them."))

    sent = _send_note_files(api, session_id, field, ads=[1, 2], scenes=[1, 2])

    assert sent.status_code == 201, sent.json()
    shown = sent.json()["message"]
    assert "ad" not in shown
    assert [(each["ad"], each["note_scene"]) for each in shown["attachments"]] == [(1, 1), (2, 2)]
    kept = Attachment.objects.filter(message__role="user").order_by("position")
    assert [(each.note_for.job.number, each.note_for.number) for each in kept if each.note_for] == [
        (1, 1),
        (2, 2),
    ]
    name = "photo" if field == "photos" else "video"

    def chat(number: int) -> str:
        return f" (chat picture {number})" if field == "photos" else ""

    assert (
        f"owner {name} 1{chat(1)}, sent with the Ad 1, Scene 1 note; "
        f"owner {name} 2{chat(2)}, sent with the Ad 2, Scene 2 note"
    ) in _owner_words_read(fake_model)


@pytest.mark.parametrize("ad", [None, 2])
def test_without_file_ads_every_note_file_is_on_the_messages_ad(
    api: APIClient, session_id: str, fake_model: FakeModel, ad: int | None
) -> None:
    _two_ads_with_scenes(session_id)
    fake_model.answer_unscripted("produce", lambda _: turn(says="I'll use them."))

    sent = _send_note_files(
        api, session_id, "photos", ads=None, scenes=[1, 2], **({"ad": ad} if ad else {})
    )

    assert sent.status_code == 201, sent.json()
    expected = ad or 1
    assert sent.json()["message"].get("ad") == ad
    assert [(each["ad"], each["note_scene"]) for each in sent.json()["message"]["attachments"]] == [
        (expected, 1),
        (expected, 2),
    ]


@pytest.mark.parametrize(
    ("field", "ads", "scenes", "refused"),
    [
        ("photos", [1], [1, 2], "Say which ad's scene each photo goes with."),
        ("videos", [1, 2, 1], [1, 2], "Say which ad's scene each video goes with."),
        ("photos", [3, 1], [1, 2], "This chat has no ad 3: send the note again."),
        ("videos", [1, 2], [1, 5], "Ad 2 has no scene 5: send the note again."),
        (
            "photos",
            [2, 2, 2, 2],
            [1, 1, 1, 1],
            "Up to 3 photos can go with one scene's note: ad 2, scene 1 has 4.",
        ),
    ],
)
def test_note_files_on_a_missing_ad_or_scene_are_refused_and_nothing_is_kept(
    api: APIClient,
    session_id: str,
    field: str,
    ads: list[int],
    scenes: list[int],
    refused: str,
) -> None:
    _two_ads_with_scenes(session_id)

    sent = _send_note_files(api, session_id, field, ads=ads, scenes=scenes)

    assert sent.status_code == 400
    assert refused in str(sent.json())
    assert not Message.objects.filter(role=Message.Role.USER).exists()
    assert not Attachment.objects.exists()


def test_three_photos_may_go_with_the_same_scene_of_each_of_two_ads(
    api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    _two_ads_with_scenes(session_id)
    fake_model.answer_unscripted("produce", lambda _: turn(says="I'll use them."))

    sent = _send_note_files(api, session_id, "photos", ads=[1, 1, 1, 2, 2, 2], scenes=[1] * 6)

    assert sent.status_code == 201, sent.json()
    assert [each["ad"] for each in sent.json()["message"]["attachments"]] == [1, 1, 1, 2, 2, 2]


def test_a_reply_to_selected_text_and_note_photos_on_two_ads_go_as_one_message(
    api: APIClient, session_id: str, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="Here's my plan. End on the cup."))
    say("Help me make two ads.")
    _two_ads_with_scenes(session_id)
    fake_model.answer_unscripted("produce", lambda _: turn(says="I'll change them."))
    passage = {"message": 2, "text": "End on the cup.", "comment": "Show the box too."}

    sent = _send_note_files(
        api,
        session_id,
        "photos",
        ads=[1, 2],
        scenes=[2, 1],
        passages=json.dumps([passage]),
        text="Use my photos in both ads.",
    )

    assert sent.status_code == 201, sent.json()
    shown = sent.json()["message"]
    assert shown["passages"] == [{**passage, "on_card": False}]
    assert shown["text_after_passages"] == "Use my photos in both ads."
    assert [(each["ad"], each["note_scene"]) for each in shown["attachments"]] == [(1, 2), (2, 1)]
    assert Message.objects.filter(role=Message.Role.USER).count() == 2
    read = _owner_words_read(fake_model)
    assert read.index('Your words: "End on the cup."') < read.index(
        "Their comment: Show the box too."
    )
    assert read.index("Show the box too.") < read.index("Use my photos in both ads.")
    assert read.endswith(
        "[Attached 2 pictures: owner photo 1 (chat picture 1), sent with the Ad 1, Scene 2 note; "
        "owner photo 2 (chat picture 2), sent with the Ad 2, Scene 1 note]"
    )
