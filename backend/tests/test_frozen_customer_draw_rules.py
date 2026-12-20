"""The approved rules for drawing a shot from a customer's photo (#1948)."""

from agents.look_check import REDRAW_FROM_CUSTOMER
from agents.one_agent_pictures import CUSTOMER_PHOTO_KEEP_REFUSAL
from agents.one_agent_scenes import AROUND_TOOL_FACT
from agents.producer_words import CUSTOMER_PHOTO_LEFT_OUT
from agents.product_shots import STARTED_FROM_CUSTOMER_PHOTO, STARTED_WITH_CUSTOMER_PHOTOS
from agents.scene_agent.photos import CUSTOMER_PHOTO_LINE
from jobs.library import CUSTOMER_PHOTO_ON_SCREEN_NOTE
from jobs.real_pictures import CUSTOMER_SHOT


def test_a_customer_photo_is_a_drawing_reference_only() -> None:
    assert CUSTOMER_PHOTO_LINE == "Image 1: a customer's photo of the product."
    assert CUSTOMER_PHOTO_ON_SCREEN_NOTE == "a customer's photo"
    assert AROUND_TOOL_FACT == (
        "When a scene's plan names in photo_this_way a shop photo that shows the whole product, "
        "code keeps that picture and draws the scene around it. To draw the shot new instead, "
        "change the scene's plan first (edit_scene)."
    )
    assert CUSTOMER_SHOT.format(number=2) == (
        "customer's photo 2 shows the product this way: drawing this scene draws a new "
        "picture from it, with the ad's own person and place. Nothing of the photo itself is shown."
    )
    assert STARTED_FROM_CUSTOMER_PHOTO.format(scene=1, photo=2) == (
        "Scene 1: library photo 2 is a customer's photo, so the shot was drawn from it and "
        "nothing of the photo itself is in the picture."
    )
    assert STARTED_WITH_CUSTOMER_PHOTOS.format(scenes="1, 2") == (
        "Started scenes 1, 2. Each drawn starting picture uses its one photo, is checked "
        "against it and arrives on its own."
    )
    assert REDRAW_FROM_CUSTOMER == "from its saved shot and its customer's photo"
    assert CUSTOMER_PHOTO_KEEP_REFUSAL.format(photo=2) == (
        "Library photo 2 is a customer's photo: it can start a drawing, it can't be the shot "
        "and it can't be pasted. Nothing was charged. To show the product this way, draw the shot "
        "from it: draw_product_shots with photo_this_way 2."
    )
    assert CUSTOMER_PHOTO_LEFT_OUT.format(photo=2) == (
        "picture-2 is a customer's photo and may not be shown on screen, so it was left out of "
        "the page. Use a picture from the may-be-shown list."
    )
