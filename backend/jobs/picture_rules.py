"""Facts about people and product references shared by the picture and video forms."""

import re

from .clothes_ad_notes import (
    CLOTHES_AD_BEFORE_IDEAS,
    DEC29_CLOTHES_AD_BEFORE_IDEAS,
    DEC31_CLOTHES_AD_BEFORE_IDEAS,
    JAN1_CLOTHES_AD_BEFORE_IDEAS,
    with_one_change,
)
from .try_on_notes import TRY_ON_BEFORE_IDEAS

UNSEEN_STATE_FACT = (
    "The picture model and the video model know this product only from the pictures they are "
    "given. A part or state of the product that none of those pictures shows is invented by "
    "the model, and describing it in words does not make it right. Two invented examples: a "
    "jar shown with its lid off when no photo shows the jar open, and a watch turned over when "
    "no photo shows its back. The product as the photos show it can go into any new situation, "
    "such as in a hand, on a table or worn."
)
# Keep both previously shipped closings for saved chats.
OLD_BEFORE_IDEAS = (
    f"Before you write the ideas. {UNSEEN_STATE_FACT} The pictures are the photos in the "
    "library above and any the owner sends. So build each idea on shots those photos can show."
)
# The people paragraph sent before the ideas until Dec 24 2026. Saved chats keep the words they
# were sent, so every older note below is built from it.
_PEOPLE_BEFORE_IDEAS_DEC24 = (
    "People in the ideas. The picture and video models make a person who has nothing to do "
    "face the camera, hold the product up and smile, and viewers read that as AI at once. A "
    "person busy with something of their own, for a reason, looks at what they are doing. So "
    "when an idea has people, build it around what they are in the middle of doing (packing "
    "for a trip, laying a table, coming in from a run), with the product as part of it. An "
    "idea whose shots need someone to show the product or react to it leaves the models "
    "nothing to film but a pose. When the shop owner asks for a person talking to the camera "
    "or showing the product to it, their words decide."
)
# Sent on main from Dec 25 2026 until spec #2121. Kept for saved chats.
_PEOPLE_BEFORE_IDEAS_DEC25 = (
    "People in the ideas. The picture and video models make a person who has nothing to do "
    "face the camera, hold the product up and smile, and viewers read that as AI at once. A "
    "person busy with something of their own, for a reason, looks at what they are doing. So "
    "when an idea has people, build it around what they are in the middle of doing (packing "
    "for a trip, laying a table, coming in from a run), with the product as part of it. An "
    "idea whose shots need someone to show the product or react to it leaves the models "
    "nothing to film but a pose. A person on camera can do things. They cannot show a thought. "
    "A shot whose point is what someone notices, wants, is unsure of or cannot manage leaves "
    "the models nothing to film but mime: a stop, a look around, a finger tracing the thing. So "
    "show a problem as something that happens, done inside the shot: the awkward way they get by "
    "without the product, carried through (a door nudged shut with a foot because both arms "
    "hold the laundry), or the thing going wrong. Put the problem in the objects, in the same "
    "frame as the person, so the viewer works it out from the picture, and let the line on "
    "screen name it. When the shop owner asks for a person talking to the camera "
    "or showing the product to it, their words decide."
)
PEOPLE_BEFORE_IDEAS = (
    "People in the ideas. The picture and video models make a person who has nothing to do "
    "face the camera, hold the product up and smile, and viewers read that as AI at once. A "
    "person busy with something of their own, for a reason, looks at what they are doing. So "
    "when an idea has people, build it around what they are in the middle of doing (packing "
    "for a trip, laying a table, coming in from a run), with the product as part of it. An "
    "idea whose shots need someone to show the product or react to it leaves the models "
    "nothing to film but a pose. When things change, and in the last shot, someone does "
    "the next real thing the change makes possible, and the feeling shows through that action. "
    "A second person or an animal there acts too, and never only watches. A person on camera can "
    "do things. They cannot show a thought. "
    "A shot whose point is what someone notices, wants, is unsure of or cannot manage leaves "
    "the models nothing to film but mime: a stop, a look around, a finger tracing the thing. So "
    "show a problem as something that happens, done inside the shot: the awkward way they get by "
    "without the product, carried through (a door nudged shut with a foot because both arms "
    "hold the laundry), or the thing going wrong. Put the problem in the objects, in the same "
    "frame as the person, so the viewer works it out from the picture, and let the line on "
    "screen name it. When the shop owner asks for a person talking to the camera "
    "or showing the product to it, their words decide."
)
MAIN_BEFORE_IDEAS = f"{OLD_BEFORE_IDEAS}\n{_PEOPLE_BEFORE_IDEAS_DEC24}"
PEOPLE_BEFORE_PLAN = (
    "People in the plan. For each shot that shows a person who is not talking to the camera, "
    "write what they are in the middle of doing and why, and what their eyes are on (their "
    "hands, the thing they work on, someone else in the scene, something off frame). Each action "
    "is something that gets done within the shot's seconds: a shot written as noticing, "
    "hesitating, checking or not managing films as mime. Where the story "
    "changes, and in its last shot, the task is the next real thing the change makes possible, "
    "done with the eyes on it. A second person or an animal in those shots does something too. A "
    "person "
    "given a task looks at the task; a person given only a feeling, or only the product, looks "
    "at the lens. The camera shows the product, the person does not. Three ways keep the "
    "product in view without anyone showing it: an action that uses the product the way it is "
    "used, which puts it in view by itself (fastening it, pouring from it, zipping it shut); "
    "one planned close shot of the product in use, filmed from close and not looked at by the "
    "person; a slow camera move toward the product "
    "while the person carries on. A shot of someone watching, waiting or admiring has no "
    "movement in it and films as a still pose, so give them something visible to do."
)
# At the go of a clothes ad, whose shots are cut out of the middle of a movement.
CLOTHES_AD_ACTION = (
    "Each action is one real movement that is going on through the whole shot (walking, "
    "climbing, reaching, riding): a shot written as noticing, hesitating, checking or not "
    "managing films as mime."
)
CLOTHES_AD_PEOPLE_BEFORE_PLAN = with_one_change(
    PEOPLE_BEFORE_PLAN,
    "Each action is something that gets done within the shot's seconds: a shot written as "
    "noticing, hesitating, checking or not managing films as mime.",
    CLOTHES_AD_ACTION,
)

