"""draw_product_shots' approved sentences (spec #1688 part 16), pinned word for word."""

from agents import one_agent_scenes, product_shots
from agents.scene_agent import shot_photo


def test_the_on_product_box_reads_as_approved() -> None:
    assert product_shots.ON_PRODUCT_BOX == (
        "What touches, holds or lies on the product in this shot: a hand holding it, food on it, "
        'wool on its pins, a lid on it; or "nothing". It is drawn in the same request as the shot, '
        "from the shot's one photo."
    )
    fields = product_shots.Shot.model_fields
    assert fields["on_product"].description == product_shots.ON_PRODUCT_BOX
    assert fields["on_product"].default == ""
    assert list(fields).index("on_product") == list(fields).index("description") + 1
    assert "on_product" not in product_shots.Redo.model_fields


def test_the_shots_description_box_reads_as_approved() -> None:
    assert product_shots.Shot.model_fields["description"].description == (
        "This shot's own picture: framing, pose, which side of the product the camera sees, where "
        "the product is and how big it is in the frame. What touches, holds or lies on it goes in "
        "on_product. Not what the product looks like: that comes from the one photo."
    )


def test_the_refusals_read_as_approved() -> None:
    assert product_shots.BLANK_ON_PRODUCT.format(scene=2) == (
        "Scene 2's on_product is empty. Write what touches, holds or lies on the product in "
        "this shot, or nothing."
    )
    assert product_shots.ADD_REFUSED.format(scene=3) == (
        "The picture model's safety filter refused to add what scene 3's on_product names. A "
        "redo adds the same on_product again. To add something else, draw the scene again in "
        "shots with a new on_product."
    )
    assert product_shots.NO_WIDE.format(scenes="1, 3") == (
        "No one earlier draw_product_shots call holds scenes 1, 3. Redo only scenes drawn "
        "together, or draw them again with shots."
    )


def test_the_picture_lines_read_as_approved() -> None:
    assert product_shots.ADD_KEEP_LINE == (
        "Edit image 1. Keep the product exactly as drawn in image 1: the same size, place, "
        "angle, outline, proportions and every detail, redrawn nowhere except where the new "
        "things cover it. Keep the people, clothes, place, light and framing of image 1. Keep "
        "printed or engraved words on the product in view unless the added thing must cover "
        "them."
    )
    assert product_shots.ADD_PHOTO_LINE.format(number=2) == (
        "Image 2: The ad's product, a real photo of it. The product in image 1 already matches "
        "it; keep it so."
    )
    assert product_shots.THEN_EDITED == "--- then, as an edit of that picture ---"


def test_what_the_producer_is_told_reads_as_approved() -> None:
    assert product_shots.TOLD == (
        "Draw an ad's product shots, the shots whose starting picture shows the product, in one "
        "call. Code draws each shot alone at full size from ONE real photo, named in "
        "photo_this_way, plus the cast pictures and your words; no other product photo is sent. "
        "The picture model copies the product from the one photo it is given and mixes photos "
        "when given several, so every product shot it draws is drawn from ONE real photo, "
        "and only that product photo is sent. It can change the person, the pose, the place and "
        "the distance, but it draws only what that photo shows of the product: a side the photo "
        "does not show gets made up. A graphic with printed words gets its words copied. "
        "Pick the photo that shows the product from the side the shot's camera sees, whatever "
        "the person in it is doing, with the product's own shape as the shot needs it (bent, "
        "folded or opened only when the shot shows it so), the one that shows the most of what "
        "the camera will see, with the product largest and sharpest. "
        "When no photo shows that side, turning the camera or changing the action to a side "
        "a photo "
        "shows keeps the product right. When the plan's shop photo can be kept as it is, code "
        "draws the "
        "scene around it instead. People, clothes, room and light stay matched from shot to shot "
        "through people_place_light, written once for all the shots, and the cast pictures. Each "
        "full-size picture is checked against its one photo and arrives like a drawn "
        "picture, ready to "
        "film. Shots in different places can be listed together, each with its place in its own "
        "description. A shot that does not show the product is drawn with "
        "draw_scene_picture. A bad "
        "shot is redone alone with redo in place of shots: code draws only that shot again, "
        "with your "
        "change; the other shots stay as they are. "
        f"{one_agent_scenes.MATCH_FACT} "
        "Write where the product is, how it is held or worn and how big it is in the frame, and "
        "leave what it looks like to the photo: a look written in words gives the picture model a "
        "second description to choose from. "
        "When a scene's plan names in photo_this_way a shop photo that shows the whole product, "
        "code keeps that picture and draws the scene around it. If it shows the shop's own person "
        "and this ad has its own cast, code draws from that photo with the ad's person instead, "
        "unless the photo is the one a cast member was made from. To draw a keepable shot new "
        "instead, change the scene's plan first (edit_scene)."
    )
    assert product_shots.STARTED.format(scenes="1, 2") == (
        "Started scenes 1, 2. Each drawn starting picture uses one shop photo, is checked "
        "against it and arrives on its own."
    )


