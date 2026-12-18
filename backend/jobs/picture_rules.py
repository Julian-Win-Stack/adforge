"""Facts about people and product references shared by the picture and video forms."""

UNSEEN_STATE_FACT = (
    "The picture model and the video model know this product only from the pictures they are "
    "given. A part or state of the product that none of those pictures shows is invented by "
    "the model, and describing it in words does not make it right. Two invented examples: a "
    "jar shown with its lid off when no photo shows the jar open, and a watch turned over when "
    "no photo shows its back. The product as the photos show it can go into any new situation, "
    "such as in a hand, on a table or worn."
)
# The closing line shipped before spec #1806: still recognised so saved answers replay the same.
OLD_BEFORE_IDEAS = (
    f"Before you write the ideas. {UNSEEN_STATE_FACT} The pictures are the photos in the "
    "library above and any the owner sends. So build each idea on shots those photos can show."
)
# The closing line of spec #1806 round 1-3: still recognised so saved answers replay the same.
ROUND_3_BEFORE_IDEAS = (
    f"Before you write the ideas. {UNSEEN_STATE_FACT} The pictures are the photos in the "
    "library above and any the owner sends. A shot kept from a real picture, or drawn around "
    "one, shows the shop's exact product; a shot no picture shows is guessed. So start from the "
    "library: see what its real pictures show the product doing (worn, held, used, in its "
    "place) and build each idea's shots on those views."
)
ONE_SHOOT_FACT = (
    "Real pictures from one shoot (the same person, clothes, pose and place) look like one "
    "picture to a viewer, so two shots that start from them read as the same picture shown "
    "twice. So give each product shot its own look: a real picture that shows another view, or "
    "a wider scene drawn around the same picture (draw_around)."
)
# d298db8's closing line (round 3 + the one-shoot fact): still recognised on replay.
ROUND_3B_BEFORE_IDEAS = f"{ROUND_3_BEFORE_IDEAS} {ONE_SHOOT_FACT}"
# Spec #1806 round 4, piece 16: the story starts from the photos.
ROUND_4_BEFORE_IDEAS = (
    f"Before you write the ideas. {UNSEEN_STATE_FACT} The pictures are the photos in the "
    "library above and any the owner sends. A shot kept from a real picture, or drawn around "
    "one, shows the shop's exact product. A shot the picture model draws new often changes the "
    "product's details, even when it starts from a photo. A shot kept from a real picture also "
    "shows that picture's own people and place. So write each idea from the real pictures: "
    "look at who is in them, where they are and what the product is doing there, make those "
    "the idea's product shots, and write the story that joins them, with its people and places "
    "taken from those pictures. On each shot, starts_from_photo names the real picture the "
    f"shot starts from. {ONE_SHOOT_FACT}"
)
# Spec #1806 piece 1: the order of ways to make a product shot, told and never enforced.
REAL_PICTURE_ORDER = (
    "The picture model copies what a picture shows and guesses what no picture shows. A real "
    "picture (a shop photo, a photo the owner sent, a frame of a video on the shop's page, a "
    "photo cut out of a page graphic) shows the shop's exact product. So from most exact to "
    "least, a shot that shows the product can be made five ways. 1: a real picture kept as the "
    "shot (use_shop_photo with crop or extend): the product is the shop's own pixels. 2: the "
    "scene drawn around a real picture (use_shop_photo with method draw_around): the picture "
    "model gets the picture inside the frame and draws only the rest, so the product, the hand "
    "or body it sits on and its size stay as photographed. 3: way 2 with only the product's "
    "colour changed, when the ad's colour is another one: code asks for that one change. 4: the "
    "real product pasted into a drawn scene (real_product_in_scene), or a new picture drawn "
    "starting from the real picture that shows the product this way (photo_this_way with "
    "draw_product_shots): the model redraws the product from a picture that shows it. 5: a shot "
    "no real picture shows: the model guesses the product. Plan each shot from the top of this "
    "list down. You choose."
)
REAL_PICTURE_FACTS = (
    "A real picture kept as the shot keeps its own background and light, and draw_around "
    "continues them, so the shot happens where the picture was taken. One real picture is one "
    "pose from one view: a second shot from the same picture needs another crop or another "
    "width, or it repeats the first. "
    f"{ONE_SHOOT_FACT} In the shop's own picture the person stays as "
    "photographed. A recognisable face in a customer's picture is redrawn as the ad's cast "
    "member, and a picture that shows no face gets the cast member's face wherever the drawn "
    "area shows one."
)
# "Small or brief" is another ad maker's habit, not tested by us: advice with its reason.
LAST_RESORT_FACT = (
    "When no real picture shows the product the way a shot needs it: first look for a view a "
    "real picture does show that tells the same beat, and plan that shot. Or tell the beat "
    "without the product in the frame. If the story still needs the shot, a guessed product "
    "shows its faults less when it is small in the frame or on screen briefly. Then tell the "
    "owner in one line, when you tell them the plan, which shot is drawn without a photo of the "
    "product that way, and that sending such a photo lets you remake that one shot with their "
    "real product. Do not wait for the photo: make the ad now."
)
BEFORE_PICTURES = "Before you make the pictures. From your plan's boxes:"
# Main's product closing is word for word the closing shipped before spec #1806.
PRODUCT_BEFORE_IDEAS = OLD_BEFORE_IDEAS
PEOPLE_BEFORE_IDEAS = (
    "People in the ideas. The picture and video models make a person who has nothing to do "
    "face the camera, hold the product up and smile, and viewers read that as AI at once. A "
    "person busy with something of their own, for a reason, looks at what they are doing. So "
    "when an idea has people, build it around what they are in the middle of doing (packing "
    "for a trip, laying a table, coming in from a run), with the product as part of it. An "
    "idea whose shots need someone to show the product or react to it leaves the models "
    "nothing to film but a pose. When the shop owner asks for a person talking to the camera "
    "or showing the product to it, their words decide."
)
# Main's closing (natural people, #1811-#1813): still recognised on replay.
MAIN_BEFORE_IDEAS = f"{PRODUCT_BEFORE_IDEAS}\n{PEOPLE_BEFORE_IDEAS}"
# Prototype on main: piece 16's closing, then main's people closing, each whole.
BEFORE_IDEAS = f"{ROUND_4_BEFORE_IDEAS}\n{PEOPLE_BEFORE_IDEAS}"
OLD_BEFORE_IDEAS_ALL = (
    ROUND_4_BEFORE_IDEAS,
    MAIN_BEFORE_IDEAS,
    ROUND_3B_BEFORE_IDEAS,
    ROUND_3_BEFORE_IDEAS,
    OLD_BEFORE_IDEAS,
)
PEOPLE_BEFORE_PLAN = (
    "People in the plan. For each shot that shows a person who is not talking to the camera, "
    "write what they are in the middle of doing and why, and what their eyes are on (their "
    "hands, the thing they work on, someone else in the scene, something off frame). A person "
    "given a task looks at the task; a person given only a feeling, or only the product, looks "
    "at the lens. The camera shows the product, the person does not. Three ways keep the "
    "product in view without anyone showing it: an action that uses the product the way it is "
    "used, which puts it in view by itself (fastening it, pouring from it, zipping it shut); "
    "one planned close shot of the product in use, filmed from close and not looked at by the "
    "person, so the other shots don't have to show it; a slow camera move toward the product "
    "while the person carries on. A shot of someone watching, waiting or admiring has no "
    "movement in it and films as a still pose, so give them something visible to do."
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
    "picture that shows it, from a photo that shows it."
)
PEOPLE_BEFORE_FILM = (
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
# One block (single line break), so split_picture_answer sees one closing.
PEOPLE_FILM_FACT = f"{BEFORE_FILM_FACT}\n{PEOPLE_BEFORE_FILM}"
FILM_CLOSINGS = (BEFORE_FILM_FACT, PEOPLE_FILM_FACT, PEOPLE_BEFORE_FILM)

BEFORE_PICTURES_PREFIX = "Before you make the pictures. "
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
    "where the camera stands so that it sees a photographed side. A shot kept from a real "
    "picture keeps its person as photographed. When the shop owner asks for a look to the "
    "camera, their words decide."
)

