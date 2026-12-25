"""The saved boxes of "How I write to shops" say the offer is charged once with no renewal, and
answer a question about downloading (ticket #2090). Only the price sentence of migration 0016 and
the follow-up's answer about the price are changed, so what Julian wrote himself stays. As when he
saves a box, it counts as changed now and its waiting drafts are written again, but for those he
edited."""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.utils import timezone

OLD_PRICE = "you can make your first ad for free, then $20 a month for unlimited use."
NEW_PRICE = (
    "you can make your first ad for free. After that it is $20 for one month of unlimited"
    " videos, charged once. It doesn't renew: they pay again only if they buy another month in"
    " the app."
)
OLD_ANSWER = "$20 a month for unlimited usage is too much"
NEW_ANSWER = "$20 for one month of unlimited usage is too much"
DOWNLOADING = (
    "- If they ask about downloading a video: downloading needs a card on file. Adding it costs"
    " $0 today. The card is charged $20 once, on the day AdForge launches, for one month of"
    " unlimited videos, and it doesn't renew."
)


def reworded(text: str) -> str:
    """The box with the new price words, and the downloading rule on the line after it."""
    lines = []
    for line in text.split("\n"):
        lines.append(line.replace(OLD_PRICE, NEW_PRICE).replace(OLD_ANSWER, NEW_ANSWER))
        if OLD_PRICE in line:
            lines.append(DOWNLOADING)
    return "\n".join(lines)


def reword(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    waiting = apps.get_model("outreach", "Draft").objects.filter(
        state="waiting", edited_at=None, send_began_at=None
    )
    now = timezone.now()
    for box in apps.get_model("outreach", "WritingRules").objects.all():
        text = reworded(box.text)
        if text != box.text:
            box.text, box.changed_at = text, now
            box.save(update_fields=["text", "changed_at", "saved_at"])
            waiting.filter(kind=box.kind).update(
                write_due_since=now, changes_text=False, problem="", send_problem=""
            )


class Migration(migrations.Migration):
    dependencies = [("outreach", "0016_first_ad_for_free")]

    operations = [migrations.RunPython(reword, migrations.RunPython.noop)]