def test_the_first_shot_match_line_reads_as_approved() -> None:
    assert product_shots.ONE_PHOTO_MATCH.format(number=4) == (
        "Image 4: an earlier shot of this same ad. Match its table, background props, cloth, "
        "loose things and light only. The product comes from image 1 alone, not from this picture."
    )
    assert (product_shots.MATCH_LOOK_SECONDS, product_shots.MATCH_WAIT_SECONDS) == (3, 420)


def test_source_photo_questions_and_findings_read_as_approved() -> None:
    assert shot_photo.COUNT_QUESTION == (
        "Give a tight box around the thing this shot shows from this photo: the product itself as "
        "it appears in the photo (not a printed picture of it, not its packaging, unless the shot "
        "is about the packaging). Give it in the picture (left, top, right, bottom as shares of "
        "the picture's width and height, 0 to 1). If it is not there, give a box of zero size."
    )
    assert shot_photo.WORN_DESCRIPTION == (
        "true when the thing is worn on a person's body in this photo (on a finger, wrist, neck, "
        "ear or head, or as clothing); false when it is held in a hand, lies or stands somewhere, "
        "or no person is in the photo"
    )
    assert shot_photo._Found.model_fields["worn"].description == shot_photo.WORN_DESCRIPTION
    assert shot_photo.LOOK_QUESTION == (
        "The first picture is a shop photo with a red box around what a video ad shot will show. "
        "The other pictures are numbered photos from the same shop.\n"
        "Which of these photos show the same thing from the same side, and in which is it largest "
        "and sharpest? List numbers best first, none if none."
    )
    assert shot_photo.SWAP_LINE.format(scene=3, first=4, pixels=200, photo=7, more=600) == (
        "Scene 3: in library photo 4 what this shot shows is only 200 pixels across, too few for "
        "its print and small parts to be copied. Library photo 7 shows it from the same side at "
        "600 pixels, so the shot was drawn from photo 7; that is now this shot's photo. To draw "
        "it from photo 4 after all, name 4 in a redo."
    )
    assert shot_photo.CUT_LINE.format(scene=3, photo=4, pixels=200) == (
        "Scene 3: in library photo 4 what this shot shows is only 200 pixels across and no shop "
        "photo shows it larger from that side, so the shot was drawn from photo 4 cut in close "
        "on it."
    )
    assert (
        shot_photo.GUESSED_LINE
        == "Its print and small parts in this picture are guessed, not copied."
    )


def test_the_new_photo_boxes_and_prompt_read_as_approved() -> None:
    box = product_shots.Shot.model_fields["photo_this_way"]
    assert box.is_required()
    assert box.description == product_shots.START_PHOTO_BOX
    assert product_shots.START_PHOTO_BOX == (
        "The library number of the ONE real photo this shot is drawn from, a shop photo or a "
        "customer's photo. Choose the photo that shows the product from the side the shot's "
        "camera sees, whatever the person in it is doing, with the product's own shape as the "
        "shot needs it (bent, folded or opened only when the shot shows it so), the one that "
        "shows the most of what the camera will see, with the product largest and sharpest. "
        "Null takes the photo the plan names for the scene."
    )
    redo = product_shots.Redo.model_fields["photo_this_way"]
    assert redo.default is None
    assert redo.description == (
        "Leave null to draw again from the shot's photo. A library number here replaces it with "
        "a shop photo or a customer's photo: "
        "the photo that shows the product from the side the shot's camera sees, the one that "
        "shows the most of what the camera will see."
    )
    assert product_shots.ONE_PHOTO_LINE == "Image 1: the shop's real photo of the product."
    assert product_shots.ONE_PHOTO_DESCRIPTION == "Draw one new photo: {description}"
    assert product_shots.PEOPLE_PLACE_LIGHT == "People, place and light: {words}"
    assert (
        product_shots.ON_PRODUCT_LINE == "What touches, holds or lies on the product: {on_product}"
    )
    assert product_shots.ONE_PHOTO_PRODUCT == (
        "The product is exactly the one in image 1, seen from the same side: every part, "
        "mark, zip, "
        "strip and piece of lettering keeps its shape, its size and its place on the product. "
        "Draw no part of the product that image 1 does not show. Add no logo, text or part."
    )
    assert product_shots.ONE_PHOTO_COLOUR.format(colour="blue") == "Draw the product in blue."
    assert product_shots.COLOUR_PHOTO_LINE.format(colour="blue") == (
        "The same product in the ad's colour, blue. Take only its colour from this photo."
    )
    assert product_shots.ONE_PHOTO_SCENE == (
        "Take the person, the place and the light from this shot's words and the other images. "
        "Do not copy image 1's background or person."
    )
    assert product_shots.ONE_PHOTO_END == "One complete, sharp vertical photo. No text added."
    assert product_shots.PHOTO_BLANK.format(scene=2) == (
        "Scene 2: photo_this_way is blank. Name the library number of the one shop photo this "
        "shot is drawn from. Nothing was drawn."
    )
    assert product_shots.PHOTO_UNUSABLE.format(scene=2, photo=5, why="Not usable.") == (
        "Scene 2: library photo 5 can't start this shot. Not usable. Name another shop photo "
        "in photo_this_way. Nothing was drawn."
    )
    assert product_shots.START_PHOTO_LEFT_OUT == (
        "Code ignored library photo {photo} for scene {scene}'s photo_this_way. {why}"
    )
    assert product_shots.START_PHOTO_OWNER_REFERENCE == (
        "This owner photo is a scene reference, not a photo of the product."
    )


