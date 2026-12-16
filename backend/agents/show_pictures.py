"""The Producer's show_pictures tool (spec #1761): it posts the starting and end pictures it
names into the chat, so the shop owner sees them. A new starting picture is posted by itself
only while its scene has no clip (`one_agent_scenes.shown`), and an end picture never is, so a
picture the Producer wants the owner to see or OK is often not in the chat: the answer that
hands it such a picture says so (`not_in_chat`)."""

from pydantic import Field, StrictInt

from chat import messages
from chat.models import Attachment, Message
from jobs import product_look, work
from jobs.models import ProducedItem

from .loop import Refused, Tool
from .models import ToolCall
from .producer_common import _listed

PICTURE_KINDS = (ProducedItem.Kind.STARTING_PICTURE, ProducedItem.Kind.END_PICTURE)
_NAMES: dict[str, str] = {
    ProducedItem.Kind.STARTING_PICTURE: "Starting picture",
    ProducedItem.Kind.END_PICTURE: "End picture",
}


def name_of(item: ProducedItem | None) -> str:
    """How the Producer is given a starting or end picture with a file, such as "Starting
    picture 12"; blank for anything else."""
    if item is None or not item.file or item.kind not in _NAMES:
        return ""
    return f"{_NAMES[item.kind]} {item.pk}"


# How show_pictures' answer opens, before each picture with its chat picture number.
POSTED = "Posted in the chat, so the shop owner sees them:"
EMPTY = "pictures is empty. Name the starting or end pictures to post."


def not_in_chat(name: str) -> str:
    """What the Producer is told of a new picture the chat didn't post: `name` as it was
    given the picture, such as "Starting picture 12"."""
    return (
        f"{name} is not in the chat: the shop owner can't see it until you post it with "
        "show_pictures."
    )


class ShowPictures(Tool):
    """Post starting or end pictures into the chat, in the order given, so the shop owner sees
    them. A new starting picture is posted by itself only while its scene has no clip, and an
    end picture never is: use this whenever you want the owner to see or OK a picture that
    isn't in the chat. Say in your reply what you want them to look at. The answer gives each
    picture's chat picture number."""

    name = "show_pictures"
    # Free: it posts what is already made and starts no work.
    runs_while_paused = True

    pictures: list[StrictInt] = Field(
        description=(
            "The numbers of the starting or end pictures to post, as you were given them "
            '("Starting picture 12" is 12), in the order to show them.'
        )
    )

    def run(self, call: ToolCall) -> str:
        if not self.pictures:
            raise Refused(EMPTY)
        found = {
            item.pk: item
            for item in ProducedItem.objects.filter(
                pk__in=self.pictures,
                job__session=call.session,
                kind__in=PICTURE_KINDS,
                scene__isnull=False,
            )
            .exclude(file="")
            .select_related("job", "scene")
        }
        if wrong := [number for number in self.pictures if number not in found]:
            listed = ", ".join(str(number) for number in dict.fromkeys(wrong))
            raise Refused(
                f"{listed} {'is' if len(wrong) == 1 else 'are'} not a starting or end picture "
                "of this chat. Use the numbers you were given; nothing was posted."
            )
        chosen = [found[number] for number in self.pictures]
        ads = {item.job.number for item in chosen}
        message = messages.add(
            call.session,
            role=Message.Role.AGENT,
            ad=ads.pop() if len(ads) == 1 else None,
            carrying=[_attached(item) for item in chosen],
        )
        numbers = messages.chat_picture_numbers(message)
        attached = message.attachments.order_by("position")
        named = [
            name_of(item).lower() + messages.as_chat_pictures([numbers[file.pk]])
            for item, file in zip(chosen, attached, strict=True)
        ]
        return f"{POSTED} {_listed(named)}."


def _attached(item: ProducedItem) -> messages.AttachedFile:
    """`item` as the chat shows it. The scene's newest starting picture is labelled as the
    chat labels one, by its scene and version, and its scene card shows it as the newest. Any
    other picture carries no scene: an older starting picture or an end picture would take
    the card's place of the newest starting picture."""
    scene = item.scene
    assert scene is not None
    newest = product_look.current_starting_picture(scene.pk)
    if item.kind == ProducedItem.Kind.STARTING_PICTURE and newest == item:
        return messages.AttachedFile(
            Attachment.Kind.PICTURE,
            item.file,
            scene.number,
            work.version_label(item),
            ad=item.job.number,
        )
    return messages.AttachedFile(Attachment.Kind.PICTURE, item.file, ad=item.job.number)