PASTE_FITS = (
    "It fits a product seen whole and on its own, from the same side as the photo shows it, "
    "with nothing in front of it (a pendant on a neck, a bottle on a table). It does not fit "
    "a product that is used, bent, worn as cloth or held in a closed hand: the photo does not "
    "hold that pose, so the model draws it."
)

ONE_PHOTO_FACT = (
    "The picture model copies the product from the one photo it is given and mixes photos "
    "when given several, so every product shot it draws is drawn from ONE real photo, "
    "and only that product photo is sent. It can change the person, the pose, the place and "
    "the distance, but it draws only what that photo shows of the product: a side the photo "
    "does not show gets made up. A graphic with printed words gets its words copied."
)
ONE_PHOTO_PLAN_FACT = (
    f"{ONE_PHOTO_FACT} So plan each product shot around one real picture's side: the shot's "
    "camera sees the product from a side a picture above shows (its Side), and that picture's "
    "number goes in the shot's photo_this_way. What the person in that picture does, who they "
    "are and where they are does not matter: the picture model changes those. The product's "
    "own shape is copied as photographed (bent, folded, opened), so pick a picture where its "
    "shape is what the shot needs. Among the pictures that show that side, pick the one that "
    "shows the most of what the shot's camera will see, with the product largest and sharpest "
    "in it. When no picture shows the side a shot needs, turning the camera or changing the "
    "action to a side a picture shows keeps the product right."
)
REAL_PICTURE_ORDER = (
    "The picture model copies what a picture shows and guesses what no picture shows. A real "
    "picture (a shop photo, a photo the owner sent, a frame of a video on the shop's page, a "
    "photo cut out of a page graphic) shows the shop's exact product. So from most exact to "
    "least, a shot that shows the product can be made six ways. 1: a real picture kept as "
    "the shot (use_shop_photo with crop or extend): the product is the shop's own pixels. 2: "
    "the scene drawn around a real picture (use_shop_photo with method draw_around): the "
    "picture model gets the picture inside the frame and draws only the rest, so the "
    "product, the hand or body it sits on and its size stay as photographed. 3: way 2 with "
    "only the product's colour changed, when the ad's colour is another one: code asks for "
    "that one change. 4: the real product pasted into a drawn scene (use_shop_photo with "
    "real_product_in_scene): the picture model draws the scene, then code pastes the photo's "
    "own pixels of the product over the model's copy, so the product's shape and details "
    f"are the photo's. {PASTE_FITS} 5: a new picture drawn starting from the real picture "
    "that shows the product this way (photo_this_way with draw_product_shots): the model "
    "redraws the product from a picture that shows it. 6: a shot no real picture shows: "
    "the model guesses the product. Plan each shot from the top of this list down. You choose."
)
MORE_EXACT_WAYS = (
    "The more exact ways, from most exact: keep a real picture that shows the product the "
    "way this shot needs it (use_shop_photo with crop or extend), draw the scene around it "
    "(method draw_around), paste the real product into a drawn scene (real_product_in_scene) "
    "when the product is seen whole and on its own as a photo shows it, then start a new "
    "drawing from a photo that shows the product this way."
)
_OLD_FIRST_FLAG_FACT = (
    "The check failed this picture on the product. Drawing or editing the same way again "
    "mostly gives the same fault, so the next try for this shot goes by a more exact way when "
    f"the shot has one, not another edit of this drawing. {MORE_EXACT_WAYS}"
)
_OLD_PART_FIX_ORDER = (
    "When the product is in the wrong place or used the wrong way, fix that first by drawing "
    "the shot again by a more exact way. When a drawn product is in the right place and used "
    "the right way but a part looks wrong, use fix_product_part: the picture model copies "
    "that part from one real photo and keeps everything else."
)
_OLD_FIRST_FLAG_WITH_PART_FIX = f"{_OLD_FIRST_FLAG_FACT} {_OLD_PART_FIX_ORDER}"
PART_FIX_ORDER = (
    "When the product is in the wrong place or used the wrong way, fix that first by drawing "
    "the shot again by a more exact way. If the place and use are right and a part looks wrong "
    "in a drawn product that is not tiny, use fix_product_part. It copies that part from one "
    "real photo and keeps everything else. A tiny product keeps its own automatic redraw."
)
FIRST_FLAG_FACT = (
    "The check failed this picture on the product. Drawing or editing the same way again "
    f"mostly gives the same fault. {PART_FIX_ORDER} {MORE_EXACT_WAYS}"
)
PART_STILL_FLAGGED = (
    "The check still failed the repaired picture on the product. Repeating the same fix mostly "
    "repeats the fault. Change the shot in edit_scene to show a photographed view, show the "
    "product smaller or for less time, or tell the moment without it. To film the best picture "
    "so far when proof is required, give check_wrong_proof on film naming the library photo "
    "that proves the check wrong, and why."
)
_ONE_SHOOT_FACT_DEC19 = (
    "Real pictures from one shoot (the same person, clothes, pose and place) look like one "
    "picture to a viewer, so two shots that start from them read as the same picture shown "
    "twice. So give each product shot its own look: a real picture that shows another view, "
    "or a wider scene drawn around the same picture (draw_around)."
)
# Julian, Dec 21 2026: a repeat on purpose is fine. The closing saved in older chats keeps the
# Dec 19 words, so it still replays.
ONE_SHOOT_FACT = (
    f"{_ONE_SHOOT_FACT_DEC19} A repeat on purpose is fine: the same framing twice with one "
    "visible change, such as the before and the after."
)
ROUND_4_BEFORE_IDEAS = (
    f"Before you write the ideas. {UNSEEN_STATE_FACT} The pictures are the photos in the "
    "library above and any the owner sends. A shot kept from a real picture, or drawn around "
    "one, shows the shop's exact product. A shot the picture model draws new often changes the "
    "product's details, even when it starts from a photo. A shot kept from a real picture also "
    "shows that picture's own people and place. So write each idea from the real pictures: "
    "look at who is in them, where they are and what the product is doing there, make those "
    "the idea's product shots, and write the story that joins them, with its people and places "
    "taken from those pictures. On each shot, starts_from_photo names the real picture the "
    f"shot starts from. {_ONE_SHOOT_FACT_DEC19}"
)
# What live told before the ideas from Dec 19 to 22 2026. Kept for saved chats.
PHOTOS_FIRST_BEFORE_IDEAS = f"{ROUND_4_BEFORE_IDEAS}\n{_PEOPLE_BEFORE_IDEAS_DEC24}"
# What live told before the ideas from Dec 22 2026. Kept for saved chats.
REASONS_BEFORE_IDEAS = (
    "Before you write the ideas. Use both the page and the pictures. Something you see in a "
    "picture can be the start of a story.\n"
    "Write each story idea in the story playbook's order: the buyer in one moment, the one "
    "belief the ad changes, the change that shows it, the one sentence, then the shots. "
    "Something changes between the first shot and the last, and the product causes it. A walk "
    "through the pictures is not a story.\n"
    "A stranger watches the ad once, with the sound off. Within the first three seconds they "
    "know who this is, what they want and what is in the way, and the first shot of a story is "
    "that person in a clear action. The story playbook's Easy to follow list has the rest.\n"
    "What goes on the card depends on the product and on what the owner asked.\n"
    "- When how the product looks is what sells it: one product-shot idea and two stories.\n"
    "- When what the product does is what sells it: three stories.\n"
    "- When the owner asked for product shots: three product-shot ideas.\n"
    "A product-shot idea has no story: close shots of the product, the camera moving in on "
    "what makes it worth buying, each shot with its own look. The story playbook's lines about "
    "the first shot and the change are for stories, not for it.\n"
    "The stories on one card sell different reasons to buy. Recommend a story, unless the "
    "owner asked for product shots.\n"
    "Do not choose pictures for the shots yet. You give each shot its picture when you plan "
    f"the idea the owner picks. {UNSEEN_STATE_FACT} So a story that needs a side, a part or a "
    "state of the product that no picture shows cannot be filmed right. "
    f"{_PEOPLE_BEFORE_IDEAS_DEC24}"
)
DEC25_BEFORE_IDEAS = (
    "Before you write the ideas. Use both the page and the pictures. Something you see in a "
    "picture can be the start of a story.\n"
    "Start from the want: why anyone wants this kind of thing, and what is better once they "
    "have it. Every story is built on it, and what is special about this product is the proof "
    "inside the story.\n"
    "Write each story idea in the story playbook's order: the want, the buyer in one moment, "
    "the one belief the ad changes, the change that shows it, the one sentence, then the shots. "
    "Something changes between the first shot and the last, and the product causes it: the "
    "story ends with the buyer having what they wanted, the product worn or in use. A walk "
    "through the pictures is not a story.\n"
    "A stranger watches the ad once, with the sound off. Within the first three seconds they "
    "know who this is, what they want and what is in the way, and the first shot of a story is "
    "that person in a clear action. The story playbook's Easy to follow list has the rest.\n"
    "What goes on the card depends on the product and on what the owner asked.\n"
    "- When how the product looks is what sells it: one product-shot idea and two stories.\n"
    "- When what the product does is what sells it: three stories.\n"
    "- When the owner asked for product shots: three product-shot ideas.\n"
    "A product-shot idea has no story: close shots of the product, the camera moving in on "
    "what makes it worth buying, each shot with its own look. The story playbook's lines about "
    "the first shot and the change are for stories, not for it.\n"
    "Each story on the card is built on a big want from the card's want box: its own want when "
    "the product has several, the same want with another person or moment when it has one. A "
    "story is not built on a bare feature to make the three differ. Recommend the story that "
    "would make a stranger want the product most, unless the owner asked for product shots.\n"
    "Do not choose pictures for the shots yet. You give each shot its picture when you plan "
    f"the idea the owner picks. {UNSEEN_STATE_FACT} So a story that needs a side, a part or a "
    "state of the product that no picture shows cannot be filmed right. "
    f"{_PEOPLE_BEFORE_IDEAS_DEC25}"
)
# Sent from spec #2121 until spec #2125. Kept for saved chats.
PARTS_BEFORE_IDEAS = (
    "Before you write the ideas. Use both the page and the pictures. Something you see in a "
    "picture can be the start of a story.\n"
    "Start from the want: why anyone wants this kind of thing, and what is better once they "
    "have it. Every story is built on it, and what is special about this product is the proof "
    "inside the story.\n"
    "Write each story idea in the story playbook's order: the want, the buyer in one moment, "
    "the one belief the ad changes, the change that shows it, the one sentence, then the shots. "
    "The two pictures test gives the story its shape, the shape gives it its shots, and the "
    "shots give it its length. "
    "Something changes between the first shot and the last, and the product causes it: the "
    "story ends with the buyer having what they wanted, the product worn or in use. A walk "
    "through the pictures is not a story.\n"
    "A stranger watches the ad once, with the sound off. Within the first three seconds they "
    "know who this is, what they want and what is in the way, and the first shot of a story is "
    "that person in a clear action. The story playbook's Easy to follow list has the rest.\n"
    "What goes on the card depends on the product and on what the owner asked.\n"
    "- When how the product looks is what sells it: one product-shot idea and two stories.\n"
    "- When what the product does is what sells it: three stories.\n"
    "- When the owner asked for product shots: three product-shot ideas.\n"
    "A product-shot idea has no story: close shots of the product, the camera moving in on "
    "what makes it worth buying, each shot with its own look. The story playbook's lines about "
    "the first shot and the change are for stories, not for it.\n"
    "Each story on the card is built on a big want from the card's want box: its own want when "
    "the product has several, the same want with another person or moment when it has one. A "
    "story is not built on a bare feature to make the three differ. Recommend the story that "
    "would make a stranger want the product most, unless the owner asked for product shots.\n"
    "Do not choose pictures for the shots yet. You give each shot its picture when you plan "
    f"the idea the owner picks. {UNSEEN_STATE_FACT} So a story that needs a side, a part or a "
    "state of the product that no picture shows cannot be filmed right. "
    f"{PEOPLE_BEFORE_IDEAS}"
)
# How a story starts and how it ends (spec #2125), said in the same words in the note before the
# ideas and in the Ideas card's boxes. The story playbook carries the same sentences.
STORY_START = (
    "The first shot shows what the person misses, and they do not have the product yet: it is "
    "not on them, not in use and not in the picture, even hidden under something. The ad ends "
    "with them having it."
)
STORY_END = (
    "The last shot happens in the moment the person wanted the product for (the party, the "
    "drive, the first day), and they have what they wanted, with the product worn or in use. "
    "Getting ready, deciding and putting it on belong to the start or the middle."
)
BEFORE_IDEAS = (
    "Before you write the ideas. Use both the page and the pictures. Something you see in a "
    "picture can be the start of a story.\n"
    "Start from the want: why anyone wants this kind of thing, and what is better once they "
    "have it. Every story is built on it, and what is special about this product is the proof "
    "inside the story.\n"
    "Write each story idea in the story playbook's order: the buyer in one moment and the want, "
    "what this person loses or misses today without the product, the scene that shows why to buy "
    "this product at this price, and only then the one belief the ad changes, the change that "
    "shows it, the one sentence and the shots. When nothing real is missed, the idea is not "
    f"there yet: find another. {STORY_START} The viewer sees the product do the thing that makes "
    "it worth buying; words on screen may name it and do not count alone, and a reason is never "
    f"made up. {STORY_END} Keep asking 'so what?' until that ending is worth the product's "
    "price.\n"
    "The two pictures test gives the story its shape, the shape gives it its shots, and the "
    "shots give it its length. "
    "Before you write a shot, say what it does for the story; a shot the viewer would not miss "
    "is left out. "
    "Something changes between the first shot and the last, the product causes it, and the two "
    "pictures look different because of it. A walk through the pictures is not a story.\n"
    "A stranger watches the ad once, with the sound off. Within the first three seconds they "
    "know who this is, what they want and what is in the way, and the first shot of a story is "
    "that person in a clear action. The story playbook's Easy to follow list has the rest.\n"
    "What goes on the card depends on the product and on what the owner asked.\n"
    "- When how the product looks is what sells it: one product-shot idea and two stories.\n"
    "- When what the product does is what sells it: three stories.\n"
    "- When the owner asked for product shots: three product-shot ideas.\n"
    "A product-shot idea has no story: close shots of the product, the camera moving in on "
    "what makes it worth buying, each shot with its own look. The story playbook's lines about "
    "the first shot and the change are for stories, not for it.\n"
    "Each story on the card is built on a big want from the card's want box: its own want when "
    "the product has several, the same want with another person or moment when it has one. A "
    "story is not built on a bare feature to make the three differ. Recommend the story whose "
    "ending is most worth the product's price to a stranger, unless the owner asked for product "
    "shots.\n"
    "Do not choose pictures for the shots yet. You give each shot its picture when you plan "
    "the idea the owner picks. One exception: when the product is used on a screen or on paper "
    "and has no body to film, the scene that shows why to buy it names the shop's own picture of "
    f"it. {UNSEEN_STATE_FACT} So a story that needs a side, a part or a "
    "state of the product that no picture shows cannot be filmed right. "
    f"{PEOPLE_BEFORE_IDEAS}"
)
# In place of BEFORE_IDEAS when the page sells clothes a person wears.
CLOTHES_BEFORE_IDEAS = f"{BEFORE_IDEAS}\n{CLOTHES_AD_BEFORE_IDEAS}"
# Sent until each shot said its distance and whether it ends on an end picture. Kept for saved
# chats.
JAN1_CLOTHES_BEFORE_IDEAS = f"{BEFORE_IDEAS}\n{JAN1_CLOTHES_AD_BEFORE_IDEAS}"
# Sent until the close shot kept the body under the detail in place. Kept for saved chats.
DEC31_CLOTHES_BEFORE_IDEAS = f"{BEFORE_IDEAS}\n{DEC31_CLOTHES_AD_BEFORE_IDEAS}"
# Sent until the clothes ad's shots got longer. Kept for saved chats.
DEC29_CLOTHES_BEFORE_IDEAS = f"{BEFORE_IDEAS}\n{DEC29_CLOTHES_AD_BEFORE_IDEAS}"
# Sent until the clothes ad took the try-on's place. Kept for saved chats, so a change to
# BEFORE_IDEAS first keeps the old text of each clothes closing here.
OLD_CLOTHES_BEFORE_IDEAS = f"{BEFORE_IDEAS}\n{TRY_ON_BEFORE_IDEAS}"
OLD_BEFORE_IDEAS_ALL = (
    JAN1_CLOTHES_BEFORE_IDEAS,
    DEC31_CLOTHES_BEFORE_IDEAS,
    DEC29_CLOTHES_BEFORE_IDEAS,
    OLD_CLOTHES_BEFORE_IDEAS,
    PARTS_BEFORE_IDEAS,
    DEC25_BEFORE_IDEAS,
    REASONS_BEFORE_IDEAS,
    PHOTOS_FIRST_BEFORE_IDEAS,
    MAIN_BEFORE_IDEAS,
    OLD_BEFORE_IDEAS,
)

