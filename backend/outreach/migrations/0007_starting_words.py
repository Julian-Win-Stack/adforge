"""Boxes 2 and 4 of "How I write to shops" get their starting words (ticket #2020), where they
are still empty: what Julian saved is never touched. And every shop's link made so far counts
as sent when it was made, as Activity showed it."""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.models import F

VIDEO_READY = """\
Rules
- Start with their name if they signed with one.
- Answer anything they asked, in one line.
- Give the video link.
- Say how little it took: only the product link was pasted, the AI did the rest, about \
2 minutes of my time.
- Tell them they can do the same for any of their products, the first one is free, \
with their link.
- Short. No "I hope this finds you well".
- Never name the tools the videos are made with.

Example
Hi Tom,

Here's your video: [video link]

All I did was paste your product link. The AI picked the idea, filmed it and added the music. \
It took about 2 minutes of my time.

You can do the same for any of your products. Your first one is free: [their link]

Julian"""

UNCLEAR_REPLY = """\
Rules
- Answer their question first, plainly.
- If they ask the price: the first ad is free, then $20 a month for unlimited use.
- Never name the tools the videos are made with or say how they are made.
- End with their link: [their link]"""


def fill(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    rules = apps.get_model("outreach", "WritingRules")
    for kind, text in [("video_ready", VIDEO_READY), ("unclear_reply", UNCLEAR_REPLY)]:
        box, _ = rules.objects.get_or_create(kind=kind)
        if not box.text.strip():
            box.text = text
            box.save()
    apps.get_model("outreach", "ShopLink").objects.update(sent_at=F("made_at"))


class Migration(migrations.Migration):
    dependencies = [("outreach", "0006_drafts_to_send")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
