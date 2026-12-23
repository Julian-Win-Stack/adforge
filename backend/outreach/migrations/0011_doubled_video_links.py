from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.utils import timezone


def write_again(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """The drafts held back because each video's link was in them twice. Those Julian changed
    have no such problem line, and stay."""
    apps.get_model("outreach", "Draft").objects.filter(
        state="waiting",
        edited_at=None,
        send_began_at=None,
        problem="The draft has the video link more than once.",
    ).update(write_due_since=timezone.now(), problem="")


class Migration(migrations.Migration):
    dependencies = [("outreach", "0010_gmail_all_searched")]

    operations = [migrations.RunPython(write_again, migrations.RunPython.noop)]