REAL_PICTURE_FACTS = (
    "A real picture kept as the shot keeps its own background and light, and draw_around "
    "continues them, so the shot happens where the picture was taken. One real picture is "
    "one pose from one view: a second shot from the same picture needs another crop or "
    f"another width, or it repeats the first. {ONE_SHOOT_FACT} In the shop's own picture the "
    "person stays as photographed. A recognisable face in a customer's picture is redrawn as "
    "the ad's cast member, and a picture that shows no face gets the cast member's face "
    "wherever the drawn area shows one."
)
LAST_RESORT_FACT = (
    "When no real picture shows the product the way a shot needs it: first look for a view a "
    "real picture does show that tells the same beat, and plan that shot. Or tell the beat "
    "without the product in the frame. If the story still needs the shot, a guessed product "
    "shows its faults less when it is small in the frame or on screen briefly. Then tell the "
    "owner in one line, when you tell them the plan, which shot is drawn without a photo of "
    "the product that way, and that sending such a photo lets you remake that one shot with "
    "their real product. Do not wait for the photo: make the ad now."
)

# Round 11 clip 4250: a sealed stick pack was "poured" without being opened.
OPEN_RULE = (
    "The product is shown ready for its action (a pack torn, a cap off) only when a page "
    "photo shows what it looks like open (the dropper, the pump, the powder)."
)

