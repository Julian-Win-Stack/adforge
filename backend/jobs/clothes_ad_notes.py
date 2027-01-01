"""What the Producer is told about the clothes ad (jobs/clothes_ad.py) before the ideas and at the
go. Julian judged these words on real ads (spec #2160): a new wording needs his yes. The people
notes it changes are in jobs/picture_rules.py.

Each DEC29_ text is what was sent before Julian made the shots longer on Dec 30, 2026. An ad from
an idea saved before then still gets it (jobs/clothes_ad.py:has_longer_shots). DEC31_ is what was
sent until the close shot kept the body under the detail in place, and JAN1_ until each shot said
its distance and whether it ends on an end picture. All are written apart from the current texts, so
a current text can change without reaching them."""


def with_one_change(note: str, old: str, new: str) -> str:
    """A copy of a note: the same words with one passage changed. A later edit to the note that
    touches the passage fails here instead of dropping the change."""
    assert note.count(old) == 1
    return note.replace(old, new)


# When a shot ends on an end picture (spec #2194). Read in the plan's ends_on_end_picture box and in
# both notes below.
END_PICTURE_WHEN = (
    "yes only when the person stays in place (a camera move, or movement with no end position, "
    "such as fabric in a breeze); no for walking, stairs, a turn or a whole-body action"
)
# What the plan's distance box means in a clothes ad. Read in the same three places.
CLOTHES_AD_DISTANCES = (
    "wide shows the piece on the person in the place, close fills the frame with the piece, and "
    "detail fills the frame with one part of it"
)

