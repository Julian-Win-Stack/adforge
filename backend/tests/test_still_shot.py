import pytest

from agents.scene_agent.still_shot import crop_box


@pytest.mark.parametrize(
    ("closeness", "centre", "expected"),
    [
        (1.5, (50, 50), (180, 320, 900, 1600)),
        (2.0, (30, 60), (54, 672, 594, 1632)),
        (2.5, (0, 100), (0, 1152, 432, 1920)),
    ],
)
def test_close_frame_uses_the_chosen_magnification_inside_the_picture(
    closeness: float, centre: tuple[int, int], expected: tuple[int, int, int, int]
) -> None:
    assert crop_box((1080, 1920), *centre, closeness) == expected