# Proven rule, widened from "a side" with Julian's OK, Nov 6 06:13.
# Julian approved rewording as a model fact on Dec 5, 2026 (#1255).
SIDE_RULE = (
    "The model invents any side or part of the product that no photo shows (a back, an "
    "inside, a clasp, an open state), so keep a photographed side to the camera. The product "
    "as photographed can be shown in a new situation, such as in a hand or on a table."
)
BEFORE_FILM_FACT = (
    "Before you write this scene's film request. The video model knows the product only from "
    "this starting picture, and from the end picture when you make one. Anything the product "
    "does or shows that the picture does not show, such as a part opened or another side turned "
    "to the camera, is invented by the video model, and describing it in words does not make it "
    "right. So write actions this picture can carry. For anything else, first make a starting "
    "picture that shows it, from a photo that shows it. Say in the request which way the "
    "product faces and that it stays facing that way, unless an end picture shows it turned: a "
    "product the request says nothing about can turn by itself. When the clip ends on an end "
    "picture or a close frame, choose movement that has no end position, such as something "
    "swaying in a breeze, so nothing has to land."
)
# Sent until Dec 31, 2026. Kept for saved chats.
DEC31_BEFORE_FILM_FACT = (
    "Before you write this scene's film request. The video model knows the product only from "
    "this starting picture, and from the end picture when you make one. Anything the product "
    "does or shows that the picture does not show, such as a part opened or another side turned "
    "to the camera, is invented by the video model, and describing it in words does not make it "
    "right. So write actions this picture can carry. For anything else, first make a starting "
    "picture that shows it, from a photo that shows it."
)
# Sent until #2104 shipped. Kept for saved chats.
DEC24_PEOPLE_BEFORE_FILM = (
    "A person is in this shot. The video model fills time that has no action in it with a "
    "posed smile or a look at the lens. So the actions open with the person already doing "
    "what the picture shows, and carry on. Fill the clip's seconds with small real movements "
    "in time order (a breath, a shift of weight, a hand pushing hair back, a look over at "
    "someone, reaching for the next thing). Give the eyes a target at each beat: the hands, "
    "the thing being worked on, another person, something off frame. Leave face and feeling "
    'words out: the feeling shows through what the person does ("lets out a breath after the '
    'last knot", not "relieved"). Words the video model turns into acting, each with what '
    'works in its place: "holds up", "presents", "shows" the product become a sales '
    'pose, so write an action that uses it; "smiles", "happy", "satisfied" become a '
    "fixed smile, so write a reaction to something that happens (laughs when the dog jumps "
    'up); "looks at the camera", "turns to the camera" break the moment, so give a target '
    'in the scene; "watching", "waiting", "admiring" freeze, so write a visible '
    "movement (leans in, shades their eyes). The camera does the showing: a slow move toward "
    "the product, or an angle that keeps it in view while the person carries on. When the "
    "shop owner asks for a bigger reaction, a look to the camera or a gesture, their words "
    "decide."
)
# Sent on main from Dec 25 2026 until spec #2121. Kept for saved chats.
DEC25_PEOPLE_BEFORE_FILM = (
    "A person is in this shot. The video model fills time that has no action in it with a "
    "posed smile or a look at the lens. So the actions open with the person already doing "
    "what the picture shows, and carry on. Fill the clip's seconds with small real movements "
    "in time order (a breath, a shift of weight, a hand pushing hair back, "
    "reaching for the next thing). The eyes rest on what the hands are doing and go somewhere "
    "new only when the body does (she looks where she is about to walk): the video model plays "
    "a change of look as a turn of the head, so a look written at each beat comes out as "
    "someone looking left and right. Describe the steps of the action. Leave face and feeling "
    'words out: the feeling shows through what the person does ("lets out a breath after the '
    'last knot", not "relieved"). Words the video model turns into acting, each with what '
    'works in its place: "holds up", "presents", "shows" the product become a sales '
    'pose, so write an action that uses it; "smiles", "happy", "satisfied" become a '
    "fixed smile, so write a reaction to something that happens (laughs when the dog jumps "
    'up); "looks at the camera", "turns to the camera" break the moment, so give a target '
    'in the scene; "stops short", "hesitates", "notices", '
    '"glances around", "searches" become mime, so write the thing that gets done; '
    '"watching", "waiting", "admiring" freeze, so write a visible '
    "movement (leans in, shades their eyes). The camera does the showing: a slow move toward "
    "the product, or an angle that keeps it in view while the person carries on. When the "
    "shop owner asks for a bigger reaction, a look to the camera or a gesture, their words "
    "decide."
)
PEOPLE_BEFORE_FILM = (
    "A person is in this shot. The video model fills time that has no action in it with a "
    "posed smile or a look at the lens. So the actions open with the person already doing "
    "what the picture shows, and carry on. Fill the clip's seconds with small real movements "
    "in time order (a hand pushing hair back, reaching for the next thing). In every shot with "
    "a person something besides the camera visibly moves, because a camera move alone looks like "
    "a zoom into a photo. Hair, hands and wind in the clothes show on film; breathing and slowly "
    "drifting light do not. Beyond using the product, keep that movement off it, because the "
    "video model redraws a product that moves. The eyes rest on what the hands are doing and go "
    "somewhere new only when the body does (she looks where she is about to walk): the video "
    "model plays a change of look as a turn of the head, so a look written at each beat comes "
    "out as someone looking left and right. Describe the steps of the action. When the plan has "
    "someone do a thing because of the change in this shot, write that action step by step so it "
    "fills the seconds, and give a second person or an animal in it something to do as well. "
    "What the eyes are on is inside the frame: a reflection in a mirror the camera faces, or the "
    "path ahead while the camera backs away along it, is a look at the lens. "
    "Leave face and feeling "
    'words out: the feeling shows through what the person does ("lets out a breath after the '
    'last knot", not "relieved"). Words the video model turns into acting, each with what '
    'works in its place: "holds up", "presents", "shows" the product become a sales '
    'pose, so write an action that uses it; "smiles", "happy", "satisfied" become a '
    "fixed smile, so write a reaction to something that happens (laughs when the dog jumps "
    'up); "looks at the camera", "turns to the camera" break the moment, so give a target '
    'in the scene; "stops short", "hesitates", "notices", '
    '"glances around", "searches" become mime, so write the thing that gets done; '
    '"watching", "waiting", "admiring" freeze, so write a visible '
    "movement (leans in, shades their eyes). The camera does the showing: a slow move toward "
    "the product, or an angle that keeps it in view while the person carries on. When the "
    "shop owner asks for a bigger reaction, a look to the camera or a gesture, their words "
    "decide."
)
# Sent from spec #2121 until Dec 31, 2026. Kept for saved chats.
DEC31_PEOPLE_BEFORE_FILM = (
    "A person is in this shot. The video model fills time that has no action in it with a "
    "posed smile or a look at the lens. So the actions open with the person already doing "
    "what the picture shows, and carry on. Fill the clip's seconds with small real movements "
    "in time order (a breath, a shift of weight, a hand pushing hair back, "
    "reaching for the next thing). The eyes rest on what the hands are doing and go somewhere "
    "new only when the body does (she looks where she is about to walk): the video model plays "
    "a change of look as a turn of the head, so a look written at each beat comes out as "
    "someone looking left and right. Describe the steps of the action. When the plan has "
    "someone do a thing because of the change in this shot, write that action step by step so it "
    "fills the seconds, and give a second person or an animal in it something to do as well. "
    "What the eyes are on is inside the frame: a reflection in a mirror the camera faces, or the "
    "path ahead while the camera backs away along it, is a look at the lens. "
    "Leave face and feeling "
    'words out: the feeling shows through what the person does ("lets out a breath after the '
    'last knot", not "relieved"). Words the video model turns into acting, each with what '
    'works in its place: "holds up", "presents", "shows" the product become a sales '
    'pose, so write an action that uses it; "smiles", "happy", "satisfied" become a '
    "fixed smile, so write a reaction to something that happens (laughs when the dog jumps "
    'up); "looks at the camera", "turns to the camera" break the moment, so give a target '
    'in the scene; "stops short", "hesitates", "notices", '
    '"glances around", "searches" become mime, so write the thing that gets done; '
    '"watching", "waiting", "admiring" freeze, so write a visible '
    "movement (leans in, shades their eyes). The camera does the showing: a slow move toward "
    "the product, or an angle that keeps it in view while the person carries on. When the "
    "shop owner asks for a bigger reaction, a look to the camera or a gesture, their words "
    "decide."
)
# Before each film request of a clothes ad, whose edit keeps only a part of the clip.
CLOTHES_AD_PEOPLE_BEFORE_FILM = with_one_change(
    with_one_change(
        PEOPLE_BEFORE_FILM,
        "Beyond using the product, keep that movement off it, because the video model redraws a "
        "product that moves.",
        "Wind may move the clothes.",
    ),
    "Fill the clip's seconds with small real movements in time order (a hand pushing hair back, "
    "reaching for the next thing).",
    "In this ad the edit keeps only the best 1.5 to 3 seconds of the clip, so write one simple "
    "movement that is going from the first frame to the last at an even pace, with no start, no "
    "stop and no second action. The head stays up and the eyes stay on where the person is "
    "heading.",
)
# Only for a shot that ends on an end picture: on a shot of someone walking, it froze the person in
# the middle of a step (spec #2194).
CLOTHES_AD_STAY_IN_PLACE = (
    "This shot is filmed with the person staying in place, which takes the place of the advice "
    "above to keep an action going: the person is at rest, and the part of the body the detail is "
    "on keeps facing the camera and stays in place. The video model redraws fabric when the body "
    "under it moves, and finishes a movement it finds half done. The request says which way the "
    "person faces, and that the part of the body the detail is on faces the camera and stays in "
    "place the whole time. Then it says what moves, none of it with an end position: the fabric "
    "in a steady breeze from the first frame to the last, something behind out of focus. The "
    "camera pushes in slowly, and the clip ends on a closer end picture: a close frame previewed "
    "with show_close_frame holds the detail best. The cost is that the last half second goes "
    "nearly still."
)
# When the plan stops saying a shot ends on an end picture, after its starting picture was made.
CLOTHES_AD_KEEP_MOVING = (
    "Any earlier advice to film this shot with the person staying in place no longer applies to "
    "it. Write one simple movement that is going from the first frame to the last at an even pace."
)
CLOTHES_AD_STAY_BEFORE_FILM = f"{CLOTHES_AD_PEOPLE_BEFORE_FILM}\n{CLOTHES_AD_STAY_IN_PLACE}"
# Sent until only a shot that ends on an end picture was told to stay in place (spec #2194). A shot
# that never said whether it does (saved before the box) still gets it.
JAN1_CLOTHES_AD_PEOPLE_BEFORE_FILM = with_one_change(
    with_one_change(
        PEOPLE_BEFORE_FILM,
        "Beyond using the product, keep that movement off it, because the video model redraws a "
        "product that moves.",
        "Wind may move the clothes. In a close shot the body under the detail stays still, because "
        "the video model redraws fabric when the body under it moves.",
    ),
    "Fill the clip's seconds with small real movements in time order (a hand pushing hair back, "
    "reaching for the next thing).",
    "In this ad the edit keeps only the best 1.5 to 3 seconds of the clip, so write one simple "
    "movement that is going from the first frame to the last at an even pace, with no start, no "
    "stop and no second action. The head stays up and the eyes stay on where the person is "
    "heading. A close shot of a detail is filmed another way: the person stands there, and the "
    "body under the detail stays in place, because the video model finishes a movement it finds "
    "half done, such as a foot already off the ground, as a step or a turn. Its request says "
    "which way the person stands, that the feet stay exactly where they are and that the body "
    "under the detail faces the "
    "camera the whole time. Then it says what moves: the fabric in a steady breeze from the "
    "first frame to the last, something behind out of focus, the camera pushing in slowly. The "
    "detail holds best with a push in to a close frame previewed with show_close_frame. The "
    "cost is that the last half second goes nearly still.",
)
DEC31_CLOTHES_AD_PEOPLE_BEFORE_FILM = with_one_change(
    DEC31_PEOPLE_BEFORE_FILM,
    "Fill the clip's seconds with small real movements in time order (a breath, a shift of "
    "weight, a hand pushing hair back, reaching for the next thing).",
    "In this ad the edit keeps only the best 1.5 to 3 seconds of the clip, so write one simple "
    "movement that is going from the first frame to the last at an even pace, with no start, no "
    "stop and no second action. The head stays up and the eyes stay on where the person is "
    "heading.",
)
# Sent for an ad whose idea was saved before the clothes ad's shots got longer.
DEC29_CLOTHES_AD_PEOPLE_BEFORE_FILM = with_one_change(
    DEC31_CLOTHES_AD_PEOPLE_BEFORE_FILM,
    "the best 1.5 to 3 seconds of the clip,",
    "the best 1 to 2.5 seconds of the clip,",
)
# One block (single line break), so split_picture_answer sees one closing.
PEOPLE_FILM_FACT = f"{BEFORE_FILM_FACT}\n{PEOPLE_BEFORE_FILM}"
CLOTHES_AD_PEOPLE_FILM_FACT = f"{BEFORE_FILM_FACT}\n{CLOTHES_AD_PEOPLE_BEFORE_FILM}"
CLOTHES_AD_STAY_FILM_FACT = f"{BEFORE_FILM_FACT}\n{CLOTHES_AD_STAY_BEFORE_FILM}"
JAN1_CLOTHES_AD_PEOPLE_FILM_FACT = f"{BEFORE_FILM_FACT}\n{JAN1_CLOTHES_AD_PEOPLE_BEFORE_FILM}"
DEC31_PEOPLE_FILM_FACT = f"{DEC31_BEFORE_FILM_FACT}\n{DEC31_PEOPLE_BEFORE_FILM}"
DEC31_CLOTHES_AD_PEOPLE_FILM_FACT = (
    f"{DEC31_BEFORE_FILM_FACT}\n{DEC31_CLOTHES_AD_PEOPLE_BEFORE_FILM}"
)
DEC29_CLOTHES_AD_PEOPLE_FILM_FACT = (
    f"{DEC31_BEFORE_FILM_FACT}\n{DEC29_CLOTHES_AD_PEOPLE_BEFORE_FILM}"
)
DEC25_PEOPLE_FILM_FACT = f"{DEC31_BEFORE_FILM_FACT}\n{DEC25_PEOPLE_BEFORE_FILM}"
DEC24_PEOPLE_FILM_FACT = f"{DEC31_BEFORE_FILM_FACT}\n{DEC24_PEOPLE_BEFORE_FILM}"
FILM_CLOSINGS = (
    BEFORE_FILM_FACT,
    PEOPLE_FILM_FACT,
    PEOPLE_BEFORE_FILM,
    CLOTHES_AD_PEOPLE_FILM_FACT,
    CLOTHES_AD_PEOPLE_BEFORE_FILM,
    CLOTHES_AD_STAY_FILM_FACT,
    CLOTHES_AD_STAY_BEFORE_FILM,
    JAN1_CLOTHES_AD_PEOPLE_FILM_FACT,
    JAN1_CLOTHES_AD_PEOPLE_BEFORE_FILM,
    DEC31_BEFORE_FILM_FACT,
    DEC31_PEOPLE_FILM_FACT,
    DEC31_PEOPLE_BEFORE_FILM,
    DEC31_CLOTHES_AD_PEOPLE_FILM_FACT,
    DEC31_CLOTHES_AD_PEOPLE_BEFORE_FILM,
    DEC29_CLOTHES_AD_PEOPLE_FILM_FACT,
    DEC29_CLOTHES_AD_PEOPLE_BEFORE_FILM,
    DEC25_PEOPLE_FILM_FACT,
    DEC25_PEOPLE_BEFORE_FILM,
    DEC24_PEOPLE_FILM_FACT,
    DEC24_PEOPLE_BEFORE_FILM,
)

