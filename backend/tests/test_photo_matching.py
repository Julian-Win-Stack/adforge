from io import BytesIO
from random import Random

from PIL import Image, ImageDraw, ImageEnhance

from jobs import photos, work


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


def with_one_part_recoloured(image: Image.Image, red: int) -> Image.Image:
    """`image` with its top left 120 x 120 pixels `red` points redder."""
    changed = image.copy()
    part = changed.crop((0, 0, 120, 120))
    r, g, b = part.split()
    changed.paste(Image.merge("RGB", (r.point(lambda v: min(255, v + red)), g, b)), (0, 0))
    return changed


def test_the_same_shot_with_one_part_another_colour_is_another_photo() -> None:
    original = product_photo(1)
    full = photos.photo_look(png(original))
    small = photos.photo_look(png(original.resize((240, 240))))
    cropped = photos.photo_look(png(original.crop((0, 60, 480, 420)).resize((240, 180))))
    other_wrapper = photos.photo_look(png(with_one_part_recoloured(original, 51)))
    assert full and small and cropped and other_wrapper

    assert photos.same_photo(full, small)
    assert photos.same_photo(cropped, full)
    assert not photos.same_photo(full, other_wrapper)
    assert not photos.same_photo(other_wrapper, small)


def staged(look: photos.PhotoLook, group: int | None) -> work._StagedPagePhoto:
    from pathlib import Path

    return work._StagedPagePhoto(
        Path("photo.png"),
        "https://shop.example/a.png",
        "image/png",
        look.size,
        look,
        None,
        None,
        False,
        copy_group=group,
    )


def test_photos_the_picker_put_in_different_copy_groups_are_never_merged() -> None:
    original = product_photo(1)
    look = photos.photo_look(png(original))
    copy = photos.photo_look(png(original.resize((240, 240))))
    assert look and copy
    in_group_1 = staged(look, 1)
    without_group = staged(look, None)

    assert work._matching_staged_photo([in_group_1], copy, 2) is None
    assert work._matching_staged_photo([in_group_1], copy, 1) is in_group_1
    assert work._matching_staged_photo([in_group_1], copy, None) is in_group_1
    assert work._matching_staged_photo([without_group], copy, 2) is without_group
    assert (
        work._matching_staged_photo([without_group], photos.photo_look(png(product_photo(2))), 2)
        is None
    )
