"""The Producer's show_pictures tool (spec #1761): it posts the starting and end pictures it
names into the chat, so the shop owner sees them. A new starting picture is posted by itself
only when it is filmed (spec #1970, `one_agent_filming.post_filmed_picture`), and an end
picture never is: the answer that hands the Producer such a picture says so (`unposted`)."""

from django.db.models import Q
from pydantic import Field, StrictInt

from chat import messages
from chat.models import Attachment, Message, Session
from jobs import product_look, work
from jobs.models import ProducedItem, Scene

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
    """What the Producer is told of a new end picture the chat didn't post: `name` as it was
    given the picture, such as "End picture 12"."""
    return (
        f"{name} is not in the chat: the shop owner can't see it until you post it with "
        "show_pictures."
    )


def shows_when_filmed(name: str) -> str:
    """What the Producer is told of a new starting picture, which the chat posts only when it
    is filmed (spec #1970): `name` as it was given the picture, such as "Starting picture 12"."""
    return (
        f"{name} shows in the chat when it is filmed. Post it earlier with show_pictures only "
        "if you want the shop owner to see or OK it before filming."
    )


def unposted(item: ProducedItem | None) -> str:
    """What the Producer is told of a new starting or end picture the chat didn't post; blank
    for anything else."""
    name = name_of(item)
    if not name:
        return ""
    assert item is not None
    if item.kind == ProducedItem.Kind.STARTING_PICTURE:
        return shows_when_filmed(name)
    return not_in_chat(name)


class ShowPictures(Tool):
    """Post starting or end pictures into the chat, in the order given, so the shop owner sees
    them. A starting picture is posted by itself only when it is filmed, and an end picture
    never is: use this when you want the owner to see or OK a picture before filming. Say in
    your reply what you want them to look at. The answer gives each picture's chat picture
    number."""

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


def post_filmed(session: Session, scene: Scene, picture: ProducedItem) -> str:
    """Post `picture`, the starting picture `scene` is filmed from, in the chat labelled with
    the scene and its version, as the scene card's newest picture (spec #1970); what the
    Producer is told of it. Nothing is posted, and nothing said, when that file is already
    in the chat with this scene's label, as when show_pictures posted it or it was filmed
    before. Called inside the film call's transaction, so a refused call posts nothing."""
    job = scene.job
    ad = (Q(ad=job.number) | Q(ad__isnull=True)) if job.number == 1 else Q(ad=job.number)
    if Attachment.objects.filter(
        ad,
        message__session=session,
        kind=Attachment.Kind.PICTURE,
        file=picture.file,
        scene=scene.number,
    ).exists():
        return ""
    message = messages.add(
        session,
        role=Message.Role.AGENT,
        ad=job.number,
        carrying=[
            messages.AttachedFile(
                Attachment.Kind.PICTURE,
                picture.file,
                scene.number,
                work.version_label(picture),
                ad=job.number,
            )
        ],
    )
    numbers = list(messages.chat_picture_numbers(message).values())
    name = name_of(picture) or "Its starting picture"
    return f"{name} is now in the chat{messages.as_chat_pictures(numbers)}."
