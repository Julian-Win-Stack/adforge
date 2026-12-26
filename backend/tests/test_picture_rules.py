import pytest

from jobs.picture_rules import (
    BEFORE_IDEAS,
    DEC25_BEFORE_IDEAS,
    MAIN_BEFORE_IDEAS,
    OLD_BEFORE_IDEAS,
    PARTS_BEFORE_IDEAS,
    PHOTOS_FIRST_BEFORE_IDEAS,
    REASONS_BEFORE_IDEAS,
    split_picture_answer,
)


def test_the_ideas_closing_is_split_from_the_page_answer() -> None:
    answer = f"Page and advice.\n\n{BEFORE_IDEAS}"

    body, closing = split_picture_answer(answer)

    assert body == "Page and advice."
    assert closing == BEFORE_IDEAS


@pytest.mark.parametrize(
    "ending",
    [
        OLD_BEFORE_IDEAS,
        MAIN_BEFORE_IDEAS,
        PHOTOS_FIRST_BEFORE_IDEAS,
        REASONS_BEFORE_IDEAS,
        DEC25_BEFORE_IDEAS,
        PARTS_BEFORE_IDEAS,
        "More page information.",
    ],
)
def test_a_saved_ideas_closing_is_replayed_and_other_endings_are_left_in_the_body(
    ending: str,
) -> None:
    body = "Page and advice."
    answer = f"{body}\n\n{ending}"

    expected = (body, ending) if ending != "More page information." else (answer, "")
    assert split_picture_answer(answer) == expected


def test_the_real_picture_facts_match_the_agreed_text() -> None:
    from jobs.picture_rules import LAST_RESORT_FACT, ONE_SHOOT_FACT, REAL_PICTURE_FACTS

    assert ONE_SHOOT_FACT == (
        "Real pictures from one shoot (the same person, clothes, pose and place) look like "
        "one picture to a viewer, so two shots that start from them read as the same picture "
        "shown twice. So give each product shot its own look: a real picture that shows "
        "another view, or a wider scene drawn around the same picture (draw_around). A "
        "repeat on purpose is fine: the same framing twice with one visible change, such as "
        "the before and the after."
    )
    assert REAL_PICTURE_FACTS == (
        "A real picture kept as the shot keeps its own background and light, and draw_around "
        "continues them, so the shot happens where the picture was taken. One real picture is "
        "one pose from one view: a second shot from the same picture needs another crop or "
        "another width, or it repeats the first. Real pictures from one shoot (the same "
        "person, clothes, pose and place) look like one picture to a viewer, so two shots "
        "that start from them read as the same picture shown twice. So give each product shot "
        "its own look: a real picture that shows another view, or a wider scene drawn around "
        "the same picture (draw_around). A repeat on purpose is fine: the same framing twice "
        "with one visible change, such as the before and the after. In the shop's own picture "
        "the person stays as "
        "photographed. A recognisable face in a customer's picture is redrawn as the ad's "
        "cast member, and a picture that shows no face gets the cast member's face wherever "
        "the drawn area shows one."
    )
    assert LAST_RESORT_FACT == (
        "When no real picture shows the product the way a shot needs it: first look for a "
        "view a real picture does show that tells the same beat, and plan that shot. Or tell "
        "the beat without the product in the frame. If the story still needs the shot, a "
        "guessed product shows its faults less when it is small in the frame or on screen "
        "briefly. Then tell the owner in one line, when you tell them the plan, which shot is "
        "drawn without a photo of the product that way, and that sending such a photo lets "
        "you remake that one shot with their real product. Do not wait for the photo: make "
        "the ad now."
    )


def test_ideas_card_replays_the_guidance_saved_before_one_photo_per_shot() -> None:
    from agents import plan_card
    from jobs.models import PlanCard
    from jobs.real_pictures import LIST_HEADING

    from .test_plan_card import an_idea

    card_data = {
        "questions": [
            {"key": "plan", "choices": [an_idea("The first sip")], "pick": 0},
        ],
    }
    answer = {"plan": 0}
    old_guidance = (
        f"{plan_card.BEFORE_PLAN}\n{LIST_HEADING}\n"
        f"1. Product alone. A mug. Colour green.\n{plan_card.CLOSEST_PHOTO_SHOT}"
    )
    saved = PlanCard(card=card_data, answer={**answer, "producer_plan_guidance": old_guidance})

    assert plan_card.for_producer(saved) == (
        f"{plan_card.for_producer(PlanCard(card=card_data, answer=answer))}\n\n{old_guidance}"
    )


