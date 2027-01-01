"""Rules shared by more than one prompt, pinned at each module that uses them."""

import pytest

from jobs import watcher
from jobs.photos import PICK_INSTRUCTIONS

from .test_frozen_fact_check_rules import FACT_CHECK_VIDEO_WORDS


def test_the_ideas_size_fact_and_owner_size_box_keep_the_agreed_words() -> None:
    from agents.changing_facts import IDEAS_SIZE_FACT, IDEAS_SIZE_KNOWN
    from agents.plan_tools import OWNER_SIZE_BOX, OneAgentWritePlan
    from jobs.tiny_product import OWNER_SIZE_LINE

    assert IDEAS_SIZE_FACT.format(size="20 mm") == (
        "No real size was found for this product on the page, in the listing or in the photos. "
        "The app's guess is about 20 mm at its longest, rough. When you write a new Ideas "
        "card, ask the owner one size question with the guess as your pick. Leave the question "
        "out for a soft product that takes its size from the body wearing it, such as clothing."
    )
    assert OWNER_SIZE_BOX == (
        "The product's longest side in millimetres, as the owner gave it. A tap on the "
        "suggested size on the Ideas card counts as their answer. Leave null if they gave no size."
    )
    assert OneAgentWritePlan.model_fields["owner_longest_side_mm"].description == OWNER_SIZE_BOX
    assert IDEAS_SIZE_KNOWN == (
        "The owner gave the product's size. The Ideas card no longer needs a size question."
    )
    assert OWNER_SIZE_LINE.format(mm="110") == (
        "Size in the picture: the owner gave 110 mm as the product's longest side."
    )


def test_the_listing_measurement_questions_and_size_rule() -> None:
    from jobs import library, listing_size, product_look

    assert listing_size.READER_INSTRUCTIONS.format(
        name="Product", where=listing_size.TEXT_SOURCES
    ) == (
        "This is a shop's listing for one product: Product. List every size or measurement the "
        "listing\ngives for the product. For each: the words as written, the number and unit, "
        "which part it\nmeasures (the whole product, the main piece, a chain, cord or strap, the "
        "packaging, a pack count,\na clothing size), and where it stands (the title, an option "
        "or variant name, the description).\nWhen it is a ring size or a bracelet or bangle "
        "size, also give the width across in millimetres\nthat size stands for. List nothing "
        "the listing does not state. An empty list when it states none."
    )
    assert listing_size.PICTURE_SOURCE == "a picture"
    assert listing_size.PICTURE_INSTRUCTION == "Sizes printed in the listing's pictures count too."
    assert listing_size.PICTURE_LABEL == "Library picture {number}"
    assert (
        listing_size.BUYER_PICKED_FIELD
        == "True when this is one of a set of sizes the buyer can choose from."
    )
    assert library.STATES_MEASUREMENT_FIELD == (
        "states_measurement: true when the picture itself states a measurement of the product "
        "in numbers, such as a size chart, a drawing with dimensions, or a ruler or tape laid "
        "beside it. False otherwise."
    )
    assert product_look.LONGEST_SIDE_RULE == (
        "- longest_side_mm: the main part's longest side in millimetres, as a number, from the "
        "page's\n  size or a size the photos make plain; null when neither says. Count only a "
        "length of the\n  whole main part itself. A chain's, cord's or strap's length, a band's "
        "or wire's thickness,\n  a weight, a capacity, a clothing size, packaging or a count is "
        "never its size. A set of\n"
        "  sizes the buyer picks from is not one size."
    )
    assert product_look.LONGEST_SIDE_RULE in product_look.WRITER_INSTRUCTIONS


def test_the_real_picture_list_heading_matches_the_agreed_text() -> None:
    from jobs.real_pictures import LIST_HEADING

    assert LIST_HEADING == "Real pictures of this product, by library number:"


def test_the_producer_learns_when_to_draw_from_a_customer_photo() -> None:
    from jobs.library_sheets import CUSTOMER_SHEET
    from jobs.real_pictures import (
        CUSTOMER_HEADING,
        CUSTOMER_ORIGIN_LINE,
        CUSTOMER_PERSON,
        CUSTOMER_PHOTO_FACT,
    )

    assert (
        CUSTOMER_HEADING
        == "Customers' photos of this product, from the page's reviews, by library number:"
    )
    assert CUSTOMER_PHOTO_FACT == (
        "A customer's photo is a buyer's own picture of the product. It passed one automatic look "
        "as this product, which can be wrong; the shop's photos are certain. Use one only when no "
        "shop photo shows the side or the use a shot needs. A shot is drawn from it (its number in "
        "photo_this_way): the product is copied and the person and place are drawn new. It is "
        "never kept as the shot, pasted or shown on screen."
    )
    assert CUSTOMER_ORIGIN_LINE == "From a customer's photo on the shop's page."
    assert CUSTOMER_PERSON == "Shows a person."
    assert CUSTOMER_SHEET == "Customers' photos {numbers} (numbered on their sheet)"


def test_a_push_in_without_a_close_frame_preserves_the_agreed_words() -> None:
    from agents.one_agent_filming import SMALL_PUSH_IN_END, SMALL_PUSH_IN_PACE
    from agents.scene_agent.close_frame import NO_CLOSE_FRAME_PUSH_IN

    assert NO_CLOSE_FRAME_PUSH_IN == (
        "A push in can still be filmed without a close frame number: film with move push in "
        "and no close_frame, and the clip is a small, slow push in on the starting picture "
        "with no last frame."
    )
    assert SMALL_PUSH_IN_END == "a slightly closer view of the same scene"
    assert SMALL_PUSH_IN_PACE == "The camera pushes in slowly and evenly throughout the clip."


def test_a_failed_screen_verdict_is_told_on_the_library_line_as_a_fact() -> None:
    from jobs.library_items import not_for_on_screen_use
    from jobs.on_screen_check import FAILS, PASSES

    assert not_for_on_screen_use(FAILS, "A snapshot.") == " The on-screen check said: A snapshot."
    assert not_for_on_screen_use(PASSES, "A clear shop photo.") == ""
    assert not_for_on_screen_use("", "") == ""


def test_frame_words_notes_offer_a_drawing_if_the_frame_cannot_start_a_shot() -> None:
    from jobs import frame_words

    assert frame_words.NOT_REAL_NOTE == (
        "burned-in words on the product: it can start a drawing, it can't be kept as the shot"
    )
    assert frame_words.LEFT_NOTE == (
        "burned-in words code could not erase: it can start a drawing, it can't be kept as the shot"
    )
    assert frame_words.NOT_CHECKED_NOTE == (
        "not checked for burned-in words (the vision model's filter refused it): "
        "it can start a drawing, it can't be kept as the shot"
    )


def test_the_customer_photo_look_asks_the_agreed_questions() -> None:
    from jobs.customer_photo_screen import CUSTOMER_LABEL, QUESTION, SHOP_LABEL

    assert QUESTION == (
        "The first picture is a customer's photo from the reviews of a shop's product page. "
        "The pictures after it are the shop's own photos of the product: {name}.\n"
        "Answer about the customer's photo:\n"
        "- same_product: is the product in it the same product as in the shop's photos "
        "(the same thing, not another item, not something else)? yes, no, or cant_tell.\n"
        "- box: a tight box around the part of the product that can be seen, as percent of the "
        "photo's width and height (left, top, right, bottom, 0 to 100). A box of zero size "
        "if it is not there.\n"
        "- sharp: is that part sharp enough to see its details? yes or no.\n"
        "- side: which side of the product faces the camera.\n"
        "- how: how the product is in the photo.\n"
        "- colour: the product's colour, one or two words."
    )
    assert CUSTOMER_LABEL == "Customer's photo:"
    assert SHOP_LABEL == "Shop photo {number}:"


def test_real_photo_caption_notes_state_what_the_used_picture_can_show() -> None:
    from jobs import frame_words

    assert frame_words.PHOTO_ON_PRODUCT_NOTE == (
        "Burned-in words on the product ({where}): code can't remove them, so a shot kept "
        "from this picture shows them unless the part you use leaves them out."
    )
    assert frame_words.PHOTO_LEFT_NOTE == (
        "Burned-in words ({where}) that code could not erase: a shot kept from this picture "
        "shows them unless the part you use leaves them out."
    )
    assert frame_words.PHOTO_NOT_CHECKED_NOTE == (
        "Not checked for burned-in words (the vision model's filter refused the look): "
        "look at the picture yourself before you keep it."
    )
    assert frame_words.WORDS_IN_PICTURE == (
        "Library item {number}'s burned-in words ({where}) are in this picture: "
        "code could not remove them. Added words like these don't survive filming: a camera "
        "move carries words near the edges out of the frame, and the video model redraws small "
        "letters in every frame. Before you film from this picture, erase them from it and "
        "write those words on the words page, which draws them sharp over the moving clip."
    )
    assert frame_words.SOURCE_PHOTO_WORDS.endswith(frame_words.FILMED_WORDS)


@pytest.mark.parametrize(
    "name",
    # The shops and products the video reader was tried on (runs/video-frames-prototype/reader/,
    # CODING_STANDARDS.md).
    [
        "Rare Beauty",
        "blush",
        "applicator",
        "AirPods",
        "Helinox",
        "Levi",
        "Greenies",
        "Lemi",
        "Loop",
    ],
)
def test_the_product_videos_lines_name_no_shop_or_product(name: str) -> None:
    for line in (
        watcher.INSTRUCTIONS,
        watcher.PROBE_INSTRUCTIONS,
        FACT_CHECK_VIDEO_WORDS,
    ):
        assert name.casefold() not in line.casefold()


def test_the_draw_tool_keeps_product_reference_requirements() -> None:
    from agents.one_agent_scenes import DrawScenePicture
    from jobs.picture_rules import OPEN_RULE

    assert OPEN_RULE in DrawScenePicture.spec().description


def test_both_scene_tools_tell_the_side_fact() -> None:
    from agents.one_agent_filming import FilmScene
    from agents.one_agent_scenes import DrawScenePicture

    side_fact = (
        "The model invents any side or part of the product that no photo shows (a back, an "
        "inside, a clasp, an open state), so keep a photographed side to the camera. The product "
        "as photographed can be shown in a new situation, such as in a hand or on a table."
    )
    for tool in (DrawScenePicture, FilmScene):
        description = tool.spec().description
        assert side_fact in description
        assert "Never show a side or part no photo shows" not in description


def test_the_unseen_state_fact_matches_the_approved_words() -> None:
    from jobs.picture_rules import UNSEEN_STATE_FACT

    assert UNSEEN_STATE_FACT == (
        "The picture model and the video model know this product only from the pictures they are "
        "given. A part or state of the product that none of those pictures shows is invented by "
        "the model, and describing it in words does not make it right. Two invented examples: a "
        "jar shown with its lid off when no photo shows the jar open, and a watch turned over when "
        "no photo shows its back. The product as the photos show it can go into any new situation, "
        "such as in a hand, on a table or worn."
    )