def test_the_unseen_side_question_and_refusal_match_the_agreed_words() -> None:
    from jobs import side_check
    from jobs.plan_form import FreeScenePlan

    assert (
        side_check.QUESTION
        == """A video ad shot will show this product: {product}.
The shot, in the planner's words: "{shot}"
The picture is the one shop photo the shot will be drawn from. The picture model copies the
product from this photo. It can change the person, the pose, the place and the distance, and
it can turn the product part of the way (a three-quarter view of a side the photo shows
straight on is fine). It cannot know what a side looks like when the photo does not show that
side at all.
Does the shot's camera see a side of the product that this photo does not show at all (for
example the back when the photo shows the front, the other ear's side of a headset, the other
face of a two-faced product)?
Answer: photo_shows (the side or sides this photo shows, a few words), shot_needs (the side
the shot's camera sees, a few words), unseen_side (true or false), why (one short sentence).
A second question, apart from sides. Does the shot show the product opened up or taken apart in
a way this photo does not show at all: its inside, what is under a lid or cap, what is inside a
closed box or pack, or its contents out of it? A product only cropped by the photo's edge, or
worn, held, standing or lying in a new way, is not a reason.
Answer: hidden_state (true or false), what_hidden (a few words, empty when false)."""
    )
    assert side_check.PHOTO_LABEL == "The shop photo"
    assert product_shots.SIDE_CHECK_REDO == "{description}\nChange: {change}"
    assert product_shots.SIDE_SOURCE_CHANGED == (
        "The shot's source photo changed before drawing. Read the current plan and choose its "
        "photo."
    )
    assert side_check.UNSEEN == (
        "Scene {scene}: the shot's camera sees {needs}, and library photo {photo} shows {shows} "
        "({why}). The picture model draws only the sides its one photo shows, so it would make "
        "that side up."
    )
    assert side_check.HIDDEN == (
        "Scene {scene}: the shot shows {what_hidden}, and library photo {photo} does not show "
        "that at all. The picture model draws only what its one photo shows, so it would make "
        "that up."
    )
    assert side_check.DIRECTIONS == (
        "Turn the camera or change the action to what a photo shows, name in photo_this_way "
        "a photo that shows it, or tell that moment without the product in frame. If the "
        "shop owner asked for this shot in their own words, quote them in owner_asked_for "
        "and it is drawn; then tell the owner in one line that the product in that shot is "
        "guessed. The shop's real photos by side: {sides}."
    )
    assert side_check.WAYS == f"Nothing was drawn and nothing was charged. {side_check.DIRECTIONS}"
    assert side_check.FALLBACK_WAYS == f"The fallback was not drawn. {side_check.DIRECTIONS}"
    assert side_check.OWNER_LINE == (
        "Scene {scene} was drawn as the owner asked. Library photo {photo} may not show "
        "everything that shot shows, so part of the product in it may be guessed. Tell the "
        "owner so in one line."
    )
    assert side_check.QUOTE_NOT_FOUND == (
        "Scene {scene}: the words in owner_asked_for were not found in the owner's messages."
    )
    for form in (FreeScenePlan, product_shots.Shot, product_shots.Redo):
        assert form.model_fields["owner_asked_for"].description == (
            "The shop owner's own words asking for this shot, quoted exactly. Only when the "
            "owner asked for a shot the photo does not show."
        )
