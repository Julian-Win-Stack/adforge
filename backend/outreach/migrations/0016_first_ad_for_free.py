"""The saved boxes of "How I write to shops" say "you can make your first ad for free" where they
promised a free ad (ticket #2087). Only those words change, so what Julian wrote himself stays. A
box that changes counts as changed now, so emails sent in the old words stop being its examples,
and its waiting drafts are written again, but for those Julian edited, as when he saves the box."""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.utils import timezone

NEW_WORDS = {
    "any of their products, the first one is free, with their link": (
        "any of their products and can make their first ad for free, with their link"
    ),
    "Your first one is free: [their link]": "You can make your first ad for free: [their link]",
    "the first ad is free, then $20 a month": (
        "you can make your first ad for free, then $20 a month"
    ),
}


def reword(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    waiting = apps.get_model("outreach", "Draft").objects.filter(
        state="waiting", edited_at=None, send_began_at=None
    )
    now = timezone.now()
    for box in apps.get_model("outreach", "WritingRules").objects.all():
        text = box.text
        for old, new in NEW_WORDS.items():
            text = text.replace(old, new)
        if text != box.text:
            box.text, box.changed_at = text, now
            box.save(update_fields=["text", "changed_at", "saved_at"])
            waiting.filter(kind=box.kind).update(
                write_due_since=now, changes_text=False, problem="", send_problem=""
            )


class Migration(migrations.Migration):
    dependencies = [("outreach", "0015_steer_drafts_start")]

    operations = [migrations.RunPython(reword, migrations.RunPython.noop)]
