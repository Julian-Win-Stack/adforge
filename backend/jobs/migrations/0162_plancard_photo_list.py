from django.db import migrations, models


def keep_already_read_answers(apps, schema_editor):
    """The Producer already read these answers without a photo list (ADR 0026)."""
    alias = schema_editor.connection.alias
    messages = apps.get_model("chat", "Message").objects.using(alias)
    read_cards = messages.filter(
        role="user",
        answers_plan_card__isnull=False,
        seq__lte=models.F("session__producer_read_up_to"),
    ).values("answers_plan_card_id")
    apps.get_model("jobs", "PlanCard").objects.using(alias).filter(pk__in=read_cards).update(
        photo_list="-"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0053_session_ideas_card_words"),
        ("jobs", "0161_product_longest_side_from_photos"),
    ]

    operations = [
        migrations.AddField(
            model_name="plancard",
            name="photo_list",
            field=models.TextField(blank=True, default="", db_default=""),
        ),
        migrations.RunPython(keep_already_read_answers, migrations.RunPython.noop),
    ]
