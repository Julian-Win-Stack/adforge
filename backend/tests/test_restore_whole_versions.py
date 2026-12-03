"""Whole versions return through the card and chat without another paid check."""

import json
from collections.abc import Callable

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from chat.models import Session
from gateway.fake import FakeModel
from jobs.models import AgentFixTry, Job, ProducedItem, Scene

from .archived_cards import archived_card_ad as shown  # noqa: F401 (a fixture)
from .archived_cards import (  # noqa: F401 (fixtures)
    checked_cards,
    edit_scene_fields,
    file_change,
    finish_scene,
    made_card_ad,
    saved_run,
)
from .conftest import HeldSteps, facts_ok, handoffs, paid_for, results_of
from .legacy_ads import archived_broll_checked  # noqa: F401 (a fixture)
from .test_card_versions import cards
from .test_one_agent_scene_pictures import draw
from .test_pick_from_tries import current_clip, use_on_card
from .test_producer_picture_then_clip import ads
from .test_producer_plan_edits import owner_says

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("via", ["card", "chat"])
@pytest.mark.parametrize("change_line", [False, True], ids=["action", "line-and-action"])
def test_swapping_restores_the_clip_and_scene_without_paying_again(
    made_card_ad: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    via: str,
    change_line: bool,
) -> None:
    scene = Scene.objects.get(number=2)
    original = (scene.line, scene.shows, scene.result, scene.broll_kind)
    old = cards(api, session_id)[2][0]
    old_try = AgentFixTry.objects.get(clip_id=old["clip"])
    original_owner_words = list(scene.owner_words)
    if change_line:
        # Persisted versions from before owner-word provenance have no source list.
        old_try.scene_row.pop("owner_words", None)
        old_try.save(update_fields=["scene_row"])
    fields = {
        "line": scene.line,
        "shows": "The mug stands on a shelf.",
    }
    if change_line:
        fields["line"] = "Hand-thrown and dishwasher safe, a mug for your daily tea at home."
    fake_model.respond("fact_check", facts_ok(2))
    note = "Show the mug on a shelf."
    if change_line:
        note += f" Say exactly: “{fields['line']}”"
    owner_says(
        fake_model,
        say,
        note,
        file_change(2, note),
        (
            "edit_scene",
            {
                "scene": 2,
                "scene_plan": edit_scene_fields(scene, **fields),
                "owner_asked": True,
            },
        ),
        ("run_planning_checks", {}),
        draw(2, description=fields["shows"]),
    )
    steps.run_held()
    finish_scene(fake_model, steps, say, 2)
    scene.refresh_from_db()
    assert scene.shows == fields["shows"], results_of("edit_scene")
    new_owner_words = list(scene.owner_words)
    if change_line:
        assert fields["line"] in new_owner_words
    paid = paid_for()

    if via == "card":
        response = use_on_card(api, session_id, fake_model, 1)
        assert response.status_code == 200, response.json()
    else:
        owner_says(
            fake_model, say, "Put the old one back", ("use_version", {"scene": 2, "version": 1})
        )

    scene.refresh_from_db()
    assert (scene.line, scene.shows, scene.result, scene.broll_kind) == original
    assert current_clip(2).pk != old["clip"]
    assert cards(api, session_id)[2][0]["in_ad"]
    assert paid_for() == paid
    assert scene.fact_checked
    assert scene.owner_words == original_owner_words
    assert [cut["clip"] for cut in ads()[-1].cuts if cut["scene"] == 2] == [current_clip(2).pk]
    if change_line:
        owner_says(
            fake_model, say, "Use the newer one again", ("use_version", {"scene": 2, "version": 2})
        )
        scene.refresh_from_db()
        assert scene.line == fields["line"]
        assert scene.owner_words == new_owner_words
        assert paid_for() == paid


