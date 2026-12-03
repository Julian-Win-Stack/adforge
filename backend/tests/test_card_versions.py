"""The clip version picker on the scene cards (Julian 2026-10-29 22:16): each scene's card shows
every clip it was shown, tries included, in one numbering, with the clip judge's verdict, the
one in the ad and whether each can go in the ad for nothing. A tap of "Use this in the ad"
swaps it in by code, with no producer step: the producer is told by a system note, and the ad
is assembled again by itself once one was shown. Undo is the same swap back. The producer's
model, the scene models, the video model and the judge are faked at the gateway, and the
historical fix records are seeded directly."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents import card_picks
from agents.models import SystemNote, ToolCall
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from jobs import assembly, work
from jobs.models import AgentFix, OwnerQuestion, ProducedItem, Scene, SceneStep

from .archived_cards import checked_cards  # noqa: F401 (a fixture)
from .archived_cards import made_card_ad as made_ad  # noqa: F401 (a fixture)
from .conftest import REVIEW_FIRST_AD, chat, paid_for, recorded
from .legacy_ads import archived_broll_checked  # noqa: F401 (a fixture)
from .test_pick_from_tries import (
    current_clip,
    labels,
    tries,
    use_on_card,
)
from .test_pick_from_tries import failed_ad as stored_failed_ad  # noqa: F401 (a fixture)
from .test_producer_auto_fix import FLOATS, SPINS
from .test_producer_broll import calling
from .test_producer_picture_then_clip import ads

pytestmark = [pytest.mark.django_db(transaction=True)]


@pytest.fixture
def failed_ad(
    stored_failed_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
) -> ProducedItem:
    calling(fake_model, say, REVIEW_FIRST_AD)
    return stored_failed_ad


def cards(api: APIClient, session_id: str) -> dict[int, list[dict[str, Any]]]:
    """Each scene's clips as its card reads them, by scene."""
    response = api.get(f"/api/sessions/{session_id}/scenes/")
    assert response.status_code == 200, response.json()
    return {card["scene"]: card["versions"] for card in response.json()}


def shown(api: APIClient, session_id: str, scene: int = 2) -> list[tuple[int, str, bool, bool]]:
    """Scene `scene`'s card as (number, verdict, in the ad, free) per clip."""
    return [
        (each["number"], each["verdict"], each["in_ad"], each["free"])
        for each in cards(api, session_id)[scene]
    ]


