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


def test_a_legacy_scene_keeps_its_actual_part_wherever_it_plays() -> None:
    from agents.scene_agent.media import _scene_facts
    from jobs.models import Scene

    def facts(number: int, part: str) -> str:
        return _scene_facts(Scene(number=number, line="A line.", kind="talking", part=part))

    assert "part: problem" in facts(1, "problem")
    assert "part:" not in facts(1, "")
    assert "part: hook" in facts(2, "hook")
    assert "part: call to action" in facts(2, "call to action")