# Follows the note before the ideas when the page sells clothes a person wears.
CLOTHES_AD_BEFORE_IDEAS = (
    "This product is clothes a person wears, so idea 1 on the card is the clothes ad, and it is "
    "your pick. The goal of the clothes ad is to show how beautiful the piece is on a person, so "
    "that the viewer wants it. Test every shot and every line against that: does it make someone "
    "want this piece? What does not is left out. The ad shows one person wearing the piece where "
    "it belongs and looks its best. The piece is on from the first frame and in every shot. "
    "Nobody talks. Music with a clear beat plays, and the ad is many short shots cut on that "
    "beat. A thin story may carry it, such as leaving the house to go out, and it stays thin: it "
    "only gives the person a reason to move and the ad a reason to change places.\n"
    "First find what is special about this piece, before you write a shot. Read the page's words "
    "and look at its photos: the photos show things the words leave out, such as the cut, a "
    "trim, the stitching or how a collar sits. For each one, note where you found it. How a part "
    "looks may come from a photo. A claim (a fabric, stretch, a number, what it does) comes only "
    "from the page's words. Then sort each one by how a picture can show it:\n"
    "- The eye can see it up close with no line to explain it (a trim, a print, hardware, a "
    "seam, the cut): it gets a close shot, and only if a shop photo shows it.\n"
    "- A movement of the body proves it (stretch, room to move, how it hangs, swings or keeps "
    "its shape): it gets a proof shot, the movement done for real in the place. For invented "
    "stretch trousers: a deep crouch to tie a shoe.\n"
    "- Neither shows it (how it is made, how long it lasts, a practical detail the eye cannot "
    "check): it gets no shot. A hand on plain cloth under a claim proves nothing.\n"
    "Keep the ones that make a buyer want to wear this piece. A practical detail that does not "
    "make it look better to wear can stay out of the ad. A plain piece has little for a close "
    "shot: it gets more shots of the whole look moving and more proof shots, and one close shot "
    "or none.\n"
    "Where it is: you choose. Pick the place or places where this piece belongs and looks its "
    "best: what the page says it is for, and a background whose colours and light set the piece "
    "off. The place can change during the ad when that shows the piece better, and one place is "
    "fine when it does not.\n"
    "Its shots: 6 or 7, a look on screen for 2 to 3 seconds and a close shot or a proof for 1.5 "
    "to 2, about 14 seconds in all, 17 to 18 with the end card. No shot plays under 1.5 seconds: "
    "a viewer needs that long to take a shot in, and an ad of shorter shots feels rushed. The same "
    "person wears the same clothes in every one, and every shot is a new picture drawn with the "
    "clothes on that person in that shot's place. Each shot is one of three kinds:\n"
    "- A look: the whole piece on the person as they move through the place, full length or from "
    "the knees up. The first shot is a look and the last is a look.\n"
    "- A close shot of one thing the eye can see, worn by the person, who stands there. The "
    "camera is close and the part fills the frame. The body under it keeps the part toward the "
    "camera and stays in place, because the video model makes up any side the picture does not "
    "show and redraws fabric when the body under it moves. What moves is what the frame shows: "
    "the fabric in a breeze, something behind, the camera pushing in. A part a hand uses is used "
    "once, such as a hand sliding into the hidden pocket. Hands never pull or stretch the "
    "fabric, because the video model redraws fabric that is pulled. The shop's photo of that "
    "part is what its picture is drawn from.\n"
    "- A proof: the one body movement that shows a claim, seen wide enough to read.\n"
    "Each shot also says two things, and the plan has a box for each. Its distance: "
    f"{CLOTHES_AD_DISTANCES}. Whether it ends on an end picture: {END_PICTURE_WHEN}.\n"
    "Every shot earns its place: the viewer sees something in it that no other shot shows. Two "
    "shots never show the same thing from the same distance. Open on the strongest look, mix the "
    "kinds, and end on the piece seen whole.\n"
    "Each look and each proof is one simple movement that is already under way in its first "
    "frame and still going in its last: walking, taking the stairs, pushing a door open, "
    "swinging a leg over a bike. Nothing has to start or finish inside a shot, because the edit "
    "keeps the best 1.5 to 3 seconds of each clip. The person is alive in it: head up, eyes on "
    "where they are going or on what they are doing, never down at the clothes or the floor. "
    "Nobody turns within a shot: the video model invents any side that the starting picture does "
    "not show, so the camera sees only a side a shop photo shows.\n"
    "Lines on screen: one or two in the whole ad, and the end card. A line goes only on the shot "
    "whose picture proves it while it is read, such as '4-way stretch' over the crouch. It is a "
    "fact from the page in a few words, with claims, numbers and materials in the shop's own "
    "wording. It never names what the picture already shows, and most shots have none. When the "
    "page has reviews, one of the lines may be a real review, or a part of one, word for word, "
    "on the last shot.\n"
    "The clothes ad has at most a thin story, so the advice above about the want, the story "
    "order, the two pictures test, what the person misses and the change do not apply to it. In "
    "its boxes: write 'Clothes ad' in kind and 'product shots' in story_shape. In "
    "why_it_matters, list the special things you found, and for each one where you found it (the "
    "page's words or which photo) and which it got: a close shot, a proof shot, a line, or "
    "nothing. In proof, say for each shot its kind, its place, its distance, whether it ends on "
    "an end picture, what it shows that no other shot shows, and why it makes someone want the "
    "piece. Write 'product shots, thin story' in "
    "buyer_moment, belief, change, sentence and two_pictures_test, and tell the shots in story, "
    "in order, with each one's place.\n"
    "The other two ideas are chosen as said above, with the clothes ad in the place of one "
    "story. When the shop owner asked for something else, such as product shots only or no "
    "people, their words decide."
)
# Sent from Dec 30 to 31, 2026. Kept for saved chats.
DEC31_CLOTHES_AD_BEFORE_IDEAS = (
    "This product is clothes a person wears, so idea 1 on the card is the clothes ad, and it is "
    "your pick. The goal of the clothes ad is to show how beautiful the piece is on a person, so "
    "that the viewer wants it. Test every shot and every line against that: does it make someone "
    "want this piece? What does not is left out. The ad shows one person wearing the piece where "
    "it belongs and looks its best. The piece is on from the first frame and in every shot. "
    "Nobody talks. Music with a clear beat plays, and the ad is many short shots cut on that "
    "beat. A thin story may carry it, such as leaving the house to go out, and it stays thin: it "
    "only gives the person a reason to move and the ad a reason to change places.\n"
    "First find what is special about this piece, before you write a shot. Read the page's words "
    "and look at its photos: the photos show things the words leave out, such as the cut, a "
    "trim, the stitching or how a collar sits. For each one, note where you found it. How a part "
    "looks may come from a photo. A claim (a fabric, stretch, a number, what it does) comes only "
    "from the page's words. Then sort each one by how a picture can show it:\n"
    "- The eye can see it up close with no line to explain it (a trim, a print, hardware, a "
    "seam, the cut): it gets a close shot, and only if a shop photo shows it.\n"
    "- A movement of the body proves it (stretch, room to move, how it hangs, swings or keeps "
    "its shape): it gets a proof shot, the movement done for real in the place. For invented "
    "stretch trousers: a deep crouch to tie a shoe.\n"
    "- Neither shows it (how it is made, how long it lasts, a practical detail the eye cannot "
    "check): it gets no shot. A hand on plain cloth under a claim proves nothing.\n"
    "Keep the ones that make a buyer want to wear this piece. A practical detail that does not "
    "make it look better to wear can stay out of the ad. A plain piece has little for a close "
    "shot: it gets more shots of the whole look moving and more proof shots, and one close shot "
    "or none.\n"
    "Where it is: you choose. Pick the place or places where this piece belongs and looks its "
    "best: what the page says it is for, and a background whose colours and light set the piece "
    "off. The place can change during the ad when that shows the piece better, and one place is "
    "fine when it does not.\n"
    "Its shots: 6 or 7, a look on screen for 2 to 3 seconds and a close shot or a proof for 1.5 "
    "to 2, about 14 seconds in all, 17 to 18 with the end card. No shot plays under 1.5 seconds: "
    "a viewer needs that long to take a shot in, and an ad of shorter shots feels rushed. The same "
    "person wears the same clothes in every one, and every shot is a new picture drawn with the "
    "clothes on that person in that shot's place. Each shot is one of three kinds:\n"
    "- A look: the whole piece on the person as they move through the place, full length or from "
    "the knees up. The first shot is a look and the last is a look.\n"
    "- A close shot of one thing the eye can see, worn, while the person carries on. The camera "
    "is close, the part fills the frame and the fabric stays still. A part a hand uses is used "
    "once, such as a hand sliding into the hidden pocket. Hands never pull or stretch the "
    "fabric, because the video model redraws fabric that is pulled. The shop's photo of that "
    "part is what its picture is drawn from.\n"
    "- A proof: the one body movement that shows a claim, seen wide enough to read.\n"
    "Every shot earns its place: the viewer sees something in it that no other shot shows. Two "
    "shots never show the same thing from the same distance. Open on the strongest look, mix the "
    "kinds, and end on the piece seen whole.\n"
    "Each shot is one simple movement that is already under way in its first frame and still "
    "going in its last: walking, taking the stairs, pushing a door open, swinging a leg over a "
    "bike. Nothing has to start or finish inside a shot, because the edit keeps the best 1.5 "
    "to 3 seconds of each clip. The person is alive in it: head up, eyes on where they are going "
    "or on what they are doing, never down at the clothes or the floor. Nobody turns within a "
    "shot: the video model invents any side that the starting picture does not show, so the camera "
    "sees only a side a shop photo shows.\n"
    "Lines on screen: one or two in the whole ad, and the end card. A line goes only on the shot "
    "whose picture proves it while it is read, such as '4-way stretch' over the crouch. It is a "
    "fact from the page in a few words, with claims, numbers and materials in the shop's own "
    "wording. It never names what the picture already shows, and most shots have none. When the "
    "page has reviews, one of the lines may be a real review, or a part of one, word for word, "
    "on the last shot.\n"
    "The clothes ad has at most a thin story, so the advice above about the want, the story "
    "order, the two pictures test, what the person misses and the change do not apply to it. In "
    "its boxes: write 'Clothes ad' in kind and 'product shots' in story_shape. In "
    "why_it_matters, list the special things you found, and for each one where you found it (the "
    "page's words or which photo) and which it got: a close shot, a proof shot, a line, or "
    "nothing. In proof, say for each shot its kind, its place, what it shows that no other shot "
    "shows, and why it makes someone want the piece. Write 'product shots, thin story' in "
    "buyer_moment, belief, change, sentence and two_pictures_test, and tell the shots in story, "
    "in order, with each one's place.\n"
    "The other two ideas are chosen as said above, with the clothes ad in the place of one "
    "story. When the shop owner asked for something else, such as product shots only or no "
    "people, their words decide."
)
# Sent on Dec 31, 2026 and Jan 1, 2027. Kept for saved chats.
JAN1_CLOTHES_AD_BEFORE_IDEAS = with_one_change(
    with_one_change(
        DEC31_CLOTHES_AD_BEFORE_IDEAS,
        "- A close shot of one thing the eye can see, worn, while the person carries on. The "
        "camera is close, the part fills the frame and the fabric stays still. A part",
        "- A close shot of one thing the eye can see, worn by the person, who stands there. The "
        "camera is close and the part fills the frame. The body under it keeps the part toward "
        "the camera and stays in place, because the video model makes up any side the picture "
        "does not show and redraws fabric when the body under it moves. What moves is what the "
        "frame shows: the fabric in a breeze, something behind, the camera pushing in. A part",
    ),
    "Each shot is one simple movement that is already under way",
    "Each look and each proof is one simple movement that is already under way",
)
DEC29_CLOTHES_AD_BEFORE_IDEAS = with_one_change(
    with_one_change(
        DEC31_CLOTHES_AD_BEFORE_IDEAS,
        "Its shots: 6 or 7, a look on screen for 2 to 3 seconds and a close shot or a proof for "
        "1.5 to 2, about 14 seconds in all, 17 to 18 with the end card. No shot plays under 1.5 "
        "seconds: a viewer needs that long to take a shot in, and an ad of shorter shots feels "
        "rushed.",
        "Its shots: about 8, a look on screen for about 2 seconds and a close shot or a proof for "
        "about 1, about 14 seconds in all, 17 to 18 with the end card.",
    ),
    "the edit keeps the best 1.5 to 3 seconds of each clip.",
    "the edit keeps the best second or two of each clip.",
)

