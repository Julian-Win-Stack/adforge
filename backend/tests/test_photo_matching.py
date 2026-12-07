from io import BytesIO
from random import Random

from PIL import Image, ImageDraw, ImageEnhance

from jobs import photos


def product_photo(seed: int) -> Image.Image:
    random = Random(seed)
    image = Image.new("RGB", (480, 480), (184, 166, 150))
    draw = ImageDraw.Draw(image)
    for _ in range(50):
        x, y = random.randrange(420), random.randrange(420)
        colour = tuple(random.randrange(35, 205) for _ in range(3))
        draw.ellipse((x, y, x + 60, y + 60), fill=colour)
    return image


def png(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_photo_matching_keeps_resized_and_cropped_copies_together() -> None:
    original = product_photo(1)
    resized = original.resize((180, 180))
    cropped = original.crop((0, 60, 480, 420)).resize((180, 135))
    distinct = product_photo(2)
    recoloured = ImageEnhance.Brightness(original).enhance(0.65)

    pictures = (original, resized, cropped, distinct, recoloured)
    full, small, thumbnail, other, colour = [photos.photo_look(png(image)) for image in pictures]
    assert full and small and thumbnail and other and colour
    assert photos.same_photo(full, small)
    assert photos.same_photo(thumbnail, full)
    assert not photos.same_photo(full, other)
    assert not photos.same_photo(full, colour)