def test_the_card_shows_every_try_in_one_numbering_with_the_judges_verdict_and_the_one_in_the_ad(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    first, try_1, try_2 = tries()

    scene_2 = cards(api, session_id)[2]

    # Each clip carries what it was sent, as it was kept when the clip was made.
    sent = [each.pop("sent") for each in scene_2]
    # Caption rendering is checked with the written-line assembly flow.
    for each in scene_2:
        each.pop("captions")
    assert [each["prompt"] for each in sent] == [
        clip.sent["prompt"] if clip.sent else None for clip in (first, try_1, try_2)
    ]
    assert scene_2 == [
        {
            "number": number,
            "clip": clip.pk,
            "label": label,
            "url": file_store.url(clip.file),
            "picture": None,
            "verdict": "fail",
            "owner_check": None,
            "problem": problem,
            "status": "kept" if clip == try_2 else None,
            "in_ad": clip == try_2,
            "free": clip != try_2,
            "line": clip.step.line if clip.step else "",
            "shows": clip.step.shows if clip.step else "",
            "refilm": "",
        }
        for number, label, clip, problem in (
            (1, "v1 first version (first clip)", first, FLOATS),
            (2, "v2 try 1", try_1, SPINS),
            (3, "v3 try 2", try_2, SPINS),
        )
    ]


def test_a_version_swapped_in_from_the_card_is_in_the_ad_for_nothing_and_the_ad_is_assembled_again(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
) -> None:
    _, try_1, _ = tries()
    paid = paid_for()

    shown_before = Attachment.objects.count()

    sent = use_on_card(api, session_id, fake_model, 2)

    assert sent.status_code == 200, sent.json()
    assert current_clip(2).file == try_1.file
    # The card shows it: the chat isn't shown the clip again under another number, only the ad.
    assert [
        (each.kind, each.scene) for each in Attachment.objects.order_by("id")[shown_before:]
    ] == [("video", None)]
    # The card keeps its numbering: the clip brought back is v2, not a v4 of its own.
    assert labels(2)[-1] == "v4 back to v2"
    assert shown(api, session_id) == [
        (1, "fail", False, True),
        (2, "fail", True, False),
        (3, "fail", False, True),
    ]
    assert [(each["number"], each["in_ad"]) for each in sent.json()["versions"]] == [
        (1, False),
        (2, True),
        (3, False),
    ]
    # Nothing made, judged or paid for, and the ad is assembled again with it by code.
    assert paid_for() == paid
    (again,) = [ad for ad in ads() if ad != failed_ad]
    assert [cut["clip"] for cut in again.cuts if cut["scene"] == 2] == [current_clip(2).pk]
    # The producer is told by the app's note, and takes no step for the swap.
    (note,) = SystemNote.objects.filter(kind=SystemNote.Kind.VERSION_USED)
    assert note.read_at is not None
    assert note.text.startswith(
        "The shop owner put scene 2's v2 in the ad from the scene's card, so it is the scene's "
        "clip now, as v4 back to v2. No new clip was made or judged. It is done. Don't "
        "swap it again. The ad was assembled again with it (version 2,"
    )
    produced = [each for each in fake_model.turns_taken if each.purpose == "produce"]
    given = [getattr(each, "text", "") for each in produced[-1].handoff.conversation]
    assert f"From the app, not the shop owner: {note.text}" in given


def test_undo_swaps_the_version_before_back_in_for_nothing(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
) -> None:
    _, _, try_2 = tries()
    use_on_card(api, session_id, fake_model, 2)

    undone = use_on_card(api, session_id, fake_model, 3)

    assert undone.status_code == 200, undone.json()
    assert current_clip(2).file == try_2.file
    assert shown(api, session_id) == [
        (1, "fail", False, True),
        (2, "fail", False, True),
        (3, "fail", True, False),
    ]
    assert [cut["clip"] for cut in ads()[-1].cuts if cut["scene"] == 2] == [current_clip(2).pk]


def test_the_one_in_the_ad_and_a_version_the_card_hasnt_got_are_refused(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
) -> None:
    in_ad = use_on_card(api, session_id, fake_model, 3)
    missing = use_on_card(api, session_id, fake_model, 9)
    no_scene = use_on_card(api, session_id, fake_model, 1, scene=7)

    assert (in_ad.status_code, in_ad.json()) == (409, {"detail": "v3 is already in the ad."})
    assert (missing.status_code, missing.json()) == (
        409,
        {"detail": "Scene 2 has no clip 9. Choose from 1, 2, 3."},
    )
    assert (no_scene.status_code, no_scene.json()) == (
        409,
        {"detail": "This ad has no scene 7."},
    )
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.VERSION_USED).exists()


def test_a_version_made_for_an_older_line_restores_its_line_for_free(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
) -> None:
    scene = Scene.objects.get(number=2)
    scene.change_line("Stoneware that keeps your tea hot.")
    scene.save(update_fields=["line", "shortened_from", "status"])

    assert all(each["free"] for each in cards(api, session_id)[2])
    used = use_on_card(api, session_id, fake_model, 1)
    assert used.status_code == 200, used.json()
    scene.refresh_from_db()
    assert scene.line != "Stoneware that keeps your tea hot."


def test_a_swap_is_refused_while_another_session_works(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
) -> None:
    Session.objects.create(producer_running=True)

    refused = use_on_card(api, session_id, fake_model, 2)

    assert (refused.status_code, refused.json()) == (
        409,
        {"detail": "Another ad is being made right now. Please try again once it's finished."},
    )
    assert labels(2)[-1] == "v3 try 2"