BEFORE_PICTURES_PREFIX = "Before you make the pictures. "
BEFORE_PICTURES = "Before you make the pictures. From your plan's boxes:"
# Sent until #2104 shipped. Kept for saved chats.
DEC24_PEOPLE_BEFORE_PICTURES = (
    "The video model continues whatever the starting picture shows, so a posed starting "
    "picture gives a posed clip. Describe the person caught in the middle of the planned "
    "action: hands on the task, eyes on it, body turned the way the task turns it. Say where "
    "the camera is: where someone standing nearby would be, a few steps away and off to one "
    "side, the person off-centre; something at the edge of the frame partly in the way (a "
    "doorframe, a shoulder, the edge of a table) helps. A camera centred in front of a person "
    "at their eye level makes the picture model turn them to face it. Words the picture model "
    'turns into a pose, each with what works in its place: "smiling", "happy", '
    '"confident" give a fixed smile at the lens, so name what the person is doing; '
    '"stands", "poses", "model" give a still body facing front, so name the task; '
    '"beautiful", "advertisement", "commercial" add ad polish and a model\'s face, so '
    'describe the place and the light and ask for real-looking skin; "product clearly '
    "visible, facing the camera\" turns the product to the lens in the person's hand, so say "
    "where the camera stands so that it sees a photographed side. A shot kept from a real "
    "picture keeps its person as photographed. When the shop owner asks for a look to the "
    "camera, their words decide."
)
PEOPLE_BEFORE_PICTURES = (
    "The video model continues whatever the starting picture shows, so a posed starting "
    "picture gives a posed clip. Describe the person caught in the middle of the planned "
    "action: hands on the task, eyes on it, body turned the way the task turns it. Say where "
    "the camera is: where someone standing nearby would be, a few steps away and off to one "
    "side, the person off-centre; something at the edge of the frame partly in the way (a "
    "doorframe, a shoulder, the edge of a table) helps. A camera centred in front of a person "
    "at their eye level makes the picture model turn them to face it. Words the picture model "
    'turns into a pose, each with what works in its place: "smiling", "happy", '
    '"confident" give a fixed smile at the lens, so name what the person is doing; '
    '"stands", "poses", "model" give a still body facing front, so name the task; '
    '"beautiful", "advertisement", "commercial" add ad polish and a model\'s face, so '
    'describe the place and the light and ask for real-looking skin; "product clearly '
    "visible, facing the camera\" turns the product to the lens in the person's hand, so say "
    "where the camera stands so that it sees a photographed side. When a newly drawn "
    "person's face stays out of view and the neck is in it, the top edge of the frame sits "
    "between the nose and the lips, so the chin and jaw show where the neck starts: a frame cut "
    "exactly at the chin leaves a neck that reads as a long column. A shot kept from a real "
    "picture, or widened from one, keeps its person as photographed, and nothing is added above "
    "a photo that ends at the neck. When the shop owner asks for a look to the "
    "camera, their words decide."
)

