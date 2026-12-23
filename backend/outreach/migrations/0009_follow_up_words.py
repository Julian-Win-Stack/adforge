"""Box 3 of "How I write to shops" gets its starting words (ticket #2021), if it is still empty:
what Julian saved is never touched."""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

FOLLOW_UP = """\
Rules
- Ask which answer is closest, with a letter for each, so that one letter is enough to answer.
- Offer "Haven't had time to look yet" only when the facts say they have not watched.
- Always offer "They're good, I just haven't posted yet".
- Letter the answers A, B, C and so on, with no letter left out.
- Say "it" and "the ad" when they got one video.
- Plain text, short, no links.
- Never name the tools the videos are made with or say how they are made.

Example
Hi,

A quick one about the video ads I sent you. Which is closest?

A: Haven't had time to look yet
B: I watched them, but the ads weren't good enough
C: The ads were fine, I just don't need more video ads
D: I'd use the app, but $20 a month for unlimited usage is too much
E: They're good, I just haven't posted yet

One letter is all I need. Thank you!
Julian"""


def fill(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    box, _ = apps.get_model("outreach", "WritingRules").objects.get_or_create(kind="follow_up")
    if not box.text.strip():
        box.text = FOLLOW_UP
        box.save()


class Migration(migrations.Migration):
    dependencies = [("outreach", "0008_letter_says")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