def filming(number: int) -> None:
    """Scene `number`'s agent is filming it again for a note: its own step runs, while each
    try it makes is kept as a finished step of its own."""
    scene = Scene.objects.get(number=number)
    made = scene.steps.last()
    assert made is not None
    SceneStep.objects.create(
        scene=scene, kind=SceneStep.Kind.FILM_SCENE, tool_call=made.tool_call, line=scene.line
    )


def test_a_swap_on_a_scene_the_producer_is_filming_is_refused_until_its_ready(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
) -> None:
    _, try_1, _ = tries()
    assert work.is_a_try_on_offer(try_1)
    filming(2)
    assert not work.is_a_try_on_offer(try_1)

    sent = use_on_card(api, session_id, fake_model, 2)

    assert (sent.status_code, sent.json()) == (
        409,
        {"detail": "Scene 2's picture or clip is being made right now. Try again once it's ready."},
    )
    assert labels(2)[-1] == "v3 try 2"
    assert ads() == [failed_ad]


def test_a_swap_while_another_scene_is_filming_waits_to_assemble_the_ad(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
) -> None:
    _, try_1, _ = tries()
    # Scene 1 is filming for a note; its newest try isn't judged yet.
    filming(1)

    sent = use_on_card(api, session_id, fake_model, 2)

    assert sent.status_code == 200, sent.json()
    assert current_clip(2).file == try_1.file
    # The ad isn't assembled from a scene being filmed; the producer is told to wait.
    assert ads() == [failed_ad]
    (note,) = SystemNote.objects.filter(kind=SystemNote.Kind.VERSION_USED)
    assert note.text.endswith(
        " The ad wasn't assembled again yet: scene 1's clip is still being made. You'll be "
        "told when it's ready; assemble the ad then. Assemble it once it can be."
    )


def test_a_swap_before_the_first_ad_tells_the_producer_and_assembles_nothing(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
) -> None:
    ProducedItem.objects.filter(kind="finished_ad").delete()

    sent = use_on_card(api, session_id, fake_model, 1)

    assert sent.status_code == 200, sent.json()
    assert ads() == []
    (note,) = SystemNote.objects.filter(kind=SystemNote.Kind.VERSION_USED)
    assert note.text.endswith("It is done. Don't swap it again.")
    assert note.read_at is not None


def test_a_clip_the_judge_passed_or_never_judged_shows_so_with_its_first_frame(
    made_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
) -> None:
    broll = ProducedItem.objects.get(kind="clip", scene__number=2)
    talking = ProducedItem.objects.get(kind="clip", scene__number=1)
    assert broll.picture is not None and talking.picture is not None

    shown_cards = cards(api, session_id)

    (version,) = shown_cards[2]
    assert (version["verdict"], version["problem"], version["in_ad"], version["free"]) == (
        "pass",
        "",
        True,
        False,
    )
    # The Producer's clip starts from the picture it checked.
    assert version["picture"] == file_store.url(broll.picture.file)
    # Saved clips from before H3 have no judge ruling.
    talking.ruling = {}
    talking.save(update_fields=["ruling"])
    shown_cards = cards(api, session_id)
    (said,) = shown_cards[1]
    assert (said["verdict"], said["picture"]) == (
        "not_checked",
        file_store.url(talking.picture.file),
    )


def test_a_swap_withdraws_the_fixing_agents_open_question_about_the_scene(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
) -> None:
    OwnerQuestion.objects.create(
        scene=Scene.objects.get(number=2),
        agent_fix=AgentFix.objects.get(),
        tool_call=ToolCall.objects.order_by("id")[0],
        question="Have you a video of the mug standing still?",
        wants=OwnerQuestion.Wants.VIDEO,
    )

    use_on_card(api, session_id, fake_model, 2)

    assert not OwnerQuestion.objects.exists()
    assert Message.objects.filter(
        role="notice",
        text__startswith="I no longer need an answer to my question about scene 2's clip",
    ).exists()


