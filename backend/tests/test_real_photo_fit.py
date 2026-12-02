from agents.scene_agent.still_shot import close_box
from jobs.real_photo import _feathered, feather_rows


def test_close_box_uses_the_selected_closeness_and_stays_inside_the_frame() -> None:
    size = (1080, 1920)
    assert close_box(size, 50, 50, 1.5) == (180, 320, 900, 1600)
    assert close_box(size, 30, 60, 1.75) == (16, 604, 633, 1701)
    assert close_box(size, 0, 100, 2.5) == (0, 1152, 432, 1920)


def test_paste_softens_four_percent_of_the_photo_at_each_edge() -> None:
    height = 1080
    feather = feather_rows(height)
    assert feather == 43
    mask = _feathered(height)
    assert mask.getpixel((10, 0)) == mask.getpixel((10, height - 1)) == 0
    blended = mask.getpixel((10, feather // 2))
    assert isinstance(blended, int) and 0 < blended < 255
    assert mask.getpixel((10, feather)) == mask.getpixel((10, height - feather - 1)) == 255