PACKAGING_FACT = (
    "The picture model makes up names, logos and printing on packaging, so draw packaging "
    "without shop names, logos or printing unless it is drawn from a library photo of the "
    "shop's own packaging."
)
PICTURE_FIX_FACTS = (
    "A fault in how the product or a shot looks is mostly in the starting picture. The same "
    "picture mostly gives the same result, and new words alone mostly don't fix it. "
    f"{PART_FIX_ORDER} "
    "When a new starting picture is needed, the picture model copies what a real picture "
    f"shows and guesses the rest. {MORE_EXACT_WAYS} When no photo shows the view needed, "
    "change the shot in the plan with edit_scene to a view a real picture shows before "
    "drawing it again from words."
)
# Ticket #477: what a page's how-to photo (a guide, steps, a recipe card) is followed for, by
# the planner and the scene agent alike.
HOW_TO_METHOD_ONLY = (
    "Follow their method: what goes in, the steps and their order. Never copy their pose, "
    "hands or framing, and never their printed words."
)


TWO_WAYS = (
    "Two ways on: 1. change the shot in the plan with edit_scene: a view a real picture "
    "shows, the product smaller or shorter on screen, or the moment told without the product; "
    "2. film the best picture so far, with check_wrong_proof on film naming the library "
    "photo that proves the check wrong, and why. Ways that keep the shop's real pixels stay "
    "open: use_shop_photo with crop, extend or draw_around, and the real product pasted into "
    "a scene (real_product_in_scene)."
)
SECOND_FLAG_FACT = (
    "This shot's pictures have now been failed on the product {count} times since its plan "
    "last changed. A new drawing, a drawing started from a photo or an edit that has the "
    "picture model draw the product for this shot again is refused before anything is paid. "
    f"{TWO_WAYS}"
)
_SECOND_FLAG_CLOSING = re.compile(re.escape(SECOND_FLAG_FACT).replace(r"\{count\}", r"[0-9]+"))


