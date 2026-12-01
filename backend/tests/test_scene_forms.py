from agents.scene_forms import PictureForm, picture_prompt


def test_picture_boxes_follow_the_reference_jobs_in_creatify_order() -> None:
    form = PictureForm(
        everything_shown=[],
        camera="  phone at eye level ",
        person_and_room="a person at a desk",
        pose="fingers around the lid",
        inside="not needed here",
        size="fills a quarter",
        moment="hand about to twist",
        light="window on the left",
        bodies="two hands",
        anything_else="not needed here",
    )
    assert picture_prompt(form, ["Image 1 shows the lid.", "Image 2 shows the room."]) == (
        "Image 1 shows the lid. Image 2 shows the room. Phone at eye level. "
        "A person at a desk. Fingers around the lid. Fills a quarter. Hand about to twist. "
        "Window on the left. Two hands."
    )


def test_the_film_schema_offers_camera_directions_without_a_required_use() -> None:
    from agents.scene_agent.film import Film

    options = Film.spec().arguments.model_json_schema()["properties"]["still_shot"]
    assert options["enum"] == ["not a still shot", "pull back", "push in"]


def test_only_the_first_scene_is_told_it_is_the_hook() -> None:
    # Adding a scene at the top or reordering keeps each scene's stored part, so the old hook
    # can play second still marked "hook": it must not get the hook's problem gesture.
    from agents.scene_agent.media import _scene_facts
    from agents.scene_forms import HOOK_PART
    from jobs.models import Scene

    def facts(number: int, part: str) -> str:
        return _scene_facts(Scene(number=number, line="A line.", kind="talking", part=part))

    assert HOOK_PART in facts(1, "problem")
    assert HOOK_PART in facts(1, "")
    assert HOOK_PART not in facts(2, "hook")
    assert "part: problem" in facts(2, "problem")


def test_only_the_last_scene_is_told_it_is_the_after_and_the_ask() -> None:
    # Julian (Nov 8 2026, "Design emotional after in ads"). A scene added, removed or moved
    # keeps its stored part, so the old last scene can play earlier still marked "call to
    # action": only the scene playing last is told it.
    from agents.scene_agent.media import _scene_facts
    from agents.scene_forms import LAST_PART
    from jobs.models import Scene

    def facts(number: int, part: str, *, last: bool) -> str:
        return _scene_facts(
            Scene(number=number, line="A line.", kind="talking", part=part), last=last
        )

    assert LAST_PART in facts(3, "result", last=True)
    assert LAST_PART not in facts(2, "call to action", last=False)
    assert "part: call to action" not in facts(2, "call to action", last=False)
    assert "part: result" in facts(2, "result", last=False)


def test_the_hook_scene_is_told_its_picture_shows_the_product_or_the_problem() -> None:
    from agents.scene_agent.media import _scene_facts
    from agents.scene_forms import HOOK_PART
    from jobs.models import Scene

    def facts(number: int) -> str:
        return _scene_facts(Scene(number=number, line="A line.", kind="talking"))

    assert HOOK_PART in facts(1)
    assert HOOK_PART not in facts(2)