def test_a_scene_place_edit_keeps_the_room_and_a_new_place_shows_the_room_alone() -> None:
    from jobs.scenes import SCENE_NEW_PLACE_PROMPT, SCENE_PLACE_EDIT_PROMPT

    assert SCENE_PLACE_EDIT_PROMPT == (
        "Draw this picture again as an upright 9:16 photo, from the same camera and in the same "
        "light, with this one change: {edit} Keep everything else exactly as it is, and add no "
        "text, captions or logos."
    )
    assert SCENE_NEW_PLACE_PROMPT == (
        "An upright 9:16 photo of this place: {place} No person, no hand, and no added text, "
        "captions or logos."
    )


def test_starting_picture_readiness_follows_the_visible_state_and_the_action() -> None:
    from agents.scene_agent.picture_check import STARTING_PICTURE_CONTEXT
    from jobs.picture_rules import OPEN_RULE

    question = " ".join(STARTING_PICTURE_CONTEXT.split())
    assert (
        "A product closed when the action needs it to start open fails. If the action can "
        "start with the product closed, or the scene only shows the problem, it passes."
    ) in question
    assert OPEN_RULE not in question


# Julian approved keeping selling pictures across the whole page in #953 on Dec 1, 2026.
# He approved the customer-photo exclusions in #1305 on Dec 6, 2026.
PICKER_KEEP_RULE_AS_APPROVED = """\
Keep every picture the shop uses to sell: the big photo at the top, the gallery and its \
thumbnails, photos in the description, lifestyle and in-use photos, how-to pictures, size \
charts, packaging and pictures of every version the shopper can choose. If the page sells \
two products together, keep the pictures of both. Keep pictures that show what this page \
sells next to other items and label them as a line-up, with where it stands (see target below).

Leave out cards made of words alone and distractions: rows sending the shopper to other \
products, any picture linking to another product's page, ads for something else, the shop logo, \
icons, badges, payment marks, and pictures in pop-ups and sign-up forms. If you're unsure \
whether a photo is a distraction, keep it.

Leave out of gallery_images and more_images photos from reviews, customer, buyer, creator, \
social, "shop the look" and shoppable sections, even when they show the product. That includes \
photos next to a buyer's name, rating or review. Answer customer_images with the I numbers of \
the photos in the reviews, customer, buyer, creator, social or shoppable sections of this \
product's own page. Leave out "shop the look" rows and rows that lead to other products."""


def test_the_photo_picker_keeps_selling_pictures_as_approved() -> None:
    assert PICKER_KEEP_RULE_AS_APPROVED in PICK_INSTRUCTIONS


def test_graphic_cuts_ask_for_only_the_real_photos_and_their_bounds() -> None:
    from jobs.graphic_cuts import INSTRUCTIONS

    assert INSTRUCTIONS == (
        "This is one picture from a shop's product page. Such pictures are often graphics: one "
        "or more real photographs laid out with words, logos, badges, drawn icons or plain colour "
        "panels, or several photographs joined in a grid. Find every real photograph in it that "
        "shows the product worn, held or used by a person, or the product in a real place. For "
        "each one give the largest rectangle that holds only that photograph: no words, no "
        "logos, no badges, no icons, no border and no part of another photograph. If words or a "
        "badge lie on top of a photograph, give the largest rectangle of it that is free of them "
        "and still shows the product. A drawing of the product or the product cut out on a plain "
        "panel is not a photograph to list. Give each rectangle as x0, y0, x1, y1 in percent of "
        "the picture's width and height, measured from the top left corner. If there is no such "
        "photograph, give an empty list."
    )


PICKER_SHOWN_BESIDE_AS_TESTED = """\
Three more kinds of picture come with the screenshots:

- Hidden pictures. Some numbered pictures could not be drawn in the screenshots because they \
sit inside a scroll box or behind a carousel slide, so you only see their number in the lists. \
Those are given to you as their own small pictures, labelled "I<n> (hidden)". The hidden-picture \
list says which box each one sits in and which drawn pictures share that box: a hidden picture \
that shares the gallery's box with gallery pictures is usually another gallery photo. Judge them \
by the same rules as the drawn pictures.

- Official photos R1, R2, ... are the shop's own gallery list and can include photos the \
screenshot didn't show. Every one of them is kept, so put every R number in record_images and \
give each an entry in pictures: label it for what it shows, even when that is another product, \
a card or packaging, and give it the copy_group of the I picture it is a copy of. Use the page \
itself to decide which I pictures to keep.

- Video players V1, V2, ... are the page's videos, each shown as its poster or first frame, \
with where it sits (box, position, and which pictures share its box). Answer gallery_videos \
with the V numbers of every video that sits in THIS product's own photo gallery: placed with \
the product photos, as one of the gallery's slides or thumbnails. Where a video sits decides, \
not what its frame shows: the frame only tells the players apart and is not used to judge what \
the video shows, which a later step does by watching it. The rules above apply only to pictures. \
Never leave out a gallery video because its frame looks like another product, shade or version. \
A video in \
a reviews, customer, buyer, creator, social or shoppable-video section of this product's own \
page is not a gallery video: answer it in customer_videos. Never a video in a "shop the look" \
row or any row that sends the shopper to other products, and never a muted background banner. \
Say in video_notes why you left out each video you did not pick.

customer_videos: the V numbers of every video that sits in a reviews, customer, buyer, creator, \
social or shoppable-video section of THIS product's own page. Where it sits decides, as for \
gallery videos; a later step watches it and leaves it out when it doesn't show this product. \
A video is in gallery_videos or customer_videos, never both."""


def test_the_photo_picker_is_told_of_the_pictures_beside_the_screenshot_as_tested() -> None:
    assert PICK_INSTRUCTIONS.endswith("\n\n" + PICKER_SHOWN_BESIDE_AS_TESTED)


def test_the_product_shot_order_matches_the_agreed_text() -> None:
    from jobs.picture_rules import REAL_PICTURE_ORDER

    assert REAL_PICTURE_ORDER == (
        "The picture model copies what a picture shows and guesses what no picture shows. A "
        "real picture (a shop photo, a photo the owner sent, a frame of a video on the shop's "
        "page, a photo cut out of a page graphic) shows the shop's exact product. So from "
        "most exact to least, a shot that shows the product can be made six ways. 1: a real "
        "picture kept as the shot (use_shop_photo with crop or extend): the product is the "
        "shop's own pixels. 2: the scene drawn around a real picture (use_shop_photo with "
        "method draw_around): the picture model gets the picture inside the frame and draws "
        "only the rest, so the product, the hand or body it sits on and its size stay as "
        "photographed. 3: way 2 with only the product's colour changed, when the ad's colour "
        "is another one: code asks for that one change. 4: the real product pasted into a "
        "drawn scene (use_shop_photo with real_product_in_scene): the picture model draws "
        "the scene, then code pastes the photo's own pixels of the product over the model's "
        "copy, so the product's shape and details are the photo's. It fits a product seen "
        "whole and on its own, from the same side as the photo shows it, with nothing in "
        "front of it (a pendant on a neck, a bottle on a table). It does not fit a product "
        "that is used, bent, worn as cloth or held in a closed hand: the photo does not hold "
        "that pose, so the model draws it. 5: a new picture drawn starting from the real "
        "picture that shows the product this way (photo_this_way with draw_product_shots): "
        "the model redraws the product from a picture that shows it. 6: a shot no real "
        "picture shows: the model guesses the product. Plan each shot from the top of this "
        "list down. You choose."
    )


def test_the_paste_fit_matches_the_agreed_text() -> None:
    from jobs.picture_rules import PASTE_FITS

    assert PASTE_FITS == (
        "It fits a product seen whole and on its own, from the same side as the photo shows "
        "it, with nothing in front of it (a pendant on a neck, a bottle on a table). It does "
        "not fit a product that is used, bent, worn as cloth or held in a closed hand: the "
        "photo does not hold that pose, so the model draws it."
    )


def test_the_more_exact_ways_match_the_agreed_text() -> None:
    from jobs.picture_rules import MORE_EXACT_WAYS

    assert MORE_EXACT_WAYS == (
        "The more exact ways, from most exact: keep a real picture that shows the product "
        "the way this shot needs it (use_shop_photo with crop or extend), draw the scene "
        "around it (method draw_around), paste the real product into a drawn scene "
        "(real_product_in_scene) when the product is seen whole and on its own as a photo "
        "shows it, then start a new drawing from a photo that shows the product this way."
    )


def test_the_first_product_flag_matches_the_agreed_text() -> None:
    from agents.scene_agent.product_flags import FIRST_FLAG_FACT
    from jobs.picture_rules import MORE_EXACT_WAYS, PART_FIX_ORDER

    assert FIRST_FLAG_FACT == (
        "The check failed this picture on the product. Drawing or editing the same way again "
        f"mostly gives the same fault. {PART_FIX_ORDER} {MORE_EXACT_WAYS}"
    )


def test_picture_fix_facts_match_the_agreed_text() -> None:
    from jobs.picture_rules import MORE_EXACT_WAYS, PART_FIX_ORDER, PICTURE_FIX_FACTS

    assert PICTURE_FIX_FACTS == (
        "A fault in how the product or a shot looks is mostly in the starting picture. The same "
        "picture mostly gives the same result, and new words alone mostly don't fix it. "
        f"{PART_FIX_ORDER} "
        "When a new starting picture is needed, the picture model copies what a real picture "
        f"shows and guesses the rest. {MORE_EXACT_WAYS} When no photo shows the view needed, "
        "change the shot in the plan with edit_scene to a view a real picture shows before "
        "drawing it again from words."
    )


