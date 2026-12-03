def test_a_legacy_scene_keeps_its_actual_part_wherever_it_plays() -> None:
    from agents.scene_agent.media import _scene_facts
    from jobs.models import Scene

    def facts(number: int, part: str) -> str:
        return _scene_facts(Scene(number=number, line="A line.", kind="talking", part=part))

    assert "problem" in facts(1, "problem")
    assert "hook" not in facts(1, "")
    assert "hook" in facts(2, "hook")
    assert "call to action" in facts(2, "call to action")
