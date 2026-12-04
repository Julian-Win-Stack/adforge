"""Pictures shown to a model are shrunk once: an agent is shown the same pictures on every
turn, and shrinking them again took most of each turn's time."""

import io
import os

import PIL.Image
import pytest

from gateway import gateway
from gateway.types import Image


def _photo() -> bytes:
    """A picture of a colour of its own, so no other test can have shrunk it already."""
    red, green, blue = os.urandom(3)
    file = io.BytesIO()
    PIL.Image.new("RGB", (64, 48), (red, green, blue)).save(file, format="PNG")
    return file.getvalue()


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many times a picture is opened to be shrunk."""
    count: list[int] = []
    open_picture = PIL.Image.open

    def counted(*args: object, **kwargs: object) -> PIL.Image.Image:
        count.append(1)
        return open_picture(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(PIL.Image, "open", counted)
    return count


def test_a_picture_shown_again_is_not_shrunk_again_and_keeps_its_new_name(
    opened: list[int],
) -> None:
    photo = _photo()

    first = gateway.shrunk_image(Image(label="Photo 1", key="photos/a.png"), photo)
    again = gateway.shrunk_image(Image(label="Scene 2 picture", key="scenes/b.png"), photo)

    assert len(opened) == 1
    assert (again.label, again.key) == ("Scene 2 picture", "scenes/b.png")
    assert (again.media_type, again.data) == (first.media_type, first.data)


def test_the_pictures_kept_never_pass_their_budget_and_a_dropped_one_is_shrunk_again(
    opened: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    red, green = Image(label="Red", key="red.png"), Image(label="Green", key="green.png")
    photos = {red: _photo(), green: _photo()}
    # Room for either shrunk picture alone, never both: keeping the green one drops the red.
    both = sum(len(gateway._shrink(image, photo)[1]) for image, photo in photos.items())
    monkeypatch.setattr(gateway, "SHRUNK_PICTURES_KEPT_BYTES", both - 1)
    opened.clear()

    for image in (red, green, green, red):
        gateway.shrunk_image(image, photos[image])

    assert len(opened) == 3


def test_a_picture_that_cant_be_read_is_refused_every_time_with_its_own_name() -> None:
    not_a_picture = b"not a picture"

    for label in ("Photo 1", "Photo 2"):
        with pytest.raises(gateway.UnreadableImage, match=f"^{label} "):
            gateway.shrunk_image(Image(label=label, key="x.png"), not_a_picture)