def test_the_ideas_photo_guidance_matches_the_agreed_words() -> None:
    from agents.plan_card import (
        IDEA_PHOTOS,
        PICK_PICTURES_NOTE,
        SHOOTING_NOTE,
        SHOOTING_NOTE_SHORT,
    )
    from jobs.picture_rules import (
        DEC25_BEFORE_IDEAS,
        MAIN_BEFORE_IDEAS,
        OLD_BEFORE_IDEAS,
        PHOTOS_FIRST_BEFORE_IDEAS,
        REASONS_BEFORE_IDEAS,
        ROUND_4_BEFORE_IDEAS,
    )

    assert ROUND_4_BEFORE_IDEAS == (
        "Before you write the ideas. The picture model and the video model know this product "
        "only from the pictures they are given. A part or state of the product that none of "
        "those pictures shows is invented by the model, and describing it in words does not make "
        "it right. Two invented examples: a jar shown with its lid off when no photo shows the "
        "jar open, and a watch turned over when no photo shows its back. The product as the "
        "photos show it can go into any new situation, such as in a hand, on a table or worn. "
        "The pictures are the photos in the library above and any the owner sends. A shot kept "
        "from a real picture, or drawn around one, shows the shop's exact product. A shot the "
        "picture model draws new often changes the product's details, even when it starts from a "
        "photo. A shot kept from a real picture also shows that picture's own people and place. "
        "So write each idea from the real pictures: look at who is in them, where they are and "
        "what the product is doing there, make those the idea's product shots, and write the "
        "story that joins them, with its people and places taken from those pictures. On each "
        "shot, starts_from_photo names the real picture the shot starts from. Real pictures from "
        "one shoot (the same person, clothes, pose and place) look like one picture to a viewer, "
        "so two shots that start from them read as the same picture shown twice. So give each "
        "product shot its own look: a real picture that shows another view, or a wider scene "
        "drawn around the same picture (draw_around)."
    )
    assert IDEA_PHOTOS == (
        "The idea you are planning starts its shots from these real pictures: {shots} Give each "
        "shot its picture in the plan's photo boxes. A shot kept from a real picture shows that "
        "picture's own people and place, so plan each of those scenes as its picture's own "
        "moment."
    )
    assert DEC25_BEFORE_IDEAS == (
        "Before you write the ideas. Use both the page and the pictures. Something you see in a"
        " picture can be the start of a story.\n"
        "Start from the want: why anyone wants this kind of thing, and what is better once they"
        " have it. Every story is built on it, and what is special about this product is the "
        "proof inside the story.\n"
        "Write each story idea in the story playbook's order: the want, the buyer in one "
        "moment, the one belief the ad changes, the change that shows it, the one sentence, "
        "then the shots. Something changes between the first shot and the last, and the product"
        " causes it: the story ends with the buyer having what they wanted, the product worn or"
        " in use. A walk through the pictures is not a story.\n"
        "A stranger watches the ad once, with the sound off. Within the first three seconds "
        "they know who this is, what they want and what is in the way, and the first shot of a "
        "story is that person in a clear action. The story playbook's Easy to follow list has "
        "the rest.\n"
        "What goes on the card depends on the product and on what the owner asked.\n"
        "- When how the product looks is what sells it: one product-shot idea and two stories.\n"
        "- When what the product does is what sells it: three stories.\n"
        "- When the owner asked for product shots: three product-shot ideas.\n"
        "A product-shot idea has no story: close shots of the product, the camera moving in on "
        "what makes it worth buying, each shot with its own look. The story playbook's lines "
        "about the first shot and the change are for stories, not for it.\n"
        "Each story on the card is built on a big want from the card's want box: its own want "
        "when the product has several, the same want with another person or moment when it has "
        "one. A story is not built on a bare feature to make the three differ. Recommend the "
        "story that would make a stranger want the product most, unless the owner asked for "
        "product shots.\n"
        "Do not choose pictures for the shots yet. You give each shot its picture when you plan"
        " the idea the owner picks. The picture model and the video model know this product "
        "only from the pictures they are given. A part or state of the product that none of "
        "those pictures shows is invented by the model, and describing it in words does not "
        "make it right. Two invented examples: a jar shown with its lid off when no photo shows"
        " the jar open, and a watch turned over when no photo shows its back. The product as "
        "the photos show it can go into any new situation, such as in a hand, on a table or "
        "worn. So a story that needs a side, a part or a state of the product that no picture "
        "shows cannot be filmed right. People in the ideas. The picture and video models make a"
        " person who has nothing to do face the camera, hold the product up and smile, and "
        "viewers read that as AI at once. A person busy with something of their own, for a "
        "reason, looks at what they are doing. So when an idea has people, build it around what"
        " they are in the middle of doing (packing for a trip, laying a table, coming in from a"
        " run), with the product as part of it. An idea whose shots need someone to show the "
        "product or react to it leaves the models nothing to film but a pose. A person on "
        "camera can do things. They cannot show a thought. A shot whose point is what someone "
        "notices, wants, is unsure of or cannot manage leaves the models nothing to film but "
        "mime: a stop, a look around, a finger tracing the thing. So show a problem as "
        "something that happens, done inside the shot: the awkward way they get by without the "
        "product, carried through (a door nudged shut with a foot because both arms hold the "
        "laundry), or the thing going wrong. Put the problem in the objects, in the same frame "
        "as the person, so the viewer works it out from the picture, and let the line on screen"
        " name it. When the shop owner asks for a person talking to the camera or showing the "
        "product to it, their words decide."
    )
    # Sent from Dec 22 2026: saved chats replay it word for word.
    assert REASONS_BEFORE_IDEAS == (
        "Before you write the ideas. Use both the page and the pictures. Something you see in "
        "a picture can be the start of a story.\n"
        "Write each story idea in the story playbook's order: the buyer in one moment, the one "
        "belief the ad changes, the change that shows it, the one sentence, then the shots. "
        "Something changes between the first shot and the last, and the product causes it. A "
        "walk through the pictures is not a story.\n"
        "A stranger watches the ad once, with the sound off. Within the first three seconds "
        "they know who this is, what they want and what is in the way, and the first shot of a "
        "story is that person in a clear action. The story playbook's Easy to follow list has "
        "the rest.\n"
        "What goes on the card depends on the product and on what the owner asked.\n"
        "- When how the product looks is what sells it: one product-shot idea and two "
        "stories.\n"
        "- When what the product does is what sells it: three stories.\n"
        "- When the owner asked for product shots: three product-shot ideas.\n"
        "A product-shot idea has no story: close shots of the product, the camera moving in on "
        "what makes it worth buying, each shot with its own look. The story playbook's lines "
        "about the first shot and the change are for stories, not for it.\n"
        "The stories on one card sell different reasons to buy. Recommend a story, unless the "
        "owner asked for product shots.\n"
        "Do not choose pictures for the shots yet. You give each shot its picture when you "
        "plan the idea the owner picks. The picture model and the video model know this "
        "product only from the pictures they are given. A part or state of the product that "
        "none of those pictures shows is invented by the model, and describing it in words "
        "does not make it right. Two invented examples: a jar shown with its lid off when no "
        "photo shows the jar open, and a watch turned over when no photo shows its back. The "
        "product as the photos show it can go into any new situation, such as in a hand, on a "
        "table or worn. So a story that needs a side, a part or a state of the product that no "
        "picture shows cannot be filmed right. People in the ideas. The picture and video "
        "models make a person who has nothing to do face the camera, hold the product up and "
        "smile, and viewers read that as AI at once. A person busy with something of their "
        "own, for a reason, looks at what they are doing. So when an idea has people, build it "
        "around what they are in the middle of doing (packing for a trip, laying a table, "
        "coming in from a run), with the product as part of it. An idea whose shots need "
        "someone to show the product or react to it leaves the models nothing to film but a "
        "pose. When the shop owner asks for a person talking to the camera or showing the "
        "product to it, their words decide."
    )
    # The older notes keep the people paragraph they were sent with.
    old_people = REASONS_BEFORE_IDEAS[REASONS_BEFORE_IDEAS.index("People in the ideas.") :]
    assert PHOTOS_FIRST_BEFORE_IDEAS == f"{ROUND_4_BEFORE_IDEAS}\n{old_people}"
    assert MAIN_BEFORE_IDEAS == f"{OLD_BEFORE_IDEAS}\n{old_people}"
    assert PICK_PICTURES_NOTE == (
        "Now give each shot of the picked idea its picture, without rewriting the story around "
        "the pictures. For each shot ask: must the viewer trust what they see of the product "
        "here (its pattern, a detail, the logo, the inside, the close look at the product)? "
        "Then the shot starts from a real picture, which shows the shop's exact product. Every "
        "other shot (the person, the room, the moment) is drawn, with the product smaller in "
        "the frame or on screen briefly. As a rule of thumb, real pictures carry one or two "
        "shots of a story ad. In a product-shot idea every shot starts from a real picture."
    )
    assert SHOOTING_NOTE == (
        "Keeping the story readable when it is filmed. Each shot carries a short must-be-seen "
        "list. Put it in that shot's picture request, with those things large and in the "
        "foreground: the video model drops small things at the back first. A crowd or a place "
        "the story needs goes into the starting picture, never only into the filming request, "
        "and when it comes back in a later shot, start that shot from the same picture so it "
        "does not change. Words on a phone, a card, a note or a sign are not drawn: they go on "
        "as on-screen words, each beside the person whose words they are. Look at every "
        "starting picture and every clip for its list, and make it again when something on the "
        "list is missing."
    )
    assert SHOOTING_NOTE_SHORT == (
        "Keep the story readable when it is filmed: each shot's must-be-seen list goes into "
        "its picture request, large and in the foreground; words on a phone, card, note or "
        "sign go on as on-screen words beside their owner, never drawn; look for the list in "
        "every starting picture and clip, and make it again when something is missing."
    )


def test_paste_pose_check_matches_the_agreed_words() -> None:
    from agents.one_agent_pictures import POSE_DOES_NOT_FIT
    from agents.scene_agent.new_place_photo import PASTE_POSE_FACT
    from jobs.pose_fit import PHOTO_LABEL, QUESTION

    assert PASTE_POSE_FACT == (
        "The wearer and chain length can change. The product keeps its photographed pose and "
        "must appear from the same side, whole and unobstructed. Before pasting into a new place, "
        "code checks whether the photographed pose fits the scene."
    )
    assert PHOTO_LABEL == "The shop photo"
    assert QUESTION == (
        "This is a shop photo of a product. It will be cut out and placed into a new picture pixel "
        "for pixel: same tilt, same shape, nothing bent, turned or opened. "
        "The new picture: {shot}\n"
        'Can the product be in that picture exactly as it is in this photo? Answer "fits" true or '
        "false and one line why. It does not fit when the photo shows it floating or leaning with "
        "nothing holding it and the new picture rests it on a surface, or when the new picture "
        "needs it worn, held, bent or opened in another way than the photo shows."
    )
    assert POSE_DOES_NOT_FIT == (
        "Not pasted, nothing was charged: library photo {number} shows the product posed in a way "
        "that can't sit in this scene without being turned or reshaped ({why}). Draw the shot from "
        "that same photo instead (draw_product_shots with photo_this_way {number}), or paste from "
        "a photo that shows the product posed as this scene needs it."
    )


def test_filming_the_real_product_keeps_the_agreed_advice() -> None:
    from agents.scene_agent.small_in_frame import REAL_PRODUCT_FILM_FACT

    assert REAL_PRODUCT_FILM_FACT == (
        "This picture holds the shop's real product. The video model redraws a product's small "
        "parts within about a second, and a fixed last frame made from the real product holds "
        "them best, so when the shot allows it (a zoom in or out, a slide, a small movement), end "
        "on one: end_picture, or show_close_frame with its close_frame and a push in. When the "
        "shot can't end on a fixed picture (a worn product turning with the body, a big or fast "
        "action, a talking shot), four things help the product last: a short clip, 2 to 4 seconds, "
        "because the redraw grows with every second; the product keeps facing the same way, "
        "because a side the picture doesn't show is made up; nothing passes in front of it, "
        "because what comes back after being covered is redrawn; and the product large in the "
        "frame, because the fewer pixels a part has, the sooner it is redrawn."
    )


