"""The owner can follow the one Producer's scene work from chat and scene cards."""

from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import Turn

from .conftest import ScriptedProducer
from .test_free_scene_plan import free_from_checked
from .test_one_agent_film import film, keep, product_plan, write_through_chat
from .test_one_agent_scene_pictures import draw
from .test_pause import pause
from .test_scene_step_lines import _line

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture(autouse=True)
def checks_off(settings: Settings) -> None:
    settings.QUALITY_CHECKS = False


def test_quiet_scene_work_tells_the_chat_when_the_producer_stops(
    producer: ScriptedProducer, fake_model: FakeModel, api: APIClient, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    path = f"/api/sessions/{producer.session_id}/messages/"
    initial = len(api.get(path).json())
    producer.told("Draw the opening and do not update me until I ask.", draw(), turn())
    in_progress = api.get(path)
    assert in_progress.headers["X-Producer-Working"] == "false"
    assert in_progress.json()[-1]["step"]["state"] == "started"

    def ask_while_the_picture_result_is_being_read() -> None:
        assert api.get(path).headers["X-Producer-Working"] == "true"
        sent = api.post(path, {"text": "Can I pause this after filming?"})
        assert sent.status_code == 201

    def while_drawing() -> dict[str, Any]:
        assert _line(api, producer.session_id) == {
            "place": "Scene 1",
            "action": "Making the starting picture",
        }
        return {}

    fake_model.respond("draw_scene_picture", while_drawing)

    producer.woken(
        meanwhile(ask_while_the_picture_result_is_being_read, turn()),
        "Yes. You can pause after filming.",
    )
    stopped = api.get(path)
    assert stopped.headers["X-Producer-Working"] == "false"
    told = [msg for msg in stopped.json()[initial:] if msg["role"] == "agent"]
    # The picture shows in the chat only when filmed (#1970): its card is told it is made.
    [reply] = told
    assert reply["text"] == "Yes. You can pause after filming."
    assert any(
        (msg["step"] or {}).get("state") == "made" and not msg["attachments"]
        for msg in stopped.json()[initial:]
    )

    producer.told("Start filming.", film(), turn())
    # The pause is code's to say: the producer isn't woken by it.
    assert pause(api, producer.session_id)["paused"]
    assert any("cancelled by the pause" in msg["text"] for msg in api.get(path).json()[initial:])


def _scene_card(api: APIClient, session: str, scene: int) -> dict[str, Any]:
    response = api.get(f"/api/sessions/{session}/scenes/")
    assert response.status_code == 200
    return next(card for card in response.json() if card["scene"] == scene)


def test_card_shows_the_kept_clip_finding_and_a_give_up_alternative(
    producer: ScriptedProducer, fake_model: FakeModel, api: APIClient, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw both scenes.", [draw(), draw(2)], turn())
    producer.steps.run_held()
    producer.told(
        "Set the end frame.",
        ("make_end_picture", {"scene": 1, "change": "The mug is set down", "keep": ["the table"]}),
        turn(),
    )
    producer.steps.run_held()
    # No card before filming: the chat shows a starting picture once it is filmed (#1970).
    assert not any(
        card["scene"] == 1
        for card in api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    )

    # Three takes leave the scene one try for the new opening below (#1130).
    for number in range(1, 4):
        producer.told("Film one take.", film(), turn())
        producer.steps.run_held()
        if number == 1:
            first = _scene_card(api, producer.session_id, 1)["pictures"][0]
            assert first["number"] == 1
            assert [end["number"] for end in first["ends"]] == [1]
        versions = _scene_card(api, producer.session_id, 1)["versions"]
        assert [version["number"] for version in versions] == list(range(1, number + 1))
        assert not any(version["in_ad"] for version in versions)

    finding = "The hand is briefly in front of the handle."
    producer.told(
        "Keep the best one.",
        keep(
            1,
            **{
                "try": 2,
                "still_wrong": finding,
                "clean_seconds": [0.3, 4.8],
                "key_moment_seconds": [0.8, 1.8],
            },
        ),
        turn(),
    )
    versions = _scene_card(api, producer.session_id, 1)["versions"]
    kept = next(version for version in versions if version["in_ad"])
    assert (kept["number"], kept["status"], kept["still_wrong"]) == (2, "kept", finding)
    assert all("still_wrong" not in version for version in versions if not version["in_ad"])

    swap = api.post(f"/api/sessions/{producer.session_id}/scenes/1/use/", {"version": 1})
    assert swap.status_code == 200, swap.json()
    swapped = _scene_card(api, producer.session_id, 1)["versions"]
    assert next(version["number"] for version in swapped if version["in_ad"]) == 1
    assert [version["number"] for version in swapped] == [1, 2, 3]

    path = f"/api/sessions/{producer.session_id}/messages/"
    before_give_up: list[tuple[str, int]] = []

    def give_up_without_a_reply() -> Turn:
        before = api.get(path)
        before_give_up.append((before.headers["X-Scene-Card-Version"], before.json()[-1]["seq"]))
        return turn(
            calls=[
                (
                    "give_up",
                    {
                        "scene": 2,
                        "reason": "The angle hides the shape.",
                        "alternative": "Use the close-up in scene 1.",
                    },
                )
            ]
        )

    producer.told("Give up on the last scene.", give_up_without_a_reply, turn())
    after = api.get(path)
    [(before_version, last_seq)] = before_give_up
    assert int(after.headers["X-Scene-Card-Version"]) > int(before_version)
    assert after.json()[-1]["seq"] == last_seq
    card = _scene_card(api, producer.session_id, 2)
    assert card["gave_up"] == {
        "reason": "The angle hides the shape.",
        "alternative": "Use the close-up in scene 1.",
    }

    rewrite = free_from_checked(
        product_plan()["scenes"][1] | {"shows": "The cup sits on the shelf by the door."}
    )
    producer.told("Rewrite scene 2.", ("edit_scene", {"scene": 2, "scene_plan": rewrite}), turn())
    # Its unfilmed picture isn't on a card (#1970), so scene 2 has no card left to say it.
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    assert not any("gave_up" in card for card in cards if card["scene"] == 2)

    producer.told("Draw another opening.", draw(1), turn())
    producer.steps.run_held()
    producer.told(
        "Go back to the earlier opening.",
        (
            "give_up",
            {
                "scene": 1,
                "reason": "The new angle was cramped.",
                "alternative": "Keep the wide shot.",
            },
        ),
        turn(),
    )
    card = _scene_card(api, producer.session_id, 1)
    assert card["gave_up"] == {
        "reason": "The new angle was cramped.",
        "alternative": "Keep the wide shot.",
        "kept_earlier": True,
    }
    assert next(version["number"] for version in card["versions"] if version["in_ad"]) == 1
