from django.db import migrations, models
from django.db.models.functions import Coalesce


def mark_existing_history_as_read(apps, schema_editor):
    # Before the read mark, replies without tool calls left no complete read record.
    # Treat the history already shown in a chat as read when the feature is rolled out.
    Session = apps.get_model("chat", "Session")
    Message = apps.get_model("chat", "Message")
    database = schema_editor.connection.alias
    last = (
        Message.objects.using(database)
        .filter(session_id=models.OuterRef("pk"))
        .order_by("-seq")
        .values("seq")[:1]
    )
    Session.objects.using(database).update(
        producer_read_up_to=Coalesce(
            models.Subquery(last), 0, output_field=models.PositiveIntegerField()
        ),
    )


class Migration(migrations.Migration):
    dependencies = [("chat", "0025_merge_0024_ad_style_choice_0024_plan_card")]

    operations = [
        migrations.AddField(
            model_name="session",
            name="producer_read_up_to",
            field=models.PositiveIntegerField(
                default=0,
                db_default=0,
                help_text="The last message number included when the producer's conversation was built.",
            ),
        ),
        migrations.RunPython(mark_existing_history_as_read, migrations.RunPython.noop),
    ]
