"""The film form tells the Producer that a glint asked for on a gemstone comes out as a star
burst over the stone (Julian, Dec 21 2026: "a very shiny light ... so artifical")."""

from agents.one_agent_filming import FilmScene

GEM_GLINT_FACT = (
    "A glint, sparkle or flash written on a gemstone comes out as a white star burst that "
    "covers the stone, while light passing softly over it keeps the stone in view, so write "
    "the light that way unless the shop owner asks for a sparkle."
)


def test_the_actions_box_tells_the_producer_how_a_glint_on_a_gemstone_comes_out() -> None:
    description = FilmScene.model_fields["actions"].description
    assert description is not None
    assert description.endswith(GEM_GLINT_FACT)