def test_old_voice_version_asks_to_refilm_before_restoring_anything(
    shown: object,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    from agents.models import ToolCall
    from chat.models import Message

    proposal = {"remake": "voice", "voice": "A soft, measured woman's voice."}
    owner_says(fake_model, say, "Change her voice.", ("remake_person", proposal))
    quote = ToolCall.objects.filter(tool="remake_person").latest("pk")
    owner_says(
        fake_model,
        say,
        "Yes, change the voice",
        (
            "remake_person",
            {**proposal, "cost_quote": quote.pk, "confirmation": "Yes, change the voice"},
        ),
    )
    before = current_clip(2)
    paid = paid_for()
    owner_says(fake_model, say, "Put the old one back", ("use_version", {"scene": 2, "version": 1}))
    assert paid_for() == paid
    assert current_clip(2) == before
    version = cards(api, session_id)[2][0]
    assert not version["free"]
    assert "old voice" in version["refilm"] and "$" not in version["refilm"]
    notices = list(
        Message.objects.filter(role="agent", text__contains="old voice").values_list(
            "text", flat=True
        )
    )
    assert any("$" not in notice and "refilm" in notice for notice in notices)
    refilm_quote = ToolCall.objects.filter(tool="use_version").latest("pk")
    prefix = "version-refilm-quote:v1 "
    saved, _, _ = refilm_quote.result.removeprefix(prefix).partition("\n")
    offer = json.loads(saved)
    offer["offer"] = (
        "v1 was made with the old voice. Filming it again costs about $0.20 for one try; "
        "pictures, checks and retries may add to it. Would you like to refilm it?"
    )
    refilm_quote.result = (
        prefix + json.dumps(offer) + "\nNothing changed or paid for. Wait for the owner's answer. "
        f"If they agree, call use_version with cost_quote={refilm_quote.pk} and their full reply "
        "as confirmation."
    )
    refilm_quote.save(update_fields=["result"])
    owner_says(
        fake_model,
        say,
        "Yes, refilm that version",
        (
            "use_version",
            {
                "scene": 2,
                "version": 1,
                "cost_quote": refilm_quote.pk,
                "confirmation": "Yes, refilm that version",
            },
        ),
    )
    assert Scene.objects.get(number=2).status == Scene.Status.PLANNED
    assert paid_for() == paid
    history = handoffs("produce")[-1]["conversation"]
    assert "$0.20" not in str(history)
    assert "cost_quote" not in str(history)
    assert "Would you like to refilm it?" in str(history)


@pytest.mark.usefixtures("shown")
def test_an_ad_one_refilm_and_an_ad_two_voice_change_cannot_share_a_generic_yes(
    fake_model: FakeModel, say: Callable[..., None], session_id: str
) -> None:
    session = Session.objects.get(pk=session_id)
    first = session.jobs.get(number=1)
    change = {"remake": "voice", "voice": "A quiet, measured voice."}
    owner_says(fake_model, say, "Use a new voice.", ("remake_person", change))
    first_quote = ToolCall.objects.get(tool="remake_person")
    yes = "Yes, use that voice."
    owner_says(
        fake_model,
        say,
        yes,
        ("remake_person", {**change, "cost_quote": first_quote.pk, "confirmation": yes}),
    )
    second = Job.start(session)
    second.person_gender = first.person_gender
    second.person_looks = first.person_looks
    second.person_voice = first.person_voice
    second.save(update_fields=["person_gender", "person_looks", "person_voice"])
    second.scenes.create(number=1, line=first.scenes.get(number=1).line)
    owner_says(fake_model, say, "Make a presenter for ad 2.", ("create_person", {"ad": 2}))
    restore = {"ad": 1, "scene": 2, "version": 1}
    second_voice = {"ad": 2, "remake": "voice", "voice": "A warm, higher voice."}
    owner_says(
        fake_model,
        say,
        "What would these changes need?",
        ("use_version", restore),
        ("remake_person", second_voice),
    )
    refilm = ToolCall.objects.get(tool="use_version")
    voice = ToolCall.objects.filter(tool="remake_person", job=second).get()

    answer = "Yes, go ahead."
    owner_says(
        fake_model,
        say,
        answer,
        ("use_version", {**restore, "cost_quote": refilm.pk, "confirmation": answer}),
        ("remake_person", {**second_voice, "cost_quote": voice.pk, "confirmation": answer}),
    )
    assert results_of("use_version")[-1].startswith("Refused:")
    assert results_of("remake_person")[-1].startswith("Refused:")

    answer = "Yes, refilm the old version in ad 1."
    owner_says(
        fake_model,
        say,
        answer,
        ("use_version", {**restore, "cost_quote": refilm.pk, "confirmation": answer}),
        ("remake_person", {**second_voice, "cost_quote": voice.pk, "confirmation": answer}),
    )
    assert "is restored for the agreed refilm" in results_of("use_version")[-1]
    assert results_of("remake_person")[-1].startswith("Refused:")


@pytest.mark.parametrize(
    "stored_portrait", [False, True], ids=["historical-empty-portrait", "stored-portrait"]
)
def test_a_talking_version_stays_free_until_its_presenter_changes(
    shown: object,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    stored_portrait: bool,
) -> None:
    from .conftest import chat

    scene = Scene.objects.get(number=1)
    old = cards(api, session_id)[1][0]
    old_clip = ProducedItem.objects.get(pk=old["clip"])
    assert old_clip.step is not None
    old_clip.step.portrait = ProducedItem.objects.get(kind="portrait") if stored_portrait else None
    old_clip.step.save(update_fields=["portrait"])
    # These older clips predate try snapshots and leave their talking action blank.
    assert not AgentFixTry.objects.filter(clip=old_clip).exists()
    assert old_clip.step.shows == ""
    # The live kind can differ from this talking version's recorded kind. The presenter
    # check must classify the version being restored, not the row that will be replaced.
    Scene.objects.filter(pk=scene.pk).update(kind=Scene.Kind.BROLL)
    owner_says(
        fake_model, say, "Put scene 1's old one back", ("use_version", {"scene": 1, "version": 1})
    )
    assert "old presenter" not in str(chat(api, session_id))
    assert Scene.objects.get(number=1).kind == Scene.Kind.TALKING
    owner_says(
        fake_model,
        say,
        "Make her older.",
        ("remake_person", {"remake": "look", "looks": "A woman in her sixties."}),
    )
    paid = paid_for()
    before = current_clip(1)
    owner_says(
        fake_model, say, "Put scene 1's old one back", ("use_version", {"scene": 1, "version": 1})
    )
    version = cards(api, session_id)[1][0]
    assert not version["free"]
    assert "old presenter" in version["refilm"] and "$" not in version["refilm"]
    assert current_clip(1) == before
    assert paid_for() == paid


def test_restoring_an_abandoned_stored_run_restores_its_earlier_words(
    shown: object,  # noqa: F811
) -> None:
    from agents.scene_agent.keep_clip import restore_earlier

    scene = Scene.objects.get(number=2)
    original_line = scene.line
    line = "Hand-thrown and dishwasher safe, a mug for your daily tea at home."
    _, fixing = saved_run(scene)
    fixing.first_clip = current_clip(2)
    fixing.save(update_fields=["first_clip"])
    saved = fixing.scene_runs.get()
    saved.scene_before = {"line": original_line}  # recorded before owner-word provenance
    saved.scene_edits = {"line": [original_line, line], "owner_words": [[], [line]]}
    saved.save(update_fields=["scene_before", "scene_edits"])
    scene.line = line
    scene.owner_words = [line]
    scene.save(update_fields=["line", "owner_words"])

    assert restore_earlier(fixing, saved, scene)

    scene.refresh_from_db()
    assert scene.line == original_line
    assert scene.owner_words == []
