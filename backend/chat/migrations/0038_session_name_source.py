from django.db import migrations, models
from django.utils.text import Truncator


def remember_automatic_names(apps, schema_editor):
    sessions = apps.get_model("chat", "Session").objects.using(schema_editor.connection.alias)
    messages = apps.get_model("chat", "Message").objects.using(schema_editor.connection.alias)
    calls = apps.get_model("gateway", "ModelCall").objects.using(schema_editor.connection.alias)
    ads = apps.get_model("jobs", "Job").objects.using(schema_editor.connection.alias)
    first_words = (
        messages.filter(session_id=models.OuterRef("pk"), role="user")
        .exclude(text="")
        .order_by("seq")
        .values("text")[:1]
    )
    product_name = (
        calls.filter(
            session_id=models.OuterRef("pk"),
            purpose="write_first_reply",
            outcome="succeeded",
            tool_call__finished_at__isnull=False,
        )
        .order_by("created_at", "id")
        .values("output__name")[:1]
    )
    old = sessions.annotate(
        first_words=models.Subquery(first_words),
        product_name=models.Subquery(product_name),
        has_idea=models.Exists(
            ads.filter(session_id=models.OuterRef("pk"), chosen_plan__idea__title__isnull=False)
        ),
        has_copied_messages=models.Exists(
            messages.filter(
                session_id=models.OuterRef("pk"), created_at__lt=models.OuterRef("created_at")
            )
        ),
    ).only("name")
    changed = []
    for chat in old.iterator(chunk_size=500):
        first_name = Truncator(" ".join((chat.first_words or "").split())).chars(80)
        named_for_product = chat.product_name and chat.name == chat.product_name
        if chat.has_copied_messages or (not named_for_product and chat.name != first_name):
            chat.name_source = "fixed"
        elif chat.has_idea:
            # The owner already chose an idea. Keep the current label through the migration
            # and leave it in place when the owner chooses another idea.
            chat.name_source = "idea"
        elif named_for_product:
            chat.name_source = "product"
        else:
            continue
        changed.append(chat)
        if len(changed) == 500:
            sessions.bulk_update(changed, ["name_source"])
            changed.clear()
    if changed:
        sessions.bulk_update(changed, ["name_source"])


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0037_message_first_reply"),
        ("gateway", "0005_modelcall_session"),
        ("jobs", "0129_merge_20261202_0815"),
    ]

    operations = [
        migrations.AddField(
            model_name="session",
            name="name_source",
            field=models.CharField(
                choices=[
                    ("words", "First Words"),
                    ("product", "Product"),
                    ("idea", "Idea"),
                    ("fixed", "Fixed"),
                ],
                db_default="words",
                default="words",
                max_length=7,
            ),
        ),
        migrations.AlterField(
            model_name="session",
            name="name",
            field=models.CharField(
                blank=True, help_text="The name shown in the chat list.", max_length=200
            ),
        ),
        migrations.RunPython(remember_automatic_names, migrations.RunPython.noop),
    ]
