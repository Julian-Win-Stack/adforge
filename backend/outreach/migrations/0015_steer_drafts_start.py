"""Box 5 of "How I write to shops" gets its starting words (ticket #2056). And what was there
before keeps its times: a box counts as changed when it was last saved, and a draft in Julian's
own words as written when he last changed it."""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.models import F

ASKED_FOR = """\
Rules
- Short. No "I hope this finds you well".
- If they ask the price: the first ad is free, then $20 a month for unlimited use.
- Never name the tools the videos are made with or say how they are made."""


def fill(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    rules = apps.get_model("outreach", "WritingRules").objects
    rules.update(changed_at=F("saved_at"))
    rules.get_or_create(kind="asked_for", defaults={"text": ASKED_FOR})
    drafts = apps.get_model("outreach", "Draft").objects
    drafts.filter(edited_at__isnull=False).update(written_at=F("edited_at"))


class Migration(migrations.Migration):
    dependencies = [("outreach", "0014_steer_drafts")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