def split_picture_answer(answer: str) -> tuple[str, str]:
    """Keep closing guidance after the pictures when replaying a saved answer."""
    body, separator, closing = answer.rpartition("\n\n")
    if separator and (
        closing == PART_STILL_FLAGGED
        or closing in (_OLD_FIRST_FLAG_FACT, _OLD_FIRST_FLAG_WITH_PART_FIX, FIRST_FLAG_FACT)
        or closing.startswith(
            (
                f"{_OLD_FIRST_FLAG_FACT}\n",
                f"{_OLD_FIRST_FLAG_WITH_PART_FIX}\n",
                f"{FIRST_FLAG_FACT}\n",
            )
        )
        or _SECOND_FLAG_CLOSING.fullmatch(closing)
    ):
        body, earlier = split_picture_answer(body)
        return body, f"{earlier}\n\n{closing}" if earlier else closing
    if separator and closing.startswith(f"{BEFORE_PICTURES}\n"):
        body, people = split_picture_answer(body)
        return body, f"{people}\n\n{closing}" if people else closing
    # Keep recognizing previously shipped wording if a closing line changes, so answers
    # already given present their text and pictures in the same order on replay.
    if separator and (
        closing
        in (
            BEFORE_IDEAS,
            CLOTHES_BEFORE_IDEAS,
            *OLD_BEFORE_IDEAS_ALL,
            *FILM_CLOSINGS,
        )
        or (
            closing.startswith(BEFORE_PICTURES_PREFIX)
            and closing.endswith((f" {PEOPLE_BEFORE_PICTURES}", f" {DEC24_PEOPLE_BEFORE_PICTURES}"))
        )
    ):
        return body, closing
    return answer, ""


def without_film_closing(answer: str) -> str:
    """Reading an old picture answer should not prompt another film request."""
    body, closing = split_picture_answer(answer)
    first, separator, rest = closing.partition("\n\n")
    if first in FILM_CLOSINGS:
        return f"{body}{separator}{rest}"
    return answer


def with_picture_answer_detail(answer: str, detail: str, *, separator: str = "\n") -> str:
    """Explain a missing picture before the guidance that closes the answer."""
    body, closing = split_picture_answer(answer)
    result = f"{body}{separator}{detail}"
    return f"{result}\n\n{closing}" if closing else result
