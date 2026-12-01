"""What the model that plans a scene's starting picture is told, handed and answers."""

from pydantic import BaseModel, Field, field_validator

from chat.messages import ChatMessage
from gateway.types import Handoff

BEFORE_PICTURE_INSTRUCTIONS = """\
Write a prompt for an image of the ad's setting. Use the scene plan and what the owner \
asked for. Give a one-sentence reason for the prompt, written for the shop owner."""

# What the picture model is ordered to draw for the room alone of an ad with no presenter yet,
# from the before-picture: the room with nothing of any scene in it (spec #210 point 12;
# spec 2 item 53, Julian Oct 28 22:32), so a clip sent it as its background takes no scene's
# things or problems from it.
ROOM_ALONE_PROMPT = (
    "Draw the place in this picture again as an upright 9:16 photo, from the same camera and "
    "in the same light. Keep the room itself as it is: its walls, floor, surfaces and "
    "fittings. Take out every other thing, and every mark, stain or mess on what stays, so "
    "nothing of any scene is left. No person, no hand, and no added text, captions or logos."
)

# The room taken out of a picture of the presenter in a place: the ad's room alone, and a
# scene's own room, are each an edit of the picture of her there, with her taken out, so
# B-roll happens in her room (spec #401). Keeps the room-alone rule word for word.
ROOM_FROM_PERSON_PROMPT = (
    "Draw the place in this picture again as an upright 9:16 photo, from the same camera and "
    "in the same light, with the person taken out. Keep the room itself as it is: its walls, "
    "floor, surfaces and fittings. Take out every other thing, and every mark, stain or mess "
    "on what stays, so nothing of any scene is left. No person, no hand, and no added text, "
    "captions or logos."
)

PERSON_IN_ROOM_PROMPT = (
    "Draw an upright 9:16 photo of the person in the reference, with their face and hair. "
    "The person: {who} Draw them in the setting and clothing described here: {room}"
)

# How the ad's room is put to PERSON_IN_ROOM_PROMPT: the before-picture's words, with only
# the room itself kept, as the room alone keeps it, so her room has nothing of any scene in it.
AD_ROOM_WORDS = (
    "the room this picture prompt describes, with only the room itself: its walls, floor, "
    "surfaces, fittings and lights, and none of the other things, marks, stains or mess it "
    "names, and no product. The prompt: {before}"
)

# How a scene's own place is put to PERSON_IN_ROOM_PROMPT when it was changed after it was
# drawn: its words, then each change made to it, in order.
CHANGED_PLACE_WORDS = "{place} With these changes, in order: {changes}"


# The fixed lines code puts around the fixing agent's own words for its place_edit (#237): a
# small edit of one scene's room or person-in-room picture, or a new room drawn fresh for it.
# The agent writes the change or the place; code keeps the shape and what goes in no room.
SCENE_PLACE_EDIT_PROMPT = (
    "Draw this picture again as an upright 9:16 photo, from the same camera and in the same "
    "light, with this one change: {edit} Keep everything else exactly as it is, and add no "
    "text, captions or logos."
)
SCENE_NEW_PLACE_PROMPT = (
    "An upright 9:16 photo of this place: {place} No person, no hand, and no added text, "
    "captions or logos."
)


class BrollSceneToDraw(Handoff):
    """A B-roll scene, as the model planning the ad's before-picture is handed it."""

    scene: int
    line: str
    shows: str
    broll_kind: str
    usage: str
    result: str


class BeforePictureHandoff(Handoff):
    script: list[str]
    broll_scenes: list[BrollSceneToDraw]
    conversation: list[ChatMessage]


class BeforePicturePlan(BaseModel):
    prompt: str = Field(description="The prompt for the picture model.")
    prompt_reason: str = Field(description="One sentence saying why the prompt asks for that.")

    @field_validator("prompt", "prompt_reason")
    @classmethod
    def _not_empty(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("This can't be empty.")
        return text