def test_the_whole_part_fix_matches_the_agreed_text() -> None:
    from agents.scene_agent.part_fix import WHOLE_WORDS

    assert WHOLE_WORDS == (
        "Picture 1 is a finished photo. Picture 2 is a real photo of the product, "
        "seen from the same side.\n"
        "Change only this part of the product in picture 1: {part}. Make it match picture 2.\n"
        "Keep every other part of the product exactly as it is in picture 1. Keep the product "
        "at the same place, the same size and the same angle.\n"
        "Copy only the product from picture 2, not the people, loose items or room around it. "
        "Write no word or mark that picture 2 does not show.\n"
        "Everything else in picture 1 stays exactly as it is: the people and their faces, "
        "the room, the light, the framing."
    )


def test_the_zoom_part_fix_matches_the_agreed_text() -> None:
    from agents.scene_agent.part_fix_zoom import PUT_BACK_WORDS, ZOOM_WORDS
    from agents.scene_agent.product_redraw import FIND_WHOLE

    assert ZOOM_WORDS == (
        "Picture 1 is a close-up cut from a larger photo. Picture 2 is a real photo of "
        "the product, seen from the same side.\n"
        "Change only this part of the product in picture 1: {part}. Make it match picture 2.\n"
        "Keep every other part of the product exactly as it is in picture 1. Keep the product "
        "at the same place, the same size and the same angle.\n"
        "Copy only the product from picture 2, not the people, loose items or room around it. "
        "Write no word or mark that picture 2 does not show.\n"
        "Everything else in picture 1 stays exactly as it is."
    )
    assert PUT_BACK_WORDS == (
        "Picture 1 is a finished photo with a red box drawn on it. Picture 2 is a corrected "
        "close-up of the area inside the red box.\n"
        "Put picture 2 into the red box of picture 1, at the box's size, so everything inside "
        "the box looks exactly as in picture 2.\n"
        "Keep the product exactly the size it has in picture 2 at the box's size: "
        "no bigger and no smaller than it was in picture 1.\n"
        "Remove the red box line. Blend the border so no edge shows.\n"
        "Everything outside the box stays exactly as it is: the people and their faces, "
        "the room, the light, the framing."
    )
    assert FIND_WHOLE == (
        "Find the product shown in the reference photo inside the picture.\n"
        "Give a tight box around the WHOLE product: every part of it that shows, including any "
        "chain,\n"
        "cord, strap or arm. Give it in the picture (left, top, right, bottom as shares of the "
        "picture's\n"
        "width and height, 0 to 1). If it is not there, give a box of zero size."
    )


def test_owner_redraw_names_the_saved_shop_photo() -> None:
    from agents.look_check import FIX_FACTS, REDRAW_SOURCE_FACT

    assert REDRAW_SOURCE_FACT == (
        "A picture from draw_scene_picture is drawn new in one step; a picture from "
        "draw_product_shots is drawn new from its one photo."
    )
    assert REDRAW_SOURCE_FACT in FIX_FACTS


def test_a_redo_prints_why_its_exact_source_is_unavailable() -> None:
    from agents.product_shots import SAVED_SHOT_PHOTO_CHANGED

    assert SAVED_SHOT_PHOTO_CHANGED == (
        "The saved shot was drawn from an earlier file for this library photo."
    )


def test_a_customer_photo_used_for_a_shot_is_named_as_the_source() -> None:
    from agents.look_check import PART_PHOTO_CUSTOMER
    from agents.scene_agent.shot_photo import CUSTOMER_SWAP_LINE
    from agents.scene_agent.shot_side_after_draw import CUSTOMER_REDRAW_LINE, GUESSED_CUSTOMER_LINE

    assert CUSTOMER_SWAP_LINE.format(scene=1, first=2, pixels=100, photo=3, more=150) == (
        "Scene 1: in library photo 2 what this shot shows is only 100 pixels across, too few "
        "for its print and small parts to be copied. Library photo 3 is a customer's photo "
        "showing it from the same side at 150 pixels, so the shot was drawn from photo 3; "
        "that is now this shot's photo. To draw it from photo 2 after all, name 2 in a redo."
    )
    assert CUSTOMER_REDRAW_LINE.format(scene=1, side="back", first=2, label="front", photo=3) == (
        "Scene 1: the first drawing came out seen from the back, and library photo 2 shows "
        "the front. It was drawn again from library photo 3, a customer's photo that shows "
        "the back; that is now this shot's photo."
    )
    assert GUESSED_CUSTOMER_LINE.format(first=2) == (
        "What only library photo 2, a customer's photo, shows is guessed in this picture, "
        "not copied. To show it as it really is, use "
        "draw_product_shots with photo_this_way set to 2. You can also keep this picture "
        "and make a different part the point of the shot."
    )
    assert PART_PHOTO_CUSTOMER == "a customer's photo picked for the fix"


def test_the_size_source_names_a_customer_photo_and_preserves_a_rough_measure() -> None:
    from jobs import tiny_product

    assert tiny_product.CUSTOMER_WORN_SIZE_LINE.format(mm=12) == (
        "Size in the picture: this product is about 12 mm at its longest, read from a "
        "customer's photo of it worn (the page gives no size)."
    )
    assert tiny_product.CUSTOMER_ROUGH_SIZE_LINE.format(mm=12) == (
        "Size in the picture: this product is about 12 mm at its longest, measured roughly "
        "against a person or a thing beside the product in a customer's photo "
        "(the page gives no size)."
    )
    assert tiny_product.CUSTOMER_ROUGH_SIZE_NOTE == (
        "The product's size was measured roughly against a person or a thing beside the "
        "product in a customer's photo (the page gives no size)."
    )


def test_the_small_product_zoom_matches_the_agreed_text() -> None:
    from agents.scene_agent.zoom_after_draw import SMALL_WORDS

    assert SMALL_WORDS == (
        "Picture 1 is a close-up cut from a larger photo. Picture 2 is a real photo of "
        "the product, seen from the same side.\n"
        "Redraw the product in picture 1 so it is exactly the product of picture 2: every part, "
        "mark, zip, strip and piece of lettering, each at its own place on the product, with the "
        "same shape and proportions. Draw no part, mark or word that picture 2 does not show.\n"
        "Keep the product where it is in picture 1, at the same size, worn or held or standing "
        "the same way, in the same pose. Copy only the product from picture 2, not the people, "
        "loose items or room around it.\n"
        "Everything else in picture 1 stays exactly as it is."
    )


def test_the_rough_size_and_text_guess_use_the_agreed_words() -> None:
    from jobs import rough_product_size, tiny_product

    assert rough_product_size.GUESS_INSTRUCTIONS == (
        "Estimate the main part's longest side in mm, one number."
    )
    assert tiny_product.FROM_BESIDE_WORDS == (
        "at its longest, measured roughly against a person or a thing beside the product in "
        "the shop's photos (the page gives no size)."
    )


def test_the_person_measure_reads_worn_bands_and_boxes_only_the_product() -> None:
    from jobs import body_measure

    assert (
        "0-1000 numbers.\n"
        "Box the product itself, never its packaging or a printed picture of it.\n\n"
        "Then say whether"
    ) in body_measure.INSTRUCTIONS
    assert (
        "Give a short reason either way.\n"
        "A ring or bangle worn on a finger or wrist counts as readable when its full width "
        "across that finger or wrist is in view: that width is its longest side, and the part "
        "of the band behind the finger does not matter; box only that visible width. If no\n"
        'person wears or holds the product, say person "none".'
    ) in body_measure.INSTRUCTIONS


def test_the_post_draw_side_check_matches_the_agreed_text() -> None:
    from agents.scene_agent import shot_side_after_draw as check

    assert check.QUESTION == (
        "This picture is one shot of a video ad for this product: {product}. Which side of the "
        "product faces the camera?\n"
        "Answer side: exactly one of these words: front, back, side, top, none. When the product "
        "is turned between two\n"
        "sides, give the side the camera sees more of. Also answer second_side: the other side "
        "when it is turned between\n"
        "two, else none."
    )
    assert check.REDRAW_LINE == (
        "Scene {scene}: the first drawing came out seen from the {side}, and library photo {first} "
        "shows the {label}. It was drawn again from library photo {photo}, which shows the {side}; "
        "that is now this shot's photo."
    )
    assert check.GUESSED_LINE == (
        "What only library photo {first} shows is guessed in this picture, not copied. Ways on: to "
        "show it as it really is, keep library photo {first} itself as the shot; or keep this "
        "picture and do not make that part the point of the shot."
    )
    assert check.NO_MATCH_LINE == (
        "Scene {scene}: this drawing came out seen from the {side}, and no shop photo shows the "
        "product's {side}, so that side is guessed, not copied. Ways on: change the action or the "
        "camera so the {label} that library photo {photo} shows faces the camera, or keep a shop "
        "photo itself as the shot."
    )