PACKAGING_FACT = (
    "The picture model makes up names, logos and printing on packaging, so draw packaging "
    "without shop names, logos or printing unless it is drawn from a library photo of the "
    "shop's own packaging."
)
PICTURE_FIX_FACTS = (
    "A fault in how the product or a shot looks is mostly in the starting picture. "
    "The same picture mostly gives the same result, and new words alone mostly don't fix it. "
    "The picture model copies what a picture shows and guesses the rest, so look first for a "
    "real picture that shows the product the way this shot needs it: keep it as the shot, draw "
    "the scene around it (use_shop_photo with method draw_around), or start a new drawing from "
    "it. When none shows it, changing the shot in the plan with edit_scene to a view a real "
    "picture shows comes before drawing it again from words. Other ways: a new starting "
    "picture with another description, or new start and end pictures. You choose which."
)
# Ticket #477: what a page's how-to photo (a guide, steps, a recipe card) is followed for, by
# the planner and the scene agent alike.
HOW_TO_METHOD_ONLY = (
    "Follow their method: what goes in, the steps and their order. Never copy their pose, "
    "hands or framing, and never their printed words."
)


def split_picture_answer(answer: str) -> tuple[str, str]:
    """Keep closing guidance after the pictures when replaying a saved answer."""
    body, separator, closing = answer.rpartition("\n\n")
    # Keep recognizing previously shipped wording if a closing line changes, so answers
    # already given present their text and pictures in the same order on replay.
    if separator and (
        closing in (BEFORE_IDEAS, *OLD_BEFORE_IDEAS_ALL, *FILM_CLOSINGS)
        or (
            closing.startswith(BEFORE_PICTURES_PREFIX)
            and closing.endswith(f" {PEOPLE_BEFORE_PICTURES}")
        )
    ):
        return body, closing
    return answer, ""


def without_film_closing(answer: str) -> str:
    """Reading an old picture answer should not prompt another film request."""
    body, closing = split_picture_answer(answer)
    return body if closing in FILM_CLOSINGS else answer


def with_picture_answer_detail(answer: str, detail: str, *, separator: str = "\n") -> str:
    """Explain a missing picture before the guidance that closes the answer."""
    body, closing = split_picture_answer(answer)
    result = f"{body}{separator}{detail}"
    return f"{result}\n\n{closing}" if closing else result
