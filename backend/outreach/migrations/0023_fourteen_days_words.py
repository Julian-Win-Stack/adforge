"""New words about adding a card, for "How I write to shops": making the first ad is free,
downloading it needs a card, and nothing is charged for at least 14 days.

They go in on a machine with no account yet. A machine in use keeps every word it has:
`manage.py say_fourteen_days` changes those, with the same `reworded`."""

from django.apps.registry import Apps
from django.conf import settings
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

DOWNLOADING = "- If they ask about downloading a video: downloading needs a card on file."
NEW_WORDS = {
    "can make their first ad for free, with their link.": (
        "that making their first ad is free, with their link.\n"
        "- Then say, on a line of its own: to download it, they add a card, and nothing is"
        " charged for at least 14 days."
    ),
    "You can make your first ad for free: [their link]": (
        "Making your first ad is free: [their link]\n\n"
        "To download it, you add a card. Nothing is charged for at least 14 days."
    ),
    f"{DOWNLOADING} Adding it costs $0 today. The card is charged $20 once, on the day AdForge"
    " launches, for one month of unlimited videos, and it doesn't renew.": (
        f"{DOWNLOADING} Nothing is charged for at least 14 days, and I email them before any"
        " charge. Then it is $20 once, for one month of unlimited videos, and it doesn't renew."
    ),
}


def reworded(text: str) -> str:
    for old, new in NEW_WORDS.items():
        text = text.replace(old, new)
    return text


def new_machine_starts_with_them(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if apps.get_model(settings.AUTH_USER_MODEL).objects.exists():
        return
    for box in apps.get_model("outreach", "WritingRules").objects.all():
        text = reworded(box.text)
        if text != box.text:
            box.text = text
            box.save(update_fields=["text", "saved_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("outreach", "0022_put_away_drafts"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [migrations.RunPython(new_machine_starts_with_them, migrations.RunPython.noop)]
