"""The Producer can compare starting pictures and choose the one to film."""

import pytest
from rest_framework.test import APIClient

from agents.loop import SHOWN_EARLIER
from chat import messages
from gateway.fake import FakeModel, turn
from gateway.types import Shown, UnusableReply
from jobs.models import Job, ProducedItem

from .conftest import ScriptedProducer, handoffs
from .test_one_agent_film import film, keep
from .test_one_agent_recovery import _approved_plan
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_auto_fix import failing
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read", "planned"),
    pytest.mark.parametrize("the_plan", [_approved_plan()], indirect=True),
]

HANDLE = "Show the mug's handle facing the camera."


def repair(edit: bool, picture: Shown) -> tuple[str, dict[str, object]]:
    if edit:
        return (
            "edit_scene_picture",
            {
                "scene": 2,
                "picture": int(
                    picture.label.removeprefix("Starting picture ").split(" (chat picture")[0]
                ),
                "change": HANDLE,
                "keep": ["the room"],
            },
        )
    return draw(2, description=HANDLE)


def previous_picture_reference(picture: Shown, chat_picture: int | None = None) -> str:
    number = picture.label.removeprefix("Starting picture ")
    posted = messages.as_chat_pictures([chat_picture] if chat_picture else [])
    return f"Previous starting picture {number}{posted} {SHOWN_EARLIER}"


@pytest.mark.parametrize("edit", [False, True], ids=["redraw", "edit"])
def test_new_picture_is_compared_with_the_picture_it_replaces_before_drawing_again(
    producer: ScriptedProducer, fake_model: FakeModel, edit: bool
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told("Show the mug in use.", draw(2))
    producer.steps.run_held()
    [first] = recent_results(fake_model)[-1].pictures

    producer.told("Turn the handle toward the camera.", repair(edit, first))
    producer.steps.run_held()
    initial, comparison = recent_results(fake_model)[-2:]
    assert initial.pictures == [first]
    [new] = comparison.pictures
    # Filming posted it in the chat (#1970).
    assert previous_picture_reference(first, chat_picture=1) in comparison.text
    assert new.key != first.key
    assert "Say whether the change" in comparison.text
    if edit:
        assert handoffs("draw_scene_picture")[-1]["pictures"][0] == first.key

    producer.told("Try a new draw instead.", draw(2, description="Bring the handle forward."))
    producer.steps.run_held()
    second, third = recent_results(fake_model)[-2:]
    assert second.pictures == [new]
    [latest] = third.pictures
    assert previous_picture_reference(new) in third.text
    assert latest.key != new.key
    assert len(handoffs("draw_scene_picture")) == 3
    assert not handoffs("make_broll_clip")


@pytest.mark.parametrize("ruling", ["passed", "unchecked", "failed"])
def test_the_producer_can_film_an_earlier_picture_and_the_card_shows_it(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
    ruling: str,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    if ruling == "unchecked":
        fake_model.respond(
            "check_scene_picture", UnusableReply("Unavailable", input_tokens=0, output_tokens=0)
        )
    elif ruling == "failed":
        fake_model.respond(
            "check_scene_picture",
            {**PICTURE_PASSES, "physics": {"passes": False, "says": "The mug floats."}},
        )

    producer.told("Show the mug in use.", draw(2))
    producer.steps.run_held()
    checked = recent_results(fake_model)[-1]
    assert f'"status": "{ruling}"' in checked.text
    [first] = checked.pictures

    producer.told("Try the new angle.", draw(2, description=HANDLE))
    producer.steps.run_held()
    initial, comparison = recent_results(fake_model)[-2:]
    assert initial.pictures == [first]
    [second] = comparison.pictures
    assert previous_picture_reference(first) in comparison.text
    producer.told(
        "Film with the earlier picture.",
        film(
            2, picture=int(first.label.removeprefix("Starting picture ").split(" (chat picture")[0])
        ),
    )
    producer.steps.run_held()
    producer.told("Keep that clip.", keep(2))

    [sent] = handoffs("make_broll_clip")
    assert sent["starting_picture"] == first.key
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    [card] = [item for item in cards if item["scene"] == 2]
    assert card["picture"].endswith(first.key)
    assert card["versions"][0]["picture"] == card["picture"]
    assert any(item["url"].endswith(second.key) for item in card["pictures"])
    assert len(handoffs("draw_scene_picture")) == 2


@pytest.mark.parametrize("edit", [False, True], ids=["redraw", "edit"])
def test_repair_after_filming_compares_against_the_picture_that_was_filmed(
    producer: ScriptedProducer, fake_model: FakeModel, edit: bool
) -> None:
    finding = "The mug's base changes shape."
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("check_clip_product", failing(finding))
    producer.told("Show the mug in use.", draw(2))
    producer.steps.run_held()
    [first] = recent_results(fake_model)[-1].pictures

    producer.told("Try the new angle.", draw(2, description=HANDLE))
    producer.steps.run_held()
    producer.told(
        "Film with the first angle.",
        film(
            2, picture=int(first.label.removeprefix("Starting picture ").split(" (chat picture")[0])
        ),
    )
    producer.steps.run_held()
    assert finding in recent_results(fake_model)[-1].text
    clip = Job.objects.get().produced.get(kind=ProducedItem.Kind.CLIP)
    assert clip.picture is not None and clip.picture.file == first.key

    producer.told("Correct the angle that was filmed.", repair(edit, first))
    producer.steps.run_held()
    results = recent_results(fake_model)
    assert results[0].pictures == [first]
    comparison = results[-1]
    [new] = comparison.pictures
    # Filming posted it in the chat (#1970).
    assert previous_picture_reference(first, chat_picture=1) in comparison.text
    assert new.key != first.key
    if edit:
        assert handoffs("draw_scene_picture")[-1]["pictures"][0] == first.key
    assert len(handoffs("draw_scene_picture")) == 3
    assert len(handoffs("make_broll_clip")) == 1
