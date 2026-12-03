"""Drive scene work through the Producer with fake providers."""

from collections.abc import Callable

from gateway.fake import FakeModel

from .conftest import HeldSteps


def make_scene_clip(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    *,
    scene: int = 2,
    instruction: str = "Show this scene's planned action.",
) -> None:
    """Draw, film and keep a ready scene's clip through the Producer."""
    from jobs.models import Scene

    from .test_one_agent_film import film, keep
    from .test_one_agent_scene_pictures import draw
    from .test_producer_broll import calling, run
    from .test_scene_pictures import PICTURE_PASSES

    row = Scene.objects.get(number=scene)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    if row.line:
        fake_model.respond("transcribe_line", {"text": row.line})
    calling(fake_model, say, draw(scene, description=instruction))
    run(fake_model, steps)
    calling(fake_model, say, film(scene, description=instruction))
    run(fake_model, steps)
    calling(fake_model, say, keep(scene))