def test_a_swap_while_the_producer_calls_a_tool_is_put_in_the_ad_before_it_is_told(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
) -> None:
    def swap() -> None:
        sent = api.post(f"/api/sessions/{session_id}/scenes/2/use/", {"version": 2}, format="json")
        assert sent.status_code == 200, sent.json()

    fake_model.respond(
        "produce",
        meanwhile(swap, turn(calls=[("read_ad", {"scene": None})])),
        turn(says="It's looking good."),
        turn(says="v2 is in the ad now."),
    )

    say("How does it look?")

    # One producer: the turn after its tool call isn't told of the swap, which waits for the
    # ad to be assembled with it; its next run assembles it, then tells it.
    (note,) = SystemNote.objects.filter(kind=SystemNote.Kind.VERSION_USED)
    assert [cut["clip"] for cut in ads()[-1].cuts if cut["scene"] == 2] == [current_clip(2).pk]
    produced = [each for each in fake_model.turns_taken if each.purpose == "produce"]
    told = [getattr(each, "text", "") for each in produced[-2].handoff.conversation]
    assert not any("put scene 2's v2 in the ad" in said for said in told)
    given = [getattr(each, "text", "") for each in produced[-1].handoff.conversation]
    assert f"From the app, not the shop owner: {note.text}" in given
    assert "The ad was assembled again with it" in note.text
    assert not Session.objects.get(pk=session_id).producer_running


def test_a_swap_is_assembled_into_the_ad_once_however_often_the_producer_starts_before_reading(
    failed_ad: ProducedItem,  # noqa: F811
    session_id: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    SystemNote.objects.create(session=session, kind=SystemNote.Kind.VERSION_USED, text="Swapped.")
    work.go_back(Scene.objects.get(number=2), 2, show=False)

    card_picks.assemble_after_swaps(session)
    card_picks.assemble_after_swaps(session)

    (note,) = SystemNote.objects.filter(kind=SystemNote.Kind.VERSION_USED)
    assert note.text.count("The ad was assembled again") == 1
    assert len(ads()) == 2


def test_a_swap_the_ad_cant_be_assembled_with_is_a_stated_failure_and_the_chat_keeps_answering(
    failed_ad: ProducedItem,  # noqa: F811
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def ffmpeg_fails(*arguments: str) -> None:
        raise assembly.AssemblyFailed(
            "[Parsed_concat_8 @ 0x1] Input link in1:v0 parameters do not match\n"
            "Failed to configure output pad on Parsed_concat_8"
        )

    monkeypatch.setattr(assembly, "_ffmpeg", ffmpeg_fails)

    sent = use_on_card(api, session_id, fake_model, 2)

    # The swap stays in, and the producer is told plainly the ad couldn't be put together
    # with it, and why, rather than stopping.
    assert sent.status_code == 200, sent.json()
    assert ads() == [failed_ad]
    (note,) = SystemNote.objects.filter(kind=SystemNote.Kind.VERSION_USED)
    assert note.assembled and note.read_at is not None
    assert note.text.endswith(
        " The ad couldn't be assembled again with it: the clips and music couldn't be put "
        "together into the ad, as ffmpeg failed: Failed to configure output pad on "
        "Parsed_concat_8. Every clip and the music "
        "are kept. "
        "Assembling the same clips again fails the same way."
    )
    assert chat(api, session_id)[-1] == ("agent", "It's in the ad.")
    # ffmpeg's words are kept for the developer.
    assert any(
        "ffmpeg couldn't put the ad together" in text and "Failed to configure output pad" in text
        for _, text in recorded(api, session_id)
    )

    # The next message isn't stopped by the same assembly first.
    fake_model.respond("produce", turn(says="Still here."))
    say("Are you there?")

    assert chat(api, session_id)[-1] == ("agent", "Still here.")