def test_a_customer_photo_is_a_drawing_reference_only() -> None:
    from agents.look_check import REDRAW_FROM_CUSTOMER
    from agents.one_agent_pictures import CUSTOMER_PHOTO_KEEP_REFUSAL
    from agents.one_agent_scenes import AROUND_TOOL_FACT
    from agents.producer_words import CUSTOMER_PHOTO_LEFT_OUT
    from agents.product_shots import STARTED_FROM_CUSTOMER_PHOTO, STARTED_WITH_CUSTOMER_PHOTOS
    from agents.scene_agent.photos import CUSTOMER_PHOTO_LINE
    from jobs.library import CUSTOMER_PHOTO_ON_SCREEN_NOTE
    from jobs.real_pictures import CUSTOMER_SHOT

    assert CUSTOMER_PHOTO_LINE == "Image 1: a customer's photo of the product."
    assert CUSTOMER_PHOTO_ON_SCREEN_NOTE == "a customer's photo"
    assert AROUND_TOOL_FACT == (
        "This tool always draws a new picture; the photo the scene's plan names in "
        "photo_this_way goes in as a reference. To keep a real picture itself and have the scene "
        "drawn around it, use use_shop_photo with that library_item and method draw_around."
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


# Julian approved these words on Dec 25 2026 after watching 7 ads made with them (specs
# #2102 and #2121).
def test_the_people_notes_match_the_agreed_words() -> None:
    from jobs.picture_rules import (
        DEC25_PEOPLE_BEFORE_FILM,
        PEOPLE_BEFORE_PICTURES,
        PEOPLE_BEFORE_PLAN,
    )

    assert PEOPLE_BEFORE_PLAN == (
        "People in the plan. For each shot that shows a person who is not talking to the "
        "camera, write what they are in the middle of doing and why, and what their eyes are "
        "on (their hands, the thing they work on, someone else in the scene, something off "
        "frame). Each action is something that gets done within the shot's seconds: a shot "
        "written as noticing, hesitating, checking or not managing films as mime. Where the story "
        "changes, and in its last shot, the task is the next real thing the change makes "
        "possible, done with the eyes on it. A second person or an animal in those shots does "
        "something too. A person "
        "given a task looks at the task; a person given only a feeling, or only the product, "
        "looks at the lens. The camera shows the product, the person does not. Three ways "
        "keep the product in view without anyone showing it: an action that uses the product "
        "the way it is used, which puts it in view by itself (fastening it, pouring from it, "
        "zipping it shut); one planned close shot of the product in use, filmed from close "
        "and not looked at by the person; a slow camera move toward the product while the "
        "person carries on. A shot of someone watching, waiting or admiring has no movement "
        "in it and films as a still pose, so give them something visible to do."
    )

    assert PEOPLE_BEFORE_PICTURES == (
        "The video model continues whatever the starting picture shows, so a posed starting "
        "picture gives a posed clip. Describe the person caught in the middle of the planned "
        "action: hands on the task, eyes on it, body turned the way the task turns it. Say "
        "where the camera is: where someone standing nearby would be, a few steps away and "
        "off to one side, the person off-centre; something at the edge of the frame partly in"
        " the way (a doorframe, a shoulder, the edge of a table) helps. A camera centred in "
        "front of a person at their eye level makes the picture model turn them to face it. "
        "Words the picture model turns into a pose, each with what works in its place: "
        '"smiling", "happy", "confident" give a fixed smile at the lens, so name what the '
        'person is doing; "stands", "poses", "model" give a still body facing front, so name '
        'the task; "beautiful", "advertisement", "commercial" add ad polish and a model\'s '
        'face, so describe the place and the light and ask for real-looking skin; "product '
        "clearly visible, facing the camera\" turns the product to the lens in the person's "
        "hand, so say where the camera stands so that it sees a photographed side. When a "
        "newly drawn person's face stays out of view and the neck is in it, the top edge of "
        "the frame sits between the nose and the lips, so the chin and jaw show where the "
        "neck starts: a frame cut exactly at the chin leaves a neck that reads as a long "
        "column. A shot kept from a real picture, or widened from one, keeps its person as "
        "photographed, and nothing is added above a photo that ends at the neck. When the "
        "shop owner asks for a look to the camera, their words decide."
    )

    assert DEC25_PEOPLE_BEFORE_FILM == (
        "A person is in this shot. The video model fills time that has no action in it with a"
        " posed smile or a look at the lens. So the actions open with the person already "
        "doing what the picture shows, and carry on. Fill the clip's seconds with small real "
        "movements in time order (a breath, a shift of weight, a hand pushing hair back, "
        "reaching for the next thing). The eyes rest on what the hands are doing and go "
        "somewhere new only when the body does (she looks where she is about to walk): the "
        "video model plays a change of look as a turn of the head, so a look written at each "
        "beat comes out as someone looking left and right. Describe the steps of the action. "
        "Leave face and feeling words out: the feeling shows through what the person does "
        '("lets out a breath after the last knot", not "relieved"). Words the video model '
        'turns into acting, each with what works in its place: "holds up", "presents", '
        '"shows" the product become a sales pose, so write an action that uses it; "smiles", '
        '"happy", "satisfied" become a fixed smile, so write a reaction to something that '
        'happens (laughs when the dog jumps up); "looks at the camera", "turns to the camera"'
        ' break the moment, so give a target in the scene; "stops short", "hesitates", '
        '"notices", "glances around", "searches" become mime, so write the thing that gets '
        'done; "watching", "waiting", "admiring" freeze, so write a visible movement (leans '
        "in, shades their eyes). The camera does the showing: a slow move toward the product,"
        " or an angle that keeps it in view while the person carries on. When the shop owner "
        "asks for a bigger reaction, a look to the camera or a gesture, their words decide."
    )


# Julian asked to ship these words on Dec 25 2026 after watching 7 ads made with them (spec
# #2121). Each is the wording before it, pinned in full above, with the passages named here.
def test_the_note_before_the_ideas_gives_a_story_its_shape_and_an_action_after_the_change() -> None:
    from jobs.picture_rules import DEC25_BEFORE_IDEAS, PARTS_BEFORE_IDEAS

    shape_comes_after = "the one sentence, then the shots. "
    action_comes_after = "leaves the models nothing to film but a pose. "
    assert DEC25_BEFORE_IDEAS.count(shape_comes_after) == 1
    assert DEC25_BEFORE_IDEAS.count(action_comes_after) == 1
    assert PARTS_BEFORE_IDEAS == DEC25_BEFORE_IDEAS.replace(
        shape_comes_after,
        f"{shape_comes_after}The two pictures test gives the story its shape, the shape gives it "
        "its shots, and the shots give it its length. ",
    ).replace(
        action_comes_after,
        f"{action_comes_after}When things change, and in the last shot, someone does the next "
        "real thing the change makes possible, and the feeling shows through that action. A "
        "second person or an animal there acts too, and never only watches. ",
    )


# Julian asked to ship these words on Dec 26 2026 after watching 7 ads made with them (spec
# #2125): what the buyer misses and why to buy come before the story.
def test_the_note_before_the_ideas_asks_what_is_missed_and_why_to_buy_before_the_story() -> None:
    from jobs.picture_rules import BEFORE_IDEAS, PARTS_BEFORE_IDEAS, STORY_END, STORY_START

    assert STORY_START == (
        "The first shot shows what the person misses, and they do not have the product yet: it "
        "is not on them, not in use and not in the picture, even hidden under something. The ad "
        "ends with them having it."
    )
    assert STORY_END == (
        "The last shot happens in the moment the person wanted the product for (the party, the "
        "drive, the first day), and they have what they wanted, with the product worn or in use. "
        "Getting ready, deciding and putting it on belong to the start or the middle."
    )
    told = PARTS_BEFORE_IDEAS
    for before, now in (
        (
            "order: the want, the buyer in one moment, the one belief the ad changes, the change "
            "that shows it, the one sentence, then the shots. The two",
            "order: the buyer in one moment and the want, what this person loses or misses today "
            "without the product, the scene that shows why to buy this product at this price, and "
            "only then the one belief the ad changes, the change that shows it, the one sentence "
            "and the shots. When nothing real is missed, the idea is not there yet: find another. "
            f"{STORY_START} The viewer sees the product do the thing that makes it worth buying; "
            "words on screen may name it and do not count alone, and a reason is never made up. "
            f"{STORY_END} Keep asking 'so what?' until that ending is worth the product's price."
            "\nThe two",
        ),
        (
            "Something changes between the first shot and the last, and the product causes it: "
            "the story ends with the buyer having what they wanted, the product worn or in use. ",
            "Before you write a shot, say what it does for the story; a shot the viewer would "
            "not miss is left out. Something changes between the first shot and the last, the "
            "product causes it, and the two pictures look different because of it. ",
        ),
        (
            "Recommend the story that would make a stranger want the product most, unless",
            "Recommend the story whose ending is most worth the product's price to a stranger, "
            "unless",
        ),
        (
            "the idea the owner picks. ",
            "the idea the owner picks. One exception: when the product is used on a screen or on "
            "paper and has no body to film, the scene that shows why to buy it names the shop's "
            "own picture of it. ",
        ),
    ):
        assert told.count(before) == 1
        told = told.replace(before, now)
    assert told == BEFORE_IDEAS


def test_the_people_note_before_filming_writes_the_action_after_the_change() -> None:
    from jobs.picture_rules import DEC25_PEOPLE_BEFORE_FILM, DEC31_PEOPLE_BEFORE_FILM

    comes_after = "Describe the steps of the action. "
    assert DEC25_PEOPLE_BEFORE_FILM.count(comes_after) == 1
    assert DEC31_PEOPLE_BEFORE_FILM == DEC25_PEOPLE_BEFORE_FILM.replace(
        comes_after,
        f"{comes_after}When the plan has someone do a thing because of the change in this shot, "
        "write that action step by step so it fills the seconds, and give a second person or an "
        "animal in it something to do as well. What the eyes are on is inside the frame: a "
        "reflection in a mirror the camera faces, or the path ahead while the camera backs away "
        "along it, is a look at the lens. ",
    )


# Julian's go for all of it, Dec 31 2026: the product turned to a side no picture showed, and a
# clip where only the camera moves looks like a photo.
def test_before_filming_the_product_faces_one_way_and_the_person_looks_alive() -> None:
    from jobs import picture_rules

    assert (
        f"{picture_rules.DEC31_BEFORE_FILM_FACT} Say in the request which way the product faces "
        "and that it stays facing that way, unless an end picture shows it turned: a product the "
        "request says nothing about can turn by itself. When the clip ends on an end picture or a "
        "close frame, choose movement that has no end position, such as something swaying in a "
        "breeze, so nothing has to land."
    ) == picture_rules.BEFORE_FILM_FACT
    before = "(a breath, a shift of weight, a hand pushing hair back, reaching for the next thing)."
    assert picture_rules.DEC31_PEOPLE_BEFORE_FILM.count(before) == 1
    assert (
        picture_rules.DEC31_PEOPLE_BEFORE_FILM.replace(
            before, f"(a hand pushing hair back, reaching for the next thing). {ALIVE}"
        )
        == picture_rules.PEOPLE_BEFORE_FILM
    )


ALIVE = (
    "In every shot with a person something besides the camera visibly moves, because a camera "
    "move alone looks like a zoom into a photo. Hair, hands and wind in the clothes show on "
    "film; breathing and slowly drifting light do not. Beyond using the product, keep that "
    "movement off it, because the video model redraws a product that moves."
)


def _handed_over(idea_boxes: dict[str, str], shot_boxes: dict[str, str]) -> str:
    """What the plan step is told of a picked idea with these boxes on it and its only shot."""
    from agents.plan_card import _idea_detail

    idea = {
        "title": "Still hot",
        "kind": "Original",
        "seconds": 20,
        "built_on": "Hot coffee.",
        "opens": "She reaches for her cup.",
        "story_shape": "built",
        "why_it_matters": "Her coffee is cold again.",
        "proof": "Steam still rises at noon.",
        **idea_boxes,
        "shots": [{"shows": "She drinks.", "done_because": "She types on.", **shot_boxes}],
    }
    return _idea_detail(idea, whole_ad=True, special="")


# Julian asked to ship these words on Dec 26 2026 (spec #2125).
def test_a_picked_story_hands_over_what_is_missed_why_to_buy_and_what_each_shot_does() -> None:
    from agents.plan_card import STORY_SCENES_NOTE, STORY_SHOTS_NOTE

    assert STORY_SCENES_NOTE == (
        "Carry the story's start, its reason to buy and its end into the plan. The first scene "
        "shows "
        "what the person misses, and the product is not in its picture. In the scene that shows "
        "why "
        "to buy, the viewer sees the product do it; words on screen may name it and do not stand "
        "in "
        "for it. When that scene names one of the shop's own pictures of a screen or a page, show "
        "that picture itself, big enough to read, and never a drawn screen or page. The last scene "
        "is set where the change says the last shot happens. When the change says the product "
        "makes "
        "the light, or how the whole room or person looks, different between the start and the "
        "end, "
        "start the plan's place box with 'light per shot:' and give each scene its own light and "
        "look, so the start is drawn without what the product gives and the end is drawn changed "
        "by it. When it does not, the shots share one light."
    )
    assert STORY_SHOTS_NOTE == (
        "Carry these into the plan and the pictures. Each shot does for the ad what its line says "
        "it "
        "does. Where a shot names "
        "what someone does because of the change, write that action into the scene step by step, "
        "long enough to fill its seconds, and put whoever does it and the thing they do it with in "
        "its starting picture. When the story "
        "moves to another place, write each place into its own shot's picture request, with what "
        "makes it look different from the other one and the camera far enough back to see where we "
        "are."
    )
    assert _handed_over({}, {"does_for_story": "Shows her giving up on the cup."}) == (
        "“Still hot”, Original, 20 seconds; built on: Hot coffee. The whole ad: She reaches for "
        "her cup. Why it fits:  The story's shape: built. What this person misses without the "
        "product, which the ad starts on: Her coffee is cold again. The scene that shows why to "
        "buy it at this price: Steam still rises at noon. Shots the owner approved, in order: "
        "1. She drinks. (what it does for the story: Shows her giving up on the cup) (done "
        f"because of the change: She types on) {STORY_SCENES_NOTE} {STORY_SHOTS_NOTE}"
    )


# What a chat with an idea saved in spec #2121's form was sent (ADR 0026).
def test_a_picked_idea_saved_in_the_older_form_hands_over_the_words_it_did() -> None:
    from agents.plan_card import OLD_STORY_SHOTS_NOTE

    assert OLD_STORY_SHOTS_NOTE == (
        "Carry these into the plan and the pictures. Each shot keeps its part of the story and "
        "changes what its line says it changes. Where a shot names "
        "what someone does because of the change, write that action into the scene step by step, "
        "long enough to fill its seconds, and put whoever does it and the thing they do it with in "
        "its starting picture. When the story "
        "moves to another place, write each place into its own shot's picture request, with what "
        "makes it look different from the other one and the camera far enough back to see where we "
        "are."
    )
    told = _handed_over(
        {"swap": "A plain cup would let it go cold."},
        {"part": "the change", "different_at_end": "The coffee is hot."},
    )
    assert told == (
        "“Still hot”, Original, 20 seconds; built on: Hot coffee. The whole ad: She reaches for "
        "her cup. Why it fits:  The story's shape: built. Why it matters, in a shot of its own: "
        "Her coffee is cold again. The proof, in a shot of its own: Steam still rises at noon. "
        "Shots the owner approved, in order: 1. She drinks. (part: the change) (different when "
        "it ends: The coffee is hot) (done because of the change: She types on) "
        f"{OLD_STORY_SHOTS_NOTE}"
    )


# Julian approved bigger words on screen on Dec 25 2026 (spec #2125, change 9).
def test_the_words_room_notes_name_the_band_and_keep_the_ones_sent_before() -> None:
    from agents.plan_words import (
        DEC25_ROOM_CHECK,
        DEC25_ROOM_FOR_WORDS,
        ROOM_CHECK,
        ROOM_FOR_WORDS,
    )

    assert DEC25_ROOM_FOR_WORDS == (
        "The words are drawn over the finished footage and cannot move the product, so a shot "
        "framed with the product in the middle leaves them no clear place. When you draw each of "
        "these shots, place the product so an empty area is left for its line, and say where in "
        "the picture request. Keep that area out of the strips the apps cover: the top 15%, the "
        "bottom 20% and the right 10% of the frame."
    )
    assert DEC25_ROOM_CHECK == (
        'This scene carries the planned words "{line}". Check that the picture leaves an empty '
        "area for them, clear of the product and faces: a picture is cheaper to change now than "
        "after the clip is filmed. "
    )
    assert ROOM_FOR_WORDS == (
        "The words are drawn over the finished footage and cannot move the product, so a shot "
        "framed with the product in the middle leaves them no clear place. The words are shown "
        "large, up to two lines, so when you draw each of these shots, place the product and any "
        "face so a clear band about 15% of the frame's height and 80% of its width, centred "
        "across, is left for its line, and say where in the picture request. A plain part of the "
        "place fills it, such as wall, sky or floor. Keep the band out of the strips the apps "
        "cover: the top 15%, the bottom 20% and the right 10% of the frame."
    )
    assert ROOM_CHECK == (
        'This scene carries the planned words "{line}", shown large. Check that the picture '
        "leaves a clear band about 15% of the frame's height and 80% of its width, centred "
        "across, for them, clear of the product and faces and out of the strips the apps cover: "
        "a picture is cheaper to change now than after the clip is filmed. "
    )


def test_the_plan_box_says_the_line_is_large_and_how_much_room_it_needs() -> None:
    from agents.plan_tools import OneAgentReplannedScene

    box = OneAgentReplannedScene.model_fields["words_on_screen"].description
    assert box == (
        'The words shown on screen during this scene, or "none". The words page shows them over '
        "this scene, large, so write about 6 words, two lines at most; the owner's own words and "
        "a quoted review stay word for word. Decide each scene's line by the on-screen words "
        "advice in this tool's description. Blank on a kept scene keeps what it said. "
        "The words are drawn over the finished footage and cannot move the product, so a shot "
        "that carries words needs an empty area for them in its picture. That area is a clear "
        "band about 15% of the frame's height, off the product and faces, so plan the shot "
        "with it."
    )


def test_the_word_sizes_and_the_order_for_no_room_match_the_agreed_words() -> None:
    from agents.plan_words import WORD_SIZES

    assert WORD_SIZES == (
        "Size the words to be read on a phone, as CSS font-size on the 1080 by 1920 frame: the "
        "opening line about 96 px, every other full line about 80 px, a small label (a time, a "
        "place) about 64 px, and nothing under 60 px. A centred line holds about 17 letters at "
        "96 px, 20 at 80 px and 25 at 64 px. When a line has no room at its size, try these in "
        "order: break it onto two lines; move it to another clear spot or another moment of the "
        "same shot; say it in fewer words; put it on the next shot, though it was planned for this "
        "one; and only last make it smaller, never under 60 px. The owner's own lines and a quoted "
        "review keep every word, so they wrap, move or go smaller instead. A line never covers a "
        "face or the product to make room. "
    )


# The words the 5 judged clothes ads were cut with, Dec 29 2026, with the longer shots Julian
# asked for on Dec 30 (spec #2160).
def test_the_clothes_ads_cutting_notes_match_the_tested_words() -> None:
    from agents.beat_note import BEATS_NOTE, NO_BEAT_NOTE

    assert BEATS_NOTE == (
        "Cutting the clothes ad. The beats of this ad's music, in seconds from the start of the "
        "ad: {beats}. That is about {tempo} beats a minute.\n"
        "Give every shot a cut window with set_cut_windows, so that every cut between two "
        "shots, and the start of the end card, lands on one of these beats. A shot's length is "
        "the time from the beat it starts on (the first shot starts at 0) to the beat it ends "
        "on. You choose the beats, and you count a shot's length in seconds, not in beats: a "
        "look plays 2 to 3 seconds and a close shot or a proof 1.5 to 2, each from one beat to a "
        "later beat. No shot plays under 1.5 seconds, a few hundredths less to land on its beat "
        "aside: an ad of shorter shots feels rushed. A line on screen shows while its own shot "
        "plays, so the shot that carries a line plays long enough for a viewer to read the "
        "line. That takes the place of the general advice of 2 clean seconds a shot and 1.5 for "
        "the opening. Inside each clip, choose the stretch where the piece looks best and the "
        "movement is clearest, and leave out a first or last moment that looks stiff or wrong.\n"
        "The app never moves a cut. Its answer says how far each cut is from the nearest beat, "
        "so you can adjust and call it again. In this ad a cut may trim the key moment: the app "
        "says so and keeps your cut."
    )
    assert NO_BEAT_NOTE == (
        "The app found no steady beat in this track. You can make a new track with a clearer "
        "beat, or cut by eye."
    )


# Julian judged the try-on on 3 paid ads and gave one fix, Dec 26 2026 (spec #2148): the person
# wears the clothes in every scene, and no scene is the shop's own photo. The first note also
# closes saved page answers, so it stays recognizable on replay.
def test_the_three_try_on_notes_match_the_words_julian_judged() -> None:
    from jobs.picture_rules import BEFORE_IDEAS, OLD_CLOTHES_BEFORE_IDEAS
    from jobs.try_on_notes import (
        TRY_ON_BEFORE_IDEAS,
        TRY_ON_PICK_PICTURES_NOTE,
        TRY_ON_PLAN_NOTE,
    )

    assert OLD_CLOTHES_BEFORE_IDEAS == f"{BEFORE_IDEAS}\n{TRY_ON_BEFORE_IDEAS}"
    assert TRY_ON_BEFORE_IDEAS == (
        "This product is clothes a person wears, so idea 1 on the card is a try-on, and it is "
        "your pick. A try-on is one person in one ordinary room, already dressed in the clothes, "
        "checking how they fit. It is a fit check at a mirror that stands where the camera is: "
        "they look at the clothes and move in them for themselves, and never show them to a "
        "viewer. No mirror is seen, nobody talks, and music plays. It sells the piece one special "
        "thing at a time: the viewer sees each one up close, sees it work, and reads what they "
        "get from it.\n"
        "First find what is special about this piece, before you write a shot. Read the page's "
        "words and look at its photos: the photos show things the words leave out, such as the "
        "cut, a trim, the stitching or how a collar sits. For each one, note where you found it. "
        "How a part looks may come from a photo. A claim (a fabric, stretch, a number, what it "
        "does) comes only from the page's words. Keep the 3 or 4 that make a buyer want this "
        "piece over another like it, and only those a shop photo shows.\n"
        "Its 5 or 6 scenes, 2 to 3 seconds each, about 14 seconds in all, 17 to 18 with the end "
        "card. The same person wears the clothes in every one of them, in the same room, and "
        "every scene is a new picture drawn with the clothes on that person:\n"
        "1. Full length, already moving in the clothes, which are on from the first frame. Its "
        "line on screen is the hook: what the buyer gets from this piece.\n"
        "2. Then 3 or 4 close scenes, one for each special thing. The camera is close on that "
        "part and it fills the frame. The person's hands prove it with one small action that gets "
        "done within the scene. For an invented rain jacket: a hand slides into the hidden inside "
        "pocket, a thumb goes through the loop at the cuff, fingers run along the taped seam. The "
        "hands never pull or stretch the fabric, because the video model redraws fabric that is "
        "pulled. A print, lace or a logo is shown the same way, worn: the camera moves in close "
        "on it, the fabric stays still, and at most fingers run lightly along it. The shop's "
        "photo of that part is what its picture is drawn from.\n"
        "3. Last, full length: they walk toward the camera and stop.\n"
        "Every line on screen sells. It takes a fact from the page and says what the buyer gets "
        "from it, in a few words, with claims, numbers and materials in the shop's own wording. "
        "It never names what the picture already shows. For the invented jacket, 'Thumb loops at "
        "the cuff' is a label; 'Thumb loops keep your sleeves down' sells. The first scene and "
        "each close scene have a line. When the page has reviews, one line in the ad is a real "
        "review, or a part of one, word for word; it fits well on the last scene.\n"
        "A try-on has no story, so the story order, the two pictures test, what the person misses "
        "and the change do not apply to it. In its boxes: write 'Try-on' in kind and 'product "
        "shots' in story_shape. In why_it_matters, list the special things you kept, and for each "
        "one where you found it (the page's words or which photo) and what the buyer gets from "
        "it. In proof, say for each one how its scene shows it on the person: the action, or the "
        "camera moving in. Write 'product shots, no story' in buyer_moment, belief, change, "
        "sentence and two_pictures_test, and tell the scenes in story. Its title starts with "
        "'Try-on'.\n"
        "The other two ideas are chosen as said above, with the try-on in the place of one story. "
        "When the shop owner asked for something else, such as product shots only or no people, "
        "their words decide."
    )
    assert TRY_ON_PICK_PICTURES_NOTE == (
        "Now give each shot of the picked idea its picture, without rewriting the idea around the "
        "pictures. In this ad every shot, the close ones too, is made the fifth way above: a new "
        "picture drawn with draw_product_shots, showing the ad's own person wearing the clothes "
        "in the ad's own room. The shop's photo that best shows the part the shot is about goes "
        "in photo_this_way: the drawing starts from it and is checked against it, and the photo "
        "itself is not the shot. This holds also when that photo shows the clothes flat, on a "
        "stand or on another person: draw them worn by the ad's person. In every scene the "
        "clothes fill the frame: full length means the person in the clothes takes up the height "
        "of the frame, and close means the part does."
    )
    assert TRY_ON_PLAN_NOTE == (
        "Planning the try-on. It is a fit check, as if the mirror stood where the camera is: the "
        "person is seeing how the clothes sit, not showing them to a viewer. One person and one "
        "ordinary room with light from a window, the same in every scene, and the person wears "
        "the clothes in every scene. The first scene and the last show the clothes full length, "
        "with the person as tall as the frame allows. In each close scene the camera is close on "
        "its one special part, the part fills the frame, and the hands do that scene's one small "
        "action, started and finished within its seconds. When eyes are in view, they are on the "
        "clothes. The video model redraws fabric that is pulled hard, so the hands slide, smooth "
        "and trace, and do not tug or stretch. In a close scene of a print, lace or a logo, the "
        "camera moves in on it while it is worn, the fabric stays still, and at most fingers run "
        "lightly along it. When the clothes carry a print, the viewer reads it in its close "
        "scene; in the other scenes it stays flat and toward the camera. Keep the idea's lines on "
        "screen, each on the scene it was written for, and a review line word for word."
    )


# Julian judged the clothes ad's words on 5 real ads beside their try-ons, Dec 29 2026 (spec
# #2160): the new way won on at least 4 of the 5 products. The longer shots are his of Dec 30,
# the close shot with the body in place his of Dec 31.
def test_the_clothes_ad_notes_match_the_words_julian_judged() -> None:
    from agents.plan_card import A_CLOTHES_AD
    from agents.plan_tools import CLOTHES_AD_ADVICE
    from jobs.clothes_ad_notes import (
        CLOTHES_AD_BEFORE_IDEAS,
        CLOTHES_AD_PICK_PICTURES_NOTE,
        CLOTHES_AD_PLAN_NOTE,
    )
    from jobs.picture_rules import BEFORE_IDEAS, CLOTHES_BEFORE_IDEAS

    assert CLOTHES_BEFORE_IDEAS == f"{BEFORE_IDEAS}\n{CLOTHES_AD_BEFORE_IDEAS}"
    assert CLOTHES_AD_BEFORE_IDEAS == (
        "This product is clothes a person wears, so idea 1 on the card is the clothes ad, and "
        "it is your pick. The goal of the clothes ad is to show how beautiful the piece is on a "
        "person, so that the viewer wants it. Test every shot and every line against that: does "
        "it make someone want this piece? What does not is left out. The ad shows one person "
        "wearing the piece where it belongs and looks its best. The piece is on from the first "
        "frame and in every shot. Nobody talks. Music with a clear beat plays, and the ad is "
        "many short shots cut on that beat. A thin story may carry it, such as leaving the "
        "house to go out, and it stays thin: it only gives the person a reason to move and the "
        "ad a reason to change places.\n"
        "First find what is special about this piece, before you write a shot. Read the page's "
        "words and look at its photos: the photos show things the words leave out, such as the "
        "cut, a trim, the stitching or how a collar sits. For each one, note where you found "
        "it. How a part looks may come from a photo. A claim (a fabric, stretch, a number, what "
        "it does) comes only from the page's words. Then sort each one by how a picture can "
        "show it:\n"
        "- The eye can see it up close with no line to explain it (a trim, a print, hardware, a "
        "seam, the cut): it gets a close shot, and only if a shop photo shows it.\n"
        "- A movement of the body proves it (stretch, room to move, how it hangs, swings or "
        "keeps its shape): it gets a proof shot, the movement done for real in the place. For "
        "invented stretch trousers: a deep crouch to tie a shoe.\n"
        "- Neither shows it (how it is made, how long it lasts, a practical detail the eye "
        "cannot check): it gets no shot. A hand on plain cloth under a claim proves nothing.\n"
        "Keep the ones that make a buyer want to wear this piece. A practical detail that does "
        "not make it look better to wear can stay out of the ad. A plain piece has little for a "
        "close shot: it gets more shots of the whole look moving and more proof shots, and one "
        "close shot or none.\n"
        "Where it is: you choose. Pick the place or places where this piece belongs and looks "
        "its best: what the page says it is for, and a background whose colours and light set "
        "the piece off. The place can change during the ad when that shows the piece better, "
        "and one place is fine when it does not.\n"
        "Its shots: 6 or 7, a look on screen for 2 to 3 seconds and a close shot or a proof for "
        "1.5 to 2, about 14 seconds in all, 17 to 18 with the end card. No shot plays under 1.5 "
        "seconds: a viewer needs that long to take a shot in, and an ad of shorter shots feels "
        "rushed. The same person "
        "wears the same clothes in every one, and every shot is a new picture drawn with the "
        "clothes on that person in that shot's place. Each shot is one of three kinds:\n"
        "- A look: the whole piece on the person as they move through the place, full length or "
        "from the knees up. The first shot is a look and the last is a look.\n"
        "- A close shot of one thing the eye can see, worn by the person, who stands there. The "
        "camera is close and the part fills the frame. The body under it keeps the part toward "
        "the camera and stays in place, because the video model makes up any side the picture "
        "does not show and redraws fabric when the body under it moves. What moves is what the "
        "frame shows: the fabric in a breeze, something behind, the camera pushing in. A part a "
        "hand uses is used once, such as a hand sliding into the hidden pocket. Hands never "
        "pull or "
        "stretch the fabric, because the video model redraws fabric that is pulled. The shop's "
        "photo of that part is what its picture is drawn from.\n"
        "- A proof: the one body movement that shows a claim, seen wide enough to read.\n"
        "Each shot also says two things, and the plan has a box for each. Its distance: wide "
        "shows the piece on the person in the place, close fills the frame with the piece, and "
        "detail fills the frame with one part of it. Whether it ends on an end picture: yes only "
        "when the person stays in place (a camera move, or movement with no end position, such as "
        "fabric in a breeze); no for walking, stairs, a turn or a whole-body action.\n"
        "Every shot earns its place: the viewer sees something in it that no other shot shows. "
        "Two shots never show the same thing from the same distance. Open on the strongest "
        "look, mix the kinds, and end on the piece seen whole.\n"
        "Each look and each proof is one simple movement that is already under way in its first "
        "frame and still going in its last: walking, taking the stairs, pushing a door open, "
        "swinging a "
        "leg over a bike. Nothing has to start or finish inside a shot, because the edit keeps "
        "the best 1.5 to 3 seconds of each clip. The person is alive in it: head up, eyes on where "
        "they are going or on what they are doing, never down at the clothes or the floor. "
        "Nobody turns within a shot: the video model invents any side that the starting picture "
        "does not show, so the camera sees only a side a shop photo shows.\n"
        "Lines on screen: one or two in the whole ad, and the end card. A line goes only on the "
        "shot whose picture proves it while it is read, such as '4-way stretch' over the "
        "crouch. It is a fact from the page in a few words, with claims, numbers and materials "
        "in the shop's own wording. It never names what the picture already shows, and most "
        "shots have none. When the page has reviews, one of the lines may be a real review, or "
        "a part of one, word for word, on the last shot.\n"
        "The clothes ad has at most a thin story, so the advice above about the want, the story "
        "order, the two pictures test, what the person misses and the change do not apply to "
        "it. In its boxes: write 'Clothes ad' in kind and 'product shots' in story_shape. In "
        "why_it_matters, list the special things you found, and for each one where you found it "
        "(the page's words or which photo) and which it got: a close shot, a proof shot, a "
        "line, or nothing. In proof, say for each shot its kind, its place, its distance, "
        "whether it ends on an end picture, what it shows that no other shot shows, "
        "and why it makes someone want the piece. Write 'product shots, "
        "thin story' in buyer_moment, belief, change, sentence and two_pictures_test, and tell "
        "the shots in story, in order, with each one's place.\n"
        "The other two ideas are chosen as said above, with the clothes ad in the place of one "
        "story. When the shop owner asked for something else, such as product shots only or no "
        "people, their words decide."
    )
    assert A_CLOTHES_AD == "This idea is the clothes ad: short shots, not a story."
    assert CLOTHES_AD_PICK_PICTURES_NOTE == (
        "Now give each shot of the picked idea its picture, without rewriting the idea around the "
        "pictures. In this ad every shot, the close ones too, is made the fifth way above: a new "
        "picture drawn with draw_product_shots, showing the ad's own person wearing the clothes in "
        "that shot's place. The shop's photo that best shows the part the shot is about goes in "
        "photo_this_way: the drawing starts from it and is checked against it, and the photo "
        "itself is not the shot. This holds also when that photo shows the clothes flat, on a "
        "stand or on another person: draw them worn by the ad's person. In every scene the clothes "
        "fill the frame: full length means the person in the clothes takes up the height of the "
        "frame, and close means the part does."
    )
    assert CLOTHES_AD_PLAN_NOTE == (
        "Planning the clothes ad. One person, the same in every shot, wearing the clothes in every "
        "shot, in the idea's place or places. Describe each place once and use the same words for "
        "every shot in it, so the pictures of one place match. Plan each look at 2.5 "
        "seconds and each close shot or proof at 1.5 to 2: the video model's shortest clip is 3 "
        "seconds, and at the edit you keep 2 to 3 seconds of a look's clip and 1.5 to 2 of a "
        "close shot's or a proof's, and cut on the beat. So the action of a look or a proof is one "
        "simple movement already under way in the first frame and still going at the end, with "
        "nothing "
        "that has to start or finish. In a look, the person is as tall as the frame allows and "
        "moves through the place. In a proof, the body does the one movement that shows the claim, "
        "seen wide enough to read. In a close shot, the camera is close on the one part and the "
        "part fills the frame. The person stands there and is not in the middle of an action: the "
        "body under the part faces the camera and stays in place. The video model makes up any "
        "side the picture does not show, redraws fabric when the body under it moves, and finishes "
        "a movement it finds half done, "
        "such as a foot already off the ground, as a step or a turn. What moves is what the "
        "frame shows: the fabric in a breeze, something behind, the "
        "camera pushing in. For a close shot this takes the place of the advice to give a person "
        "something they are in the middle of doing. The detail holds best when the clip ends on a "
        "closer crop of its own starting picture: preview it with show_close_frame and film a push "
        "in. The cost is that the last half second goes nearly still and someone crossing behind "
        "may never come out the other side. In every shot that shows the face, the person's head "
        "is up and their eyes are on where they are going or on what they are doing, off to one "
        "side of the camera, never on the clothes or the floor. Nobody turns within a shot. When "
        "the clothes carry a print, the viewer reads it in its close shot; in the other shots it "
        "stays flat and toward the camera.\n"
        "Two boxes in every scene, each filled for every shot: distance, where wide shows the "
        "piece on the person in the place, close fills the frame with the piece, and detail fills "
        "the frame with one part of it; and ends_on_end_picture, yes only when the person stays in "
        "place (a camera move, or movement with no end position, such as fabric in a breeze); no "
        "for walking, stairs, a turn or a whole-body action.\n"
        "Lines: keep the idea's one or two lines, each on the shot that proves it, and a review "
        "line word for word. Every other shot stays clean. In this ad that takes the place of the "
        "general advice about a line on the first shot and about 3 to 5 lines an ad.\n"
        "Key moment: name the strongest look as the plan's key moment.\n"
        "Music: write the music box for a track with a clear, steady beat a viewer could tap along "
        "to, heard from the first second. Name the style that fits the piece and where it is worn, "
        "a tempo between about 100 and 125 beats a minute, drums or percussion that mark every "
        "beat, no slow opening and no change of tempo. In this ad that takes the place of the "
        "music box's advice to say what changes at which second and to lift on the key moment: the "
        "beat stays even from start to end. When the track is made, the app finds its beats and "
        "gives you their times before you choose the cuts."
    )
    assert CLOTHES_AD_ADVICE == "\n\n" + (
        "This plan is the clothes ad, so two facts about the picture model matter for it. It draws "
        "each starting picture on its own, so the same clothes can come out longer or shorter from "
        "shot to shot: read in the shop's photos where the clothes end on the body (the hem, the "
        "sleeves, the legs), and say it in the same words in every picture request that shows them "
        "worn, such as 'the hem ends at mid-thigh, the sleeves end at the wrist'. And it draws the "
        "rest of the person afresh too, so across places the hair, the shoes and whatever else "
        "they wear with the piece can change: describe those once, in plain words, and repeat the "
        "same words in every picture request. In each request say what the person is in the middle "
        "of doing and where they are heading, with the head up and the eyes on that, off to one "
        "side of the camera. A close shot of a detail is the exception, also to the advice on "
        "drawing a person in the middle of an action: say that the person stands there, both feet "
        "flat on the ground when they show, with the body under the detail facing the camera. "
        "There "
        "a still body facing front is what the shot needs. The video model finishes what a "
        "picture starts, so one drawn in the middle of a step turns "
        "the detail away."
    )


# The general people notes with one passage changed, because the clothes ad's edit keeps only a
# part of each clip (spec #2160).
def test_the_clothes_ad_changes_one_passage_of_each_people_note() -> None:
    from jobs.picture_rules import (
        BEFORE_FILM_FACT,
        CLOTHES_AD_ACTION,
        CLOTHES_AD_PEOPLE_BEFORE_FILM,
        CLOTHES_AD_PEOPLE_BEFORE_PLAN,
        CLOTHES_AD_PEOPLE_FILM_FACT,
        PEOPLE_BEFORE_FILM,
        PEOPLE_BEFORE_PLAN,
    )

    assert CLOTHES_AD_ACTION == (
        "Each action is one real movement that is going on through the whole shot (walking, "
        "climbing, reaching, riding): a shot written as noticing, hesitating, checking or not "
        "managing films as mime."
    )
    general_action = (
        "Each action is something that gets done within the shot's seconds: a shot written as "
        "noticing, hesitating, checking or not managing films as mime."
    )
    assert PEOPLE_BEFORE_PLAN.count(general_action) == 1
    assert CLOTHES_AD_PEOPLE_BEFORE_PLAN == PEOPLE_BEFORE_PLAN.replace(
        general_action, CLOTHES_AD_ACTION
    )
    general_seconds = (
        "Fill the clip's seconds with small real movements in time order (a hand pushing hair "
        "back, reaching for the next thing)."
    )
    assert PEOPLE_BEFORE_FILM.count(general_seconds) == 1
    assert CLOTHES_AD_PEOPLE_BEFORE_FILM == PEOPLE_BEFORE_FILM.replace(
        general_seconds,
        "In this ad the edit keeps only the best 1.5 to 3 seconds of the clip, so write one simple "
        "movement that is going from the first frame to the last at an even pace, with no start, "
        "no stop and no second action. The head stays up and the eyes stay on where the person is "
        "heading.",
    ).replace(
        "Beyond using the product, keep that movement off it, because the video model redraws a "
        "product that moves.",
        "Wind may move the clothes.",
    )
    assert CLOTHES_AD_PEOPLE_FILM_FACT == f"{BEFORE_FILM_FACT}\n{CLOTHES_AD_PEOPLE_BEFORE_FILM}"


# Julian's go, Dec 31 2026 (spec #2194): told before every shot, this froze a walking person in the
# middle of a step, and the sentence about the feet came from a test on trousers.
def test_the_stay_in_place_advice_is_its_own_text() -> None:
    from jobs.picture_rules import CLOTHES_AD_STAY_IN_PLACE

    assert CLOTHES_AD_STAY_IN_PLACE == (
        "This shot is filmed with the person staying in place, which takes the place of the "
        "advice above to keep an action going: the person is at rest, and the part of the body "
        "the detail is on keeps facing the camera and stays in place. The video model redraws "
        "fabric when the body under it moves, and finishes a movement it finds half done. The "
        "request says which way the person faces, and that the part of the body the detail is on "
        "faces the camera and stays in place the whole time. Then it says what moves, none of it "
        "with an end position: the fabric in a steady breeze from the first frame to the last, "
        "something behind out of focus. The camera pushes in slowly, and the clip ends on a "
        "closer end picture: a close frame previewed with show_close_frame holds the detail best. "
        "The cost is that the last half second goes nearly still."
    )


# Until Dec 30 2026 the clothes ad had about 8 shots, some of 1 second. An ad from an idea saved
# before then keeps every word its chat was given (ADR 0026).
def test_an_older_clothes_ad_keeps_every_word_it_was_given() -> None:
    from hashlib import sha256

    from agents.beat_note import DEC29_BEATS_NOTE
    from jobs import clothes_ad_notes, picture_rules

    # A changed hash means an edit to a current text reached its older copy: write that copy out
    # in full as it was, and leave the hash here.
    sent = {
        picture_rules.DEC29_CLOTHES_BEFORE_IDEAS: "9c8d8e132957858c",
        clothes_ad_notes.DEC29_CLOTHES_AD_PLAN_NOTE: "ff2e98120bd7ec45",
        picture_rules.DEC29_CLOTHES_AD_PEOPLE_FILM_FACT: "2c66cf56e66a2385",
        picture_rules.DEC29_CLOTHES_AD_PEOPLE_BEFORE_FILM: "e109ad7bf8aeb469",
        DEC29_BEATS_NOTE: "871c0e96b27521a1",
        # Sent until each shot said its distance and whether it ends on an end picture.
        picture_rules.JAN1_CLOTHES_BEFORE_IDEAS: "107af88fed8b1700",
        # Sent until only a shot that ends on an end picture was told to stay in place.
        picture_rules.JAN1_CLOTHES_AD_PEOPLE_FILM_FACT: "5e1670cc18a161cc",
        picture_rules.JAN1_CLOTHES_AD_PEOPLE_BEFORE_FILM: "101d5fc8921e9456",
        # Sent until the close shot kept the body in place.
        picture_rules.DEC31_CLOTHES_BEFORE_IDEAS: "708c31bec654be0d",
        picture_rules.DEC31_PEOPLE_FILM_FACT: "4ad655cd4c9ff24e",
        picture_rules.DEC31_PEOPLE_BEFORE_FILM: "c79b8cdb11d2f043",
        picture_rules.DEC31_CLOTHES_AD_PEOPLE_FILM_FACT: "4c36e3ff36445d19",
        picture_rules.DEC31_CLOTHES_AD_PEOPLE_BEFORE_FILM: "8d7b6b68c870e90e",
    }
    for words, was in sent.items():
        assert sha256(words.encode()).hexdigest()[:16] == was, words[:80]


# Julian approved a key moment that does not block a short cut in the clothes ad, and its first
# look without the length check, Dec 29 2026 (spec #2160).
def test_the_clothes_ads_cuts_are_told_in_the_words_julian_approved() -> None:
    from agents.producer_versions import CHECK_FRAMES, CHECK_FRAMES_AND_LENGTH
    from jobs.key_moment import trim_fact

    assert trim_fact(3, (1, 2.5), (0.2, 1.4)) == (
        "Scene 3's key moment is at clip seconds 1 to 2.5, and this window plays 0.4 seconds "
        "of it. The window is kept."
    )
    assert CHECK_FRAMES == "Check for black or frozen frames."
    assert CHECK_FRAMES_AND_LENGTH == (
        "Check for black or frozen frames and a length more than half a second off the target."
    )