# At the go, in place of plan_card.py:PICK_PICTURES_NOTE.
CLOTHES_AD_PICK_PICTURES_NOTE = (
    "Now give each shot of the picked idea its picture, without rewriting the idea around the "
    "pictures. In this ad every shot, the close ones too, is made the fifth way above: a new "
    "picture drawn with draw_product_shots, showing the ad's own person wearing the clothes in "
    "that shot's place. The shop's photo that best shows the part the shot is about goes in "
    "photo_this_way: the drawing starts from it and is checked against it, and the photo itself "
    "is not the shot. This holds also when that photo shows the clothes flat, on a stand or on "
    "another person: draw them worn by the ad's person. "
    "In every scene the clothes fill the frame: full length means the person in the clothes "
    "takes up the height of the frame, and close means the part does."
)

# At the go, in place of plan_card.py:SHOOTING_NOTE.
CLOTHES_AD_PLAN_NOTE = (
    "Planning the clothes ad. One person, the same in every shot, wearing the clothes in every "
    "shot, in the idea's place or places. Describe each place once and use the same words for "
    "every shot in it, so the pictures of one place match. Plan each look at 2.5 seconds and "
    "each close shot or proof at 1.5 to 2: the video model's shortest clip is 3 seconds, and at "
    "the edit you keep 2 to 3 seconds of a look's clip and 1.5 to 2 of a close shot's or a "
    "proof's, and cut on the beat. So the action of a look or a proof is one simple movement "
    "already under way in the first frame and still going at the end, with nothing that has to "
    "start or finish. In a look, the person is as tall as the frame allows and moves through the "
    "place. In a proof, the body does the one movement that shows the claim, seen wide enough to "
    "read. In a close shot, the camera is close on the one part and the part fills the frame. The "
    "person stands there and is not in the middle of an action: the body under the part faces the "
    "camera and stays in place. The video model makes up any side the picture does not show, "
    "redraws fabric when the body under it moves, and finishes a movement it finds half done, "
    "such as a foot already off the ground, as a step or a turn. What moves is what the frame "
    "shows: the fabric in a breeze, something behind, the camera pushing in. For a close shot "
    "this takes the place of the advice to give a person something they are in the middle of "
    "doing. The detail holds best when the clip ends on a closer crop of its own starting "
    "picture: preview it with show_close_frame and film a push in. The cost is that the last half "
    "second goes nearly still and someone crossing behind may never come out the other side. "
    "In every shot that shows the face, the person's head is up and their eyes are "
    "on where they are going or on what they are doing, off to one side of the camera, never on "
    "the clothes or the floor. Nobody turns within a shot. When the clothes carry a print, the "
    "viewer reads it in its close shot; in the other shots it stays flat and toward the camera.\n"
    "Two boxes in every scene, each filled for every shot: distance, where "
    f"{CLOTHES_AD_DISTANCES}; and ends_on_end_picture, {END_PICTURE_WHEN}.\n"
    "Lines: keep the idea's one or two lines, each on the shot that proves it, and a review line "
    "word for word. Every other shot stays clean. In this ad that takes the place of the general "
    "advice about a line on the first shot and about 3 to 5 lines an ad.\n"
    "Key moment: name the strongest look as the plan's key moment.\n"
    "Music: write the music box for a track with a clear, steady beat a viewer could tap along "
    "to, heard from the first second. Name the style that fits the piece and where it is worn, a "
    "tempo between about 100 and 125 beats a minute, drums or percussion that mark every beat, "
    "no slow opening and no change of tempo. In this ad that takes the place of the music box's "
    "advice to say what changes at which second and to lift on the key moment: the beat stays "
    "even from start to end. When the track is made, the app finds its beats and gives you their "
    "times before you choose the cuts."
)
DEC29_CLOTHES_AD_PLAN_NOTE = (
    "Planning the clothes ad. One person, the same in every shot, wearing the clothes in every "
    "shot, in the idea's place or places. Describe each place once and use the same words for "
    "every shot in it, so the pictures of one place match. Plan each shot at 2 seconds: the "
    "video model's shortest clip is 3 seconds, and at the edit you keep the best 1 to 2.5 seconds "
    "of each clip and cut on the beat. So each shot's action is one simple movement "
    "already under way in the first frame and still going at the end, with nothing that has to "
    "start or finish. In a look, the person is as tall as the frame allows and moves through the "
    "place. In a close shot, the camera is close on the one part, the part fills the frame, the "
    "fabric stays still and the person carries on. In a proof, the body does the one movement "
    "that shows the claim, seen wide enough to read. The person's head is up and their eyes are "
    "on where they are going or on what they are doing, off to one side of the camera, never on "
    "the clothes or the floor. Nobody turns within a shot. When the clothes carry a print, the "
    "viewer reads it in its close shot; in the other shots it stays flat and toward the camera.\n"
    "Lines: keep the idea's one or two lines, each on the shot that proves it, and a review line "
    "word for word. Every other shot stays clean. In this ad that takes the place of the general "
    "advice about a line on the first shot and about 3 to 5 lines an ad.\n"
    "Key moment: name the strongest look as the plan's key moment.\n"
    "Music: write the music box for a track with a clear, steady beat a viewer could tap along "
    "to, heard from the first second. Name the style that fits the piece and where it is worn, a "
    "tempo between about 100 and 125 beats a minute, drums or percussion that mark every beat, "
    "no slow opening and no change of tempo. In this ad that takes the place of the music box's "
    "advice to say what changes at which second and to lift on the key moment: the beat stays "
    "even from start to end. When the track is made, the app finds its beats and gives you their "
    "times before you choose the cuts."
)
