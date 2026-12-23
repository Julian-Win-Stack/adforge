from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.utils import timezone


def write_again(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """The drafts with a video's link in them twice: held back for it, or not noticed when an ad
    was swapped. Those Julian changed or pressed Send on stay."""
    Draft = apps.get_model("outreach", "Draft")
    waiting = Draft.objects.filter(
        state="waiting", edited_at=None, send_began_at=None, sends=[], write_due_since=None
    )
    held = waiting.filter(problem="The draft has the video link more than once.")
    doubled = [draft.pk for draft in held]
    for draft in waiting.filter(kind="video_ready", problem=""):
        links = [video["link"] for video in draft.videos if video["link"]]
        if any(draft.text.count(link) != 1 for link in links):
            doubled.append(draft.pk)
    waiting.filter(pk__in=doubled).update(write_due_since=timezone.now(), problem="")


class Migration(migrations.Migration):
    dependencies = [("outreach", "0010_gmail_all_searched")]

    operations = [migrations.RunPython(write_again, migrations.RunPython.noop)]