def _an_idea_detail(**boxes: object) -> str:
    from agents.plan_card import _idea_detail

    idea = {
        "title": "Last sip",
        "kind": "Original",
        "seconds": 15,
        "built_on": "The fox at the bottom.",
        "opens": "She finishes her coffee.",
        **boxes,
    }
    return _idea_detail(idea, whole_ad=True, special="")


def test_the_picked_ideas_detail_carries_its_story_boxes_and_each_shots_line_and_list() -> None:
    from agents.plan_card import SHOOTING_NOTE_SHORT

    told = _an_idea_detail(
        sentence="When she drinks up, a fox looks at her.",
        change="A full cup, then a fox.",
        shots=[
            {
                "shows": "She lifts the mug.",
                "line_on_screen": "Monday.",
                "must_be_seen": "her face, the mug",
            },
            {"shows": "The fox appears.", "line_on_screen": "None", "must_be_seen": "none."},
        ],
    )

    assert "When she drinks up, a fox looks at her." in told
    assert "A full cup, then a fox." in told
    first, second = told.split("2. The fox appears.")
    assert "Monday." not in second and "Monday" in first
    assert "her face, the mug" in first
    assert second == f" {SHOOTING_NOTE_SHORT}"


@pytest.mark.parametrize("seen", [{}, {"must_be_seen": ""}, {"must_be_seen": "None"}])
def test_an_idea_with_no_must_be_seen_list_gets_no_shooting_reminder(seen: dict[str, str]) -> None:
    from agents.plan_card import SHOOTING_NOTE_SHORT

    told = _an_idea_detail(shots=[{"shows": "She lifts the mug.", **seen}])

    assert told.endswith("1. She lifts the mug.")
    assert SHOOTING_NOTE_SHORT not in told


def test_picked_idea_photos_go_before_the_rest_of_the_plan_guidance() -> None:
    from agents.plan_card import BEFORE_PLAN, IDEA_PHOTOS, _plan_guidance

    idea = {
        "title": "By the window",
        "shots": [
            {"starts_from_photo": "picture 7", "no_photo_because": ""},
            {"starts_from_photo": "none", "no_photo_because": "The view is missing."},
        ],
    }
    expected = IDEA_PHOTOS.format(shots="shot 1: picture 7. shot 2: none (The view is missing).")
    assert _plan_guidance(None, [idea]).splitlines()[:2] == [BEFORE_PLAN, expected]

    other = {"title": "At the door", "shots": [{"starts_from_photo": "3"}]}
    assert _plan_guidance(None, [idea, other]).splitlines()[:3] == [
        BEFORE_PLAN,
        f"“By the window”: {expected}",
        f"“At the door”: {IDEA_PHOTOS.format(shots='shot 1: picture 3.')}",
    ]


@pytest.mark.parametrize(
    "owner_idea",
    [
        None,
        {"title": "An older idea", "shots": [{"shows": "Use it."}]},
        {"title": "A blank box", "shots": [{"shows": "Use it.", "starts_from_photo": " "}]},
    ],
)
def test_own_and_older_ideas_give_no_photo_guidance(owner_idea: dict[str, object] | None) -> None:
    from agents.plan_card import _plan_guidance
    from jobs.picture_rules import REAL_PICTURE_ORDER

    assert _plan_guidance(None, [owner_idea]).splitlines()[1] == REAL_PICTURE_ORDER


@pytest.mark.parametrize("photo", [None, "none", 7])
def test_the_plan_takes_the_same_photo_choices(photo: int | str | None) -> None:
    from jobs.plan_form import ProductShotChoices

    assert ProductShotChoices.model_validate({"photo_this_way": photo}).photo_this_way == photo
